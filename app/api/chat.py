"""
Chat endpoint.

Implements the full RAG pipeline:
  query → input_guard → query_rewrite → retrieve+rerank → generate → output_guard → respond

Blueprint §15 (minimal flow order).
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any, Literal

import structlog
from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import StreamingResponse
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
from app.retrieval.retriever import retrieve_and_rerank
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
    for turn in history[-6:]:
        role = turn["role"]
        content = redact_pii(turn["content"])[0] if role == "user" else turn["content"]
        parts.append(f'<turn role="{role}">{json.dumps(content)}</turn>')
    return "\n".join(parts) if parts else "None"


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
) -> ChatResponse:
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
        ai_message = await llm.ainvoke(messages)
        raw_answer = ai_message.content if isinstance(ai_message.content, str) else str(ai_message.content)
    except Exception as exc:
        logger.error("llm_generation_failed", error_type=type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Generation service temporarily unavailable.",
        ) from exc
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

    sources = [
        SourceChunk(
            doc_id=str(c.metadata.get("doc_id") or ""),
            filename=str(c.metadata.get("filename") or c.metadata.get("doc_id") or ""),
            section=str(c.metadata.get("section") or ""),
            score=round(c.score, 4),
        )
        for c in chunks
    ]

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
            yield _sse_event("error", {"detail": "Input safety checks are temporarily unavailable."})
            return
        _log_stage_timing("input_guard", guard_started, request_id)

        if is_injection:
            audit_log(
                "prompt_injection_blocked",
                user_id=user.user_id,
                details={"query_length": len(body.query)},
                request_id=request_id,
            )
            yield _sse_event("error", {"detail": "Query contains potentially harmful content and cannot be processed."})
            return

        if pii_types:
            logger.info("pii_redacted", types=pii_types, user=user.user_id)

        strategy = body.query_rewrite_strategy if settings.enable_query_rewriting else "none"
        rewrite_started = time.perf_counter()
        try:
            rewritten_queries = await rewrite_query(clean_query, strategy=strategy)
        except Exception as exc:
            logger.error("query_rewrite_failed", error_type=type(exc).__name__)
            yield _sse_event("error", {"detail": "Query processing is temporarily unavailable."})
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
            yield _sse_event(
                "error",
                {
                    "detail": (
                        "Knowledge retrieval timed out."
                        if isinstance(exc, TimeoutError)
                        else "Knowledge retrieval is temporarily unavailable."
                    )
                },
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
            yield _sse_event("error", {"detail": "Conversation safety checks are temporarily unavailable."})
            return

        system_content = SYSTEM_PROMPT.format(context=context, history=history)
        messages = [
            SystemMessage(content=system_content),
            HumanMessage(content=clean_query),
        ]

        sources = [
            SourceChunk(
                doc_id=str(c.metadata.get("doc_id") or ""),
                filename=str(c.metadata.get("filename") or c.metadata.get("doc_id") or ""),
                section=str(c.metadata.get("section") or ""),
                score=round(c.score, 4),
            )
            for c in chunks
        ]

        yield _sse_event("metadata", {"request_id": request_id, "sources": [s.model_dump() for s in sources]})

        try:
            confidence = compute_confidence(chunks)
            low_confidence = is_low_confidence(chunks)
        except Exception as exc:
            logger.error("output_guard_failed", error_type=type(exc).__name__)
            yield _sse_event("error", {"detail": "Response validation is temporarily unavailable."})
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
            async for chunk in llm.astream(messages):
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
            logger.error("llm_stream_failed", error_type=type(exc).__name__)
            yield _sse_event("error", {"detail": "Generation service temporarily unavailable."})
            return
        _log_stage_timing("generate", generation_started, request_id)

        output_guard_started = time.perf_counter()
        try:
            final_answer = enforce_citations(raw_answer, chunks)
            hallucinated = await llm_hallucination_check(final_answer, chunks)
        except Exception as exc:
            logger.error("output_guard_failed", error_type=type(exc).__name__)
            yield _sse_event("error", {"detail": "Response validation is temporarily unavailable."})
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
                {"detail": "The chat request could not be completed. Please try again."},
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
