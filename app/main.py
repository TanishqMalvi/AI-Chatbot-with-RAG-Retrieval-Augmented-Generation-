"""
HealthTech RAG Assistant – FastAPI application entry point.

Pipeline order (blueprint §15):
  ingest → chunk → embed → store → retrieve → rerank → generate → guardrail → respond
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from contextlib import asynccontextmanager

import structlog
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse

from app.api import auth, chat, health, ingest
from app.config import (
    get_settings,
    netlify_preview_origin_regex,
    parse_frontend_origins,
    validate_required_env,
)
from app.database import init_db
from app.generation.llm import initialize_llm

logger = structlog.get_logger(__name__)
settings = get_settings()


def validate_security_settings() -> None:
    secret = settings.jwt_secret_key.strip()
    if (
        len(secret) < 32
        or len(set(secret)) < 16
        or secret.lower() in {"change-me-in-production", "secret"}
        or any(marker in secret.lower() for marker in ("change-me", "your_", "example", "replace"))
    ):
        raise RuntimeError(
            "JWT_SECRET_KEY must be configured with a strong random value of at least 32 characters."
        )
    if not 1 <= settings.jwt_access_token_expire_minutes <= 30:
        raise RuntimeError("JWT_ACCESS_TOKEN_EXPIRE_MINUTES must be between 1 and 30.")
    if settings.jwt_algorithm != "HS256":
        raise RuntimeError("JWT_ALGORITHM must be HS256.")
    for label, email, password in (
        ("ADMIN", settings.admin_email, settings.admin_password),
        ("DEMO_USER", settings.demo_user_email, settings.demo_user_password),
    ):
        if bool(email) != bool(password):
            raise RuntimeError(f"{label}_EMAIL and {label}_PASSWORD must be set together.")
        if password and not 12 <= len(password.encode("utf-8")) <= 72:
            raise RuntimeError(f"{label}_PASSWORD must be between 12 and 72 UTF-8 bytes.")


class UploadBodyLimitMiddleware:
    """Bound upload bodies before Starlette parses multipart files to disk."""

    def __init__(self, app, max_body_bytes: int) -> None:
        self.app = app
        self.max_body_bytes = max_body_bytes

    async def __call__(self, scope, receive, send) -> None:
        if (
            scope["type"] != "http"
            or scope["method"] != "POST"
            or scope["path"] != "/api/v1/ingest/file"
        ):
            await self.app(scope, receive, send)
            return

        content_length = next(
            (
                value.decode("latin-1")
                for name, value in scope.get("headers", [])
                if name.lower() == b"content-length"
            ),
            "",
        )
        try:
            if content_length and int(content_length) > self.max_body_bytes:
                await self._reject(send)
                return
        except ValueError:
            pass

        body = bytearray()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            if message["type"] != "http.request":
                continue
            part = message.get("body", b"")
            if len(body) + len(part) > self.max_body_bytes:
                await self._reject(send)
                return
            body.extend(part)
            if not message.get("more_body", False):
                break

        replayed = False

        async def replay_body():
            nonlocal replayed
            if not replayed:
                replayed = True
                return {"type": "http.request", "body": bytes(body), "more_body": False}
            return await receive()

        await self.app(scope, replay_body, send)

    @staticmethod
    async def _reject(send) -> None:
        body = json.dumps({"detail": "Upload request exceeds the size limit."}).encode()
        await send(
            {
                "type": "http.response.start",
                "status": 413,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode()),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})


def _maybe_auto_ingest() -> None:
    """
    Auto-ingest /data on startup if the Chroma collection is empty.

    Render free-tier disks are ephemeral, so a fresh deploy/restart starts with
    an empty vector store; without this the app would answer with no context.
    Attach a persistent disk (see render.yaml) to skip re-ingestion.
    """
    from pathlib import Path

    from app.config import get_settings as _gs
    from app.ingestion.pipeline import ingest_directory
    from app.vectordb.client import get_vector_store

    s = _gs()
    if s.vector_db == "pinecone":
        return
    data_dir = Path(s.data_dir)
    if not data_dir.is_dir():
        logger.warning("auto_ingest_skipped_no_data_dir", data_dir=str(data_dir))
        return
    store = get_vector_store()
    try:
        count = store._collection.count()
    except Exception:
        return
    if count and count > 0:
        logger.info("auto_ingest_skipped_nonempty", chunks=count)
        return
    logger.info("auto_ingest_starting", data_dir=str(data_dir))
    results = ingest_directory(
        data_dir,
        metadata_override={"access_tags": ["all-employees"], "pii_flags": []},
    )
    total = sum(v for v in results.values() if v > 0)
    logger.info("auto_ingest_complete", files=len(results), chunks=total)


@asynccontextmanager
async def lifespan(application: FastAPI):
    # Fail fast with a readable list of every missing required env var.
    missing = validate_required_env()
    if missing:
        joined = "\n  - ".join(missing)
        raise RuntimeError(
            "Missing required environment variables:\n  - " + joined + "\n"
            "See .env.example / render.yaml for the full list."
        )
    validate_security_settings()
    llm_model = {
        "groq": settings.groq_model,
        "openai": settings.openai_chat_model,
        "anthropic": settings.anthropic_model,
        "gemini": settings.gemini_model,
        "openrouter": settings.openrouter_model,
    }[settings.llm_provider]
    embedding_model = {
        "fastembed": settings.fastembed_model,
        "huggingface": settings.huggingface_embedding_model,
        "openai": settings.openai_embedding_model,
        "ollama": settings.ollama_model,
    }[settings.embedding_provider]
    logger.info(
        "configured_models",
        llm_provider=settings.llm_provider,
        llm_model=llm_model,
        embedding_provider=settings.embedding_provider,
        embedding_model=embedding_model,
        reranker_model=settings.reranker_model,
        spacy_model=settings.spacy_model,
    )
    application.state.starting = True
    application.state.component_status = {
        "llm": {"status": "starting"},
        "embedding": {"status": "not_initialized"},
        "reranker": {"status": "not_initialized"},
        "vector_db": {"status": "not_initialized"},
        "redis": {"status": "not_checked"},
        "presidio": {"status": "not_initialized"},
    }

    await asyncio.to_thread(init_db)
    await asyncio.to_thread(seed_admin_user)

    from app.guardrails.input_guard import initialize_presidio

    try:
        await asyncio.to_thread(initialize_presidio)
        application.state.component_status["presidio"] = {"status": "healthy"}
    except Exception as exc:
        application.state.component_status["presidio"] = {"status": "degraded"}
        logger.error(
            "startup_component_degraded",
            component="presidio",
            spacy_model=settings.spacy_model,
            error_type=type(exc).__name__,
            error=str(exc),
        )
        raise RuntimeError(f"Presidio startup failed: {exc}") from exc

    try:
        await asyncio.to_thread(initialize_llm)
        application.state.component_status["llm"] = {"status": "healthy"}
    except Exception as exc:
        application.state.component_status["llm"] = {"status": "degraded"}
        logger.error(
            "startup_component_degraded",
            component="llm",
            error_type=type(exc).__name__,
        )

    from app.embeddings.embedder import warm_embedder
    from app.retrieval.retriever import warm_reranker
    from app.vectordb.client import get_vector_store

    for component, initialize in (
        ("embedding", warm_embedder),
        ("reranker", warm_reranker),
        ("vector_db", get_vector_store),
    ):
        try:
            await asyncio.to_thread(initialize)
            application.state.component_status[component] = {"status": "healthy"}
        except Exception as exc:
            application.state.component_status[component] = {"status": "degraded"}
            logger.error(
                "startup_component_degraded",
                component=component,
                error_type=type(exc).__name__,
            )

    # Auto-ingest bundled docs if the vector store is empty (ephemeral disk safe).
    try:
        await asyncio.to_thread(_maybe_auto_ingest)
    except Exception as exc:
        logger.error("auto_ingest_failed", error_type=type(exc).__name__)

    application.state.starting = False
    yield


# ---------------------------------------------------------------------------
# Application factory
# ---------------------------------------------------------------------------

app = FastAPI(
    title=settings.app_name,
    description=(
        "Production-grade RAG chatbot for HealthTech enterprise knowledge management. "
        "Supports PDF, TXT, and Markdown documents with JWT-based RBAC and row-level ACLs."
    ),
    version="1.0.0",
    lifespan=lifespan,
    docs_url="/docs" if settings.app_env == "development" else None,
    redoc_url="/redoc" if settings.app_env == "development" else None,
)
app.add_middleware(
    UploadBodyLimitMiddleware,
    max_body_bytes=settings.max_upload_bytes + 65536,
)

# ---------------------------------------------------------------------------
# CORS
# ---------------------------------------------------------------------------
def configure_cors(application: FastAPI) -> None:
    try:
        cors_origins = parse_frontend_origins(settings.frontend_origins)
    except ValueError as exc:
        logger.error("invalid_frontend_origins", error=str(exc))
        cors_origins = []

    try:
        cors_origin_regex = (
            netlify_preview_origin_regex(settings.netlify_site_name)
            if settings.allow_netlify_deploy_previews
            else None
        )
    except ValueError as exc:
        logger.error("invalid_netlify_preview_origin_config", error=str(exc))
        cors_origin_regex = None

    application.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins,
        allow_origin_regex=cors_origin_regex,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )


configure_cors(app)

# ---------------------------------------------------------------------------
# Request ID + latency middleware
# ---------------------------------------------------------------------------


@app.middleware("http")
async def request_middleware(request: Request, call_next):
    request_id = str(uuid.uuid4())
    request.state.request_id = request_id
    start = time.perf_counter()

    response = await call_next(request)

    if isinstance(response, StreamingResponse):
        response.headers["X-Request-ID"] = request_id
        return response

    elapsed_ms = (time.perf_counter() - start) * 1000
    response.headers["X-Request-ID"] = request_id
    response.headers["X-Response-Time-Ms"] = f"{elapsed_ms:.1f}"

    logger.info(
        "request_completed",
        request_id=request_id,
        method=request.method,
        path=request.url.path,
        status_code=response.status_code,
        latency_ms=round(elapsed_ms, 1),
    )
    return response


# ---------------------------------------------------------------------------
# Global exception handler
# ---------------------------------------------------------------------------


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    request_id = getattr(request.state, "request_id", "unknown")
    logger.error(
        "unhandled_exception",
        request_id=request_id,
        error_type=type(exc).__name__,
    )
    return JSONResponse(
        status_code=500,
        content={
            "detail": "Internal server error",
            "request_id": request_id,
        },
    )


# ---------------------------------------------------------------------------
# Routers
# ---------------------------------------------------------------------------
app.include_router(health.router, tags=["Health"])
app.include_router(auth.router, tags=["Auth"])
app.include_router(chat.router, prefix="/api/v1", tags=["Chat"])
app.include_router(ingest.router, prefix="/api/v1", tags=["Ingestion"])


# ---------------------------------------------------------------------------
# Startup: Initialize database and seed admin user
# ---------------------------------------------------------------------------


def seed_admin_user() -> None:
    """Create configured admin and demo accounts without changing existing users."""
    import uuid
    from datetime import UTC, datetime

    from app.auth.jwt_handler import get_user_by_email, hash_password
    from app.config import get_settings
    from app.database import SessionLocal
    from app.models.user import User

    settings = get_settings()
    db = SessionLocal()
    try:
        for email, password, roles, label in (
            (settings.admin_email, settings.admin_password, "admin,all-employees", "admin"),
            (settings.demo_user_email, settings.demo_user_password, "all-employees", "demo_user"),
        ):
            if not email or not password:
                continue
            normalized_email = email.lower().strip()
            if get_user_by_email(db, normalized_email):
                continue
            db.add(
                User(
                    id=str(uuid.uuid4()),
                    email=normalized_email,
                    hashed_password=hash_password(password),
                    roles=roles,
                    created_at=datetime.now(UTC),
                )
            )
            db.commit()
            logger.info("configured_user_seeded", account_type=label)
    except Exception as exc:
        logger.error("admin_seeding_failed", error_type=type(exc).__name__)
        db.rollback()
    finally:
        db.close()
