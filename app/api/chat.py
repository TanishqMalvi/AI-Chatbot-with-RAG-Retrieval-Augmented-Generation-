"""
Chat endpoint.

Implements the full RAG pipeline:
  query → input_guard → query_rewrite → retrieve+rerank → generate → output_guard → respond

Blueprint §15 (minimal flow order).
"""

from __future__ import annotations

import asyncio
import json
import math
import time
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any, Literal

import structlog
from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import JSONResponse, StreamingResponse
from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, Field, field_validator

from app.audit.logger import audit_log
from app.auth.jwt_handler import UserContext, get_current_user
from app.config import get_settings
from app.generation.llm import get_llm
from app.generation.prompts import LOW_CONFIDENCE_RESPONSE, SYSTEM_PROMPT
from app.guardrails.input_guard import redact_pii, sanitize_input
from app.guardrails.output_guard import (
    compute_confidence,
    enforce_citations,
    has_citations,
    is_low_confidence,
    llm_hallucination_check,
    validate_output,
)
from app.retrieval.query_rewriter import rewrite_query
from app.retrieval.retriever import RetrievedChunk, retrieve_and_rerank
from app.security.rate_limit import limit_chat

logger = structlog.get_logger(__name__)
settings = get_settings()
_RETRIEVAL_HEARTBEAT_SECONDS = 15

router = APIRouter()


def _log_stage_timing(stage: str, started: float, request_id: str) -> None:
    logger.debug(
        "chat_stage_timing",
        request_id=request_id,
        stage=stage,
        elapsed_ms=round((time.perf_counter() - started) * 1000, 1),
    )


def _format_history(history: list[dict[str, str]]) -> str:
    parts = []
    for turn in history[-4:]:
        role = turn["role"]
        content = redact_pii(turn["content"])[0] if role == "user" else turn["content"]
        parts.append(f'<turn role="{role}">{json.dumps(content)}</turn>')
    return "\n".join(parts) if parts else "None"


def _build_sources(chunks: list[RetrievedChunk]) -> list[SourceChunk]:
    sources_by_filename: dict[str, SourceChunk] = {}
    for chunk in chunks:
        filename = str(chunk.metadata.get("filename") or chunk.metadata.get("doc_id") or "unknown")
        source = SourceChunk(
            doc_id=str(chunk.metadata.get("doc_id") or ""),
            filename=filename,
            section=str(chunk.metadata.get("section") or ""),
            score=round(chunk.score, 4),
        )
        current = sources_by_filename.get(filename)
        if current is None or source.score > current.score:
            sources_by_filename[filename] = source
    return sorted(sources_by_filename.values(), key=lambda source: source.score, reverse=True)


def _provider_response_details(exc: BaseException) -> tuple[int | None, Any]:
    current: BaseException | None = exc
    visited: set[int] = set()
    while current is not None and id(current) not in visited:
        visited.add(id(current))
        response = getattr(current, "response", None)
        status = getattr(current, "status_code", None)
        if status is None and response is not None:
            status = getattr(response, "status_code", None)
        headers = getattr(response, "headers", None) if response is not None else None
        if headers is None:
            headers = getattr(current, "headers", None)
        try:
            status_code = int(status) if status is not None else None
        except (TypeError, ValueError):
            status_code = None
        if status_code is not None or headers is not None:
            return status_code, headers
        current = current.__cause__ or current.__context__
    return None, None


def _retry_after_seconds(headers: Any) -> float | None:
    if headers is None or not hasattr(headers, "get"):
        return None
    value = headers.get("Retry-After") or headers.get("retry-after")
    if not isinstance(value, str | int | float):
        return None
    try:
        seconds = float(value)
        return max(0.0, seconds) if math.isfinite(seconds) else None
    except (TypeError, ValueError, OverflowError):
        try:
            retry_at = parsedate_to_datetime(str(value))
        except (TypeError, ValueError, OverflowError):
            return None
        if retry_at.tzinfo is None:
            retry_at = retry_at.replace(tzinfo=UTC)
        return max(0.0, (retry_at - datetime.now(UTC)).total_seconds())


