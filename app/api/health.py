"""Health check endpoint."""

from __future__ import annotations

import asyncio

import structlog
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

router = APIRouter()
logger = structlog.get_logger(__name__)


def _check_vector_db() -> None:
    from app.config import get_settings
    from app.vectordb.client import get_vector_store

    store = get_vector_store()
    if get_settings().vector_db == "pinecone":
        store._index.describe_index_stats(_request_timeout=5)
    else:
        store._collection.count()


def _check_redis() -> None:
    from redis import Redis

    from app.config import get_settings

    client = Redis.from_url(
        get_settings().redis_url,
        socket_connect_timeout=3,
        socket_timeout=3,
    )
    try:
        client.ping()
    finally:
        client.close()


@router.get("/health")
async def health_check(request: Request) -> JSONResponse:
    components = {
        "llm": {"status": "not_initialized"},
        "embedding": {"status": "not_initialized"},
        "reranker": {"status": "not_initialized"},
        "vector_db": {"status": "not_checked"},
        "redis": {"status": "not_checked"},
        "presidio": {"status": "not_initialized"},
    }
    components.update(getattr(request.app.state, "component_status", {}))
    for name, check in (("vector_db", _check_vector_db), ("redis", _check_redis)):
        try:
            await asyncio.to_thread(check)
            components[name] = {"status": "healthy"}
        except Exception as exc:
            components[name] = {"status": "degraded"}
            logger.warning(
                "health_component_check_failed",
                component=name,
                error_type=type(exc).__name__,
            )

    degraded = any(value.get("status") != "healthy" for value in components.values())
    return JSONResponse(
        status_code=503 if degraded else 200,
        content={
            "status": "degraded" if degraded else "healthy",
            "service": "HealthTech-RAG-Assistant",
            "version": "1.0.0",
            "components": components,
        },
    )

@router.get("/ready")
async def readiness_check(request: Request) -> JSONResponse:
    """
    Lightweight readiness probe for cold starts (Render free tier spins down).

    Returns 200 with {"ready": true} once startup warmup has finished, so the
    frontend / load balancer can show a "waking up server" state until then.
    Unlike /health this does NOT ping Redis/vector DB (avoids slow checks).
    """
    status_map = getattr(request.app.state, "component_status", {})
    startup_components = ("llm", "embedding", "reranker", "vector_db", "presidio")
    warmup_finished = all(
        status_map.get(name, {}).get("status") in {"healthy", "degraded"}
        for name in startup_components
    )
    ready = bool(status_map) and not getattr(request.app.state, "starting", False) and warmup_finished
    return JSONResponse(
        status_code=200 if ready else 503,
        content={
            "ready": ready,
            "status": "ready" if ready else "starting",
            "components": status_map,
        },
    )


@router.get("/", include_in_schema=False)
async def root():
    return {"message": "HealthTech RAG Assistant. See /docs for API reference."}