def _is_timeout_error(exc: BaseException) -> bool:
    current: BaseException | None = exc
    visited: set[int] = set()
    while current is not None and id(current) not in visited:
        visited.add(id(current))
        if isinstance(current, TimeoutError) or "timeout" in type(current).__name__.lower():
            return True
        current = current.__cause__ or current.__context__
    return False


def _provider_error_details(exc: BaseException) -> tuple[int, dict[str, str]]:
    status_code, headers = _provider_response_details(exc)
    retry_after = _retry_after_seconds(headers)
    if settings.llm_provider == "groq" and (
        status_code == 404 or "notfound" in type(exc).__name__.replace("_", "").lower()
    ):
        return 503, {
            "code": "model_unavailable",
            "message": (
                "The configured Groq model is unavailable. Check GROQ_MODEL against "
                "GET https://api.groq.com/openai/v1/models."
            ),
        }
    if status_code == 429:
        if retry_after is not None:
            seconds = max(1, math.ceil(retry_after))
            message = f"The AI service is busy. Please try again in {seconds} seconds."
        else:
            message = "The AI service is busy. Please try again shortly."
        return 429, {"code": "rate_limited", "message": message}
    if status_code == 408 or _is_timeout_error(exc):
        return 504, {"code": "timeout", "message": "The AI service timed out. Please try again."}
    if status_code in {401, 403}:
        return 502, {
            "code": "provider_auth_error",
            "message": "The AI service could not authenticate this request. Please contact support.",
        }
    if status_code is not None and status_code >= 500:
        return 502, {
            "code": "provider_unavailable",
            "message": "The AI service is temporarily unavailable. Please try again.",
        }
    return 503, {
        "code": "provider_error",
        "message": "Generation service temporarily unavailable.",
    }


def _groq_retry_delay(exc: BaseException) -> float | None:
    if settings.llm_provider != "groq":
        return None
    status_code, headers = _provider_response_details(exc)
    if status_code != 429:
        return None
    retry_after = _retry_after_seconds(headers)
    return min(retry_after, 10.0) if retry_after is not None else None


async def _ainvoke_with_groq_retry(llm: Any, messages: list[Any]) -> Any:
    try:
        return await llm.ainvoke(messages)
    except Exception as exc:
        delay = _groq_retry_delay(exc)
        if delay is None:
            raise
        logger.warning("groq_rate_limit_retry", retry_after_seconds=delay)
        await asyncio.sleep(delay)
        return await llm.ainvoke(messages)


async def _astream_with_groq_retry(llm: Any, messages: list[Any]) -> AsyncIterator[Any]:
    stream = llm.astream(messages).__aiter__()
    try:
        first_chunk = await stream.__anext__()
    except StopAsyncIteration:
        return
    except Exception as exc:
        delay = _groq_retry_delay(exc)
        if delay is None:
            raise
        logger.warning("groq_rate_limit_retry", retry_after_seconds=delay)
        await asyncio.sleep(delay)
        async for chunk in llm.astream(messages):
            yield chunk
        return
    yield first_chunk
    async for chunk in stream:
        yield chunk


def _provider_error_response(exc: BaseException) -> JSONResponse:
    status_code, error = _provider_error_details(exc)
    return JSONResponse(status_code=status_code, content={"error": error})


def _sse_error(code: str, message: str) -> str:
    return _sse_event("error", {"error": {"code": code, "message": message}})


# ---------------------------------------------------------------------------
# Request / Response schemas
# ---------------------------------------------------------------------------


class ChatRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=2000, description="User question")
    conversation_history: list[dict[str, str]] = Field(
        default_factory=list,
        max_length=settings.max_conversation_turns,
        description="Previous turns: [{'role': 'user'|'assistant', 'content': '...'}]",
    )
    query_rewrite_strategy: Literal["none", "hyde", "multi_query", "both"] = Field(
        default="none",
        description="Query rewriting strategy: none | hyde | multi_query | both",
    )

    @field_validator("conversation_history")
    @classmethod
    def validate_conversation_history(
        cls,
        history: list[dict[str, str]],
    ) -> list[dict[str, str]]:
        for turn in history:
            if set(turn) != {"role", "content"} or turn["role"] not in {"user", "assistant"}:
                raise ValueError("Conversation history may contain only user and assistant turns.")
            if len(turn["content"]) > settings.max_history_message_chars:
                raise ValueError("Conversation history messages exceed the length limit.")
        return history


class SourceChunk(BaseModel):
    doc_id: str
    filename: str
    section: str
    score: float


class ChatResponse(BaseModel):
    answer: str
    sources: list[SourceChunk]
    confidence: float
    latency_ms: float
    request_id: str
    guardrail_meta: dict[str, Any]


class FeedbackRequest(BaseModel):
    request_id: str = Field(..., min_length=1, max_length=64)
    rating: str = Field(..., pattern="^(up|down)$")


@router.post("/feedback", dependencies=[Depends(limit_chat)])
async def chat_feedback(
    body: FeedbackRequest,
    request: Request,
    user: UserContext = Depends(get_current_user),
) -> dict[str, str]:
    """Log thumbs up/down feedback for an answer (best-effort persistence)."""
    request_id = getattr(request.state, "request_id", body.request_id)
    audit_log(
        "chat_feedback",
        user_id=user.user_id,
        details={"answer_request_id": body.request_id, "rating": body.rating},
        request_id=request_id,
    )
    logger.info("chat_feedback_received", rating=body.rating, answer_request_id=body.request_id)
    return {"status": "recorded"}


# ---------------------------------------------------------------------------
# Main chat endpoint
# ---------------------------------------------------------------------------


@router.post(
    "/chat",
    response_model=ChatResponse,
    dependencies=[Depends(limit_chat)],
)
async def chat(
    body: ChatRequest,
    request: Request,
    user: UserContext = Depends(get_current_user),
) -> ChatResponse | JSONResponse:
    """
    RAG chat endpoint.

    Full pipeline:
    1. Input guardrails (PII redaction, prompt injection)
    2. Query rewriting (HyDE / multi-query)
    3. Vector retrieval + ACL filtering
    4. Cross-encoder reranking
    5. LLM generation with source citations
    6. Output guardrails (confidence, hallucination check)
    """
    t0 = time.perf_counter()
    request_id = getattr(request.state, "request_id", "unknown")

    audit_log(
        "chat_request",
        user_id=user.user_id,
        details={"query_length": len(body.query), "roles": user.roles},
        request_id=request_id,
    )

    # ── Step 1: Input guardrails ──────────────────────────────────────────
    guard_started = time.perf_counter()
    try:
        clean_query, pii_types, is_injection = await asyncio.to_thread(sanitize_input, body.query)
    except Exception as exc:
        logger.error("input_guard_failed", error_type=type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Input safety checks are temporarily unavailable.",
        ) from exc
    _log_stage_timing("input_guard", guard_started, request_id)

    if is_injection:
        audit_log(
            "prompt_injection_blocked",
            user_id=user.user_id,
            details={"query_length": len(body.query)},
            request_id=request_id,
        )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Query contains potentially harmful content and cannot be processed.",
        )

    if pii_types:
        logger.info("pii_redacted", types=pii_types, user=user.user_id)

    # ── Step 2: Query rewriting ───────────────────────────────────────────
    strategy = body.query_rewrite_strategy if settings.enable_query_rewriting else "none"
    rewrite_started = time.perf_counter()
    try:
        rewritten_queries = await rewrite_query(
            clean_query,
            strategy=strategy,
        )
    except Exception as exc:
        logger.error("query_rewrite_failed", error_type=type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Query processing is temporarily unavailable.",
        ) from exc
    _log_stage_timing("rewrite", rewrite_started, request_id)

    # ── Step 3 & 4: Retrieve + rerank (use best rewritten query) ─────────
    primary_query = rewritten_queries[0]
    try:
        retrieval_started = time.perf_counter()
        chunks = await asyncio.wait_for(
            asyncio.to_thread(
                retrieve_and_rerank,
                query=primary_query,
                user_roles=user.roles,
                top_k=settings.retrieval_top_k,
                top_n=settings.rerank_top_n,
            ),
            timeout=settings.retrieval_timeout_seconds,
        )
    except Exception as exc:
        logger.error("chat_retrieval_failed", request_id=request_id, error_type=type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                "Knowledge retrieval timed out."
                if isinstance(exc, TimeoutError)
                else "Knowledge retrieval is temporarily unavailable."
            ),
        ) from exc
    _log_stage_timing("retrieval_pipeline", retrieval_started, request_id)
    # ── Step 5: Build context + generate ─────────────────────────────────
    context_parts = []
    for i, chunk in enumerate(chunks[: settings.max_context_chunks], 1):
        filename = chunk.metadata.get("filename", chunk.metadata.get("doc_id", "unknown"))
        context_parts.append(f"[{i}] {filename}\n{chunk.chunk_text}")
    context = "\n\n---\n\n".join(context_parts)

    # Format conversation history
    try:
        history = await asyncio.to_thread(_format_history, body.conversation_history)
    except Exception as exc:
        logger.error("conversation_history_guard_failed", error_type=type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Conversation safety checks are temporarily unavailable.",
        ) from exc

    system_content = SYSTEM_PROMPT.format(context=context, history=history)
    messages = [
        SystemMessage(content=system_content),
        HumanMessage(content=clean_query),
    ]

    generation_started = time.perf_counter()
    try:
        llm = get_llm()
        ai_message = await _ainvoke_with_groq_retry(llm, messages)
        raw_answer = ai_message.content if isinstance(ai_message.content, str) else str(ai_message.content)
    except Exception as exc:
        status_code, error = _provider_error_details(exc)
        if error["code"] == "model_unavailable":
            logger.error(
                "groq_model_unavailable",
                model=settings.groq_model,
                models_endpoint="https://api.groq.com/openai/v1/models",
            )
        logger.error(
            "llm_generation_failed",
            error_type=type(exc).__name__,
            provider_status=status_code,
        )
        return _provider_error_response(exc)
    _log_stage_timing("generate", generation_started, request_id)

    # ── Step 6: Output guardrails ─────────────────────────────────────────
    output_guard_started = time.perf_counter()
    try:
        final_answer, guard_meta = await validate_output(raw_answer, chunks)
    except Exception as exc:
        logger.error("output_guard_failed", error_type=type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Response validation is temporarily unavailable.",
        ) from exc
    _log_stage_timing("guard", output_guard_started, request_id)

    latency_ms = (time.perf_counter() - t0) * 1000

    audit_log(
        "chat_response",
        user_id=user.user_id,
        details={
            "latency_ms": round(latency_ms, 1),
            "num_chunks": len(chunks),
            "confidence": guard_meta.get("confidence"),
            "hallucinated": guard_meta.get("hallucinated"),
            "pii_redacted": bool(pii_types),
        },
        request_id=request_id,
    )

    sources = _build_sources(chunks)

    return ChatResponse(
        answer=final_answer,
        sources=sources,
        confidence=guard_meta.get("confidence", 0.0),
        latency_ms=round(latency_ms, 1),
        request_id=request_id,
        guardrail_meta=guard_meta,
    )


# ---------------------------------------------------------------------------
# Streaming chat endpoint (SSE)
# ---------------------------------------------------------------------------


def _sse_event(event: str, payload: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


@router.post("/chat/stream", dependencies=[Depends(limit_chat)])
async def chat_stream(
    body: ChatRequest,
    request: Request,
    user: UserContext = Depends(get_current_user),
) -> StreamingResponse:
    async def generate_events():
        t0 = time.perf_counter()
        request_id = getattr(request.state, "request_id", "unknown")

        audit_log(
            "chat_stream_request",
            user_id=user.user_id,
            details={"query_length": len(body.query), "roles": user.roles},
            request_id=request_id,
        )

        guard_started = time.perf_counter()
        try:
            clean_query, pii_types, is_injection = await asyncio.to_thread(
                sanitize_input,
                body.query,
            )
        except Exception as exc:
            logger.error("input_guard_failed", error_type=type(exc).__name__)
            yield _sse_error("input_guard_unavailable", "Input safety checks are temporarily unavailable.")
            return
        _log_stage_timing("input_guard", guard_started, request_id)

        if is_injection:
            audit_log(
                "prompt_injection_blocked",
                user_id=user.user_id,
                details={"query_length": len(body.query)},
                request_id=request_id,
            )
            yield _sse_error("invalid_query", "Query contains potentially harmful content and cannot be processed.")
            return

        if pii_types:
            logger.info("pii_redacted", types=pii_types, user=user.user_id)

        strategy = body.query_rewrite_strategy if settings.enable_query_rewriting else "none"
        rewrite_started = time.perf_counter()
        try:
            rewritten_queries = await rewrite_query(clean_query, strategy=strategy)
        except Exception as exc:
            logger.error("query_rewrite_failed", error_type=type(exc).__name__)
            yield _sse_error("query_processing_unavailable", "Query processing is temporarily unavailable.")
            return
        _log_stage_timing("rewrite", rewrite_started, request_id)

        primary_query = rewritten_queries[0]
        retrieval_started = time.perf_counter()
        retrieval_deadline = retrieval_started + settings.retrieval_timeout_seconds
        try:
            retrieval = asyncio.create_task(
                asyncio.to_thread(
                    retrieve_and_rerank,
                    query=primary_query,
                    user_roles=user.roles,
                    top_k=settings.retrieval_top_k,
                    top_n=settings.rerank_top_n,
                )
            )
            while True:
                remaining = retrieval_deadline - time.perf_counter()
                if remaining <= 0:
                    retrieval.cancel()
                    raise TimeoutError("Retrieval exceeded its configured timeout.")
                completed, _ = await asyncio.wait(
                    {retrieval},
                    timeout=min(_RETRIEVAL_HEARTBEAT_SECONDS, remaining),
                )
                if completed:
                    chunks = retrieval.result()
                    break
                yield ": keep-alive\n\n"
        except Exception as exc:
            logger.error("chat_retrieval_failed", request_id=request_id, error_type=type(exc).__name__)
            yield _sse_error(
                "retrieval_timeout" if isinstance(exc, TimeoutError) else "retrieval_unavailable",
                "Knowledge retrieval timed out."
                if isinstance(exc, TimeoutError)
                else "Knowledge retrieval is temporarily unavailable.",
            )
            return
        _log_stage_timing("retrieval_pipeline", retrieval_started, request_id)
        context_parts = []
        for i, chunk in enumerate(chunks[: settings.max_context_chunks], 1):
            filename = chunk.metadata.get("filename", chunk.metadata.get("doc_id", "unknown"))
            context_parts.append(f"[{i}] {filename}\n{chunk.chunk_text}")
        context = "\n\n---\n\n".join(context_parts)

        try:
            history = await asyncio.to_thread(_format_history, body.conversation_history)
        except Exception as exc:
            logger.error("conversation_history_guard_failed", error_type=type(exc).__name__)
            yield _sse_error("conversation_safety_unavailable", "Conversation safety checks are temporarily unavailable.")
            return

        system_content = SYSTEM_PROMPT.format(context=context, history=history)
        messages = [
            SystemMessage(content=system_content),
            HumanMessage(content=clean_query),
        ]

        sources = _build_sources(chunks)

        yield _sse_event("metadata", {"request_id": request_id, "sources": [s.model_dump() for s in sources]})

        try:
            confidence = compute_confidence(chunks)
            low_confidence = is_low_confidence(chunks)
        except Exception as exc:
            logger.error("output_guard_failed", error_type=type(exc).__name__)
            yield _sse_error("response_validation_unavailable", "Response validation is temporarily unavailable.")
            return
        if low_confidence:
            for token in LOW_CONFIDENCE_RESPONSE.split(" "):
                yield _sse_event("token", {"content": token + " "})
            guard_meta = {
                "citations_present": False,
                "confidence": round(confidence, 3),
                "low_confidence": True,
                "hallucinated": False,
            }
            latency_ms = (time.perf_counter() - t0) * 1000
            yield _sse_event("done", {
                "answer": LOW_CONFIDENCE_RESPONSE,
                "confidence": guard_meta["confidence"],
                "latency_ms": round(latency_ms, 1),
                "request_id": request_id,
                "guardrail_meta": guard_meta,
            })
            audit_log(
                "chat_stream_response",
                user_id=user.user_id,
                details={"latency_ms": round(latency_ms, 1), "confidence": guard_meta["confidence"], "low_confidence": True},
                request_id=request_id,
            )
            return

        raw_answer = ""
        generation_started = time.perf_counter()
        try:
            llm = get_llm()
            async for chunk in _astream_with_groq_retry(llm, messages):
                delta = ""
                if isinstance(chunk.content, str):
                    delta = chunk.content
                elif isinstance(chunk.content, list):
                    for part in chunk.content:
                        if isinstance(part, dict) and "text" in part:
                            delta += part["text"]
                        elif isinstance(part, str):
                            delta += part
                if delta:
                    raw_answer += delta
                    yield _sse_event("token", {"content": delta})
        except Exception as exc:
            status_code, error = _provider_error_details(exc)
            if error["code"] == "model_unavailable":
                logger.error(
                    "groq_model_unavailable",
                    model=settings.groq_model,
                    models_endpoint="https://api.groq.com/openai/v1/models",
                )
            logger.error(
                "llm_stream_failed",
                error_type=type(exc).__name__,
                provider_status=status_code,
            )
            yield _sse_error(error["code"], error["message"])
            return
        _log_stage_timing("generate", generation_started, request_id)

        output_guard_started = time.perf_counter()
        try:
            final_answer = enforce_citations(raw_answer, chunks)
            hallucinated = await llm_hallucination_check(final_answer, chunks)
        except Exception as exc:
            logger.error("output_guard_failed", error_type=type(exc).__name__)
            yield _sse_error("response_validation_unavailable", "Response validation is temporarily unavailable.")
            return
        _log_stage_timing("guard", output_guard_started, request_id)
        if hallucinated:
            final_answer = LOW_CONFIDENCE_RESPONSE

        guard_meta = {
            "citations_present": has_citations(final_answer),
            "confidence": round(confidence, 3),
            "low_confidence": False,
            "hallucinated": hallucinated,
        }

        latency_ms = (time.perf_counter() - t0) * 1000

        yield _sse_event("done", {
            "answer": final_answer,
            "confidence": guard_meta["confidence"],
            "latency_ms": round(latency_ms, 1),
            "request_id": request_id,
            "guardrail_meta": guard_meta,
        })

        audit_log(
            "chat_stream_response",
            user_id=user.user_id,
            details={
                "latency_ms": round(latency_ms, 1),
                "num_chunks": len(chunks),
                "confidence": guard_meta["confidence"],
                "hallucinated": hallucinated,
                "pii_redacted": bool(pii_types),
            },
            request_id=request_id,
        )

    async def event_generator():
        try:
            async for event in generate_events():
                yield event
        except Exception as exc:
            request_id = getattr(request.state, "request_id", "unknown")
            logger.error(
                "chat_stream_unhandled_failure",
                request_id=request_id,
                error_type=type(exc).__name__,
            )
            yield _sse_event(
                "error",
                {
                    "error": {
                        "code": "chat_request_failed",
                        "message": "The chat request could not be completed. Please try again.",
                    }
                },
            )

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
