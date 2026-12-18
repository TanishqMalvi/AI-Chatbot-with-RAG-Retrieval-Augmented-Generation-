"""
Retrieval module: vector search + cross-encoder reranking.

Blueprint Â§6-7:
- Retrieve k=20 candidates via cosine similarity.
- Apply row-level ACL filter BEFORE retrieval.
- Rerank with cross-encoder/ms-marco-MiniLM-L-6-v2.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from functools import lru_cache
from math import exp
from typing import Any

import structlog
from langchain_core.documents import Document
from spellchecker import SpellChecker

from app.config import get_settings
from app.embeddings.embedder import get_embedder
from app.vectordb.client import get_vector_store

logger = structlog.get_logger(__name__)
settings = get_settings()

_MIN_WORD_LENGTH = 3
_spell_checker: SpellChecker | None = None
_reranker_initialization_error: Exception | None = None


def _get_spell_checker() -> SpellChecker:
    global _spell_checker
    if _spell_checker is None:
        _spell_checker = SpellChecker()
    return _spell_checker


@dataclass
class RetrievedChunk:
    chunk_id: str
    chunk_text: str
    score: float
    metadata: dict[str, Any]
    rerank_score: float | None = None


def _build_acl_filter(user_roles: list[str]) -> dict[str, Any] | None:
    """
    Build a Chroma metadata filter that enforces row-level access control.
    A document is accessible if any of the user's roles appears in access_tags.
    The special tag "all-employees" grants access to everyone.
    """
    tags_to_check = list(set(user_roles + ["all-employees"]))
    if len(tags_to_check) <= 1:
        return {"access_tags": {"$in": tags_to_check}}
    # Build $or filter for each tag to enable row-level ACL filtering
    or_clauses = [{"access_tags": {"$in": [tag]}} for tag in tags_to_check]
    return {"$or": or_clauses}


@lru_cache(maxsize=1)
def _get_cross_encoder():
    """Load the cross-encoder reranker once and reuse it across requests."""
    if _reranker_initialization_error is not None:
        raise RuntimeError("The reranker failed during startup.") from _reranker_initialization_error

    from sentence_transformers import CrossEncoder  # type: ignore
    from torch.nn import Identity

    logger.info("loading_reranker_model", model=settings.reranker_model)

    return CrossEncoder(
        settings.reranker_model,
        local_files_only=settings.reranker_local_files_only,
        default_activation_function=Identity(),
    )


def warm_reranker() -> None:
    """Load and execute the reranker once during startup."""
    global _reranker_initialization_error
    try:
        _get_cross_encoder().predict([("warm up", "warm up")])
        _reranker_initialization_error = None
    except Exception as exc:
        _reranker_initialization_error = exc
        logger.error("reranker_warmup_failed", error_type=type(exc).__name__)
        raise


def _docs_to_chunks(docs: list[Document], scores: list[float] | None = None) -> list[RetrievedChunk]:
    result = []
    for i, doc in enumerate(docs):
        meta = doc.metadata or {}
        result.append(
            RetrievedChunk(
                chunk_id=meta.get("chunk_id", str(i)),
                chunk_text=doc.page_content,
                score=scores[i] if scores else 0.0,
                metadata=meta,
            )
        )
    return result


def normalize_query(query: str) -> tuple[str, list[tuple[str, str]]]:
    """
    Correct spelling errors in the query before embedding.

    Uses pyspellchecker word-by-word. Only corrects words that:
      - Are at least 3 characters long (avoid over-correcting short tokens)
      - Are not in pyspellchecker's dictionary (likely misspellings)
      - Have a confident single correction

    Returns (normalized_query, list_of_corrections) where each correction
    is (original_word, corrected_word).
    """
    spell = _get_spell_checker()
    words = query.split()
    corrections: list[tuple[str, str]] = []
    corrected_words = []

    for word in words:
        if len(word) < _MIN_WORD_LENGTH:
            corrected_words.append(word)
            continue

        stripped = re.sub(r"^[^a-zA-Z]+|[^a-zA-Z]+$", "", word)
        if not stripped or stripped.isdigit():
            corrected_words.append(word)
            continue

        if stripped.lower() not in spell and spell.correction(stripped) != stripped:
            fixed = spell.correction(stripped)
            if fixed and fixed != stripped:
                corrected = word.replace(stripped, fixed)
                corrections.append((stripped, fixed))
                logger.info("query_spell_corrected")
                corrected_words.append(corrected)
                continue

        corrected_words.append(word)

    normalized = " ".join(corrected_words)
    if normalized != query:
        logger.info(
            "query_normalized",
            correction_count=len(corrections),
        )
    return normalized, corrections


def retrieve(
    query: str,
    user_roles: list[str],
    top_k: int | None = None,
) -> list[RetrievedChunk]:
    """
    Perform vector similarity search with ACL pre-filtering.

    Returns up to top_k chunks ordered by similarity score.
    """
    query, corrections = normalize_query(query)

    k = top_k or settings.retrieval_top_k
    store = get_vector_store()
    acl_filter = _build_acl_filter(user_roles)

    logger.info(
        "vector_retrieval",
        query_length=len(query),
        user_roles=user_roles,
        top_k=k,
        acl_filter=str(acl_filter)[:120],
        correction_count=len(corrections),
    )

    embedding_started = time.perf_counter()
    query_embedding = get_embedder().embed_query(query)
    logger.debug(
        "chat_stage_timing",
        stage="embed",
        elapsed_ms=round((time.perf_counter() - embedding_started) * 1000, 1),
    )

    retrieval_started = time.perf_counter()
    if settings.vector_db == "pinecone":
        response = store._index.query(
            vector=query_embedding,
            top_k=k,
            include_metadata=True,
            namespace=store._namespace,
            filter=acl_filter,
            _request_timeout=settings.retrieval_timeout_seconds,
        )
        results = []
        for match in response.matches:
            metadata = dict(match.metadata or {})
            page_content = metadata.pop(store._text_key, None)
            if page_content is not None:
                results.append(
                    (Document(page_content=page_content, metadata=metadata), float(match.score or 0.0))
                )
    else:
        results = store.similarity_search_by_vector_with_relevance_scores(
            query_embedding,
            k=k,
            filter=acl_filter,
        )
    logger.debug(
        "chat_stage_timing",
        stage="retrieve",
        elapsed_ms=round((time.perf_counter() - retrieval_started) * 1000, 1),
    )

    chunks = []
    for doc, score in results:
        meta = doc.metadata or {}
        chunks.append(
            RetrievedChunk(
                chunk_id=meta.get("chunk_id", ""),
                chunk_text=doc.page_content,
                score=score,
                metadata=meta,
            )
        )

    logger.info(
        "retrieval_results",
        query_length=len(query),
        num_chunks=len(chunks),
        top_k=k,
        top_score=round(chunks[0].score, 4) if chunks else None,
    )

    return chunks


def rerank(
    query: str,
    chunks: list[RetrievedChunk],
    top_n: int | None = None,
) -> list[RetrievedChunk]:
    """
    Rerank chunks and assign sigmoid-normalized cross-encoder scores.

    Blueprint Â§7: cross-encoder/ms-marco-MiniLM-L-6-v2.
    Raises a runtime error if the model is unavailable.
    """
    n = top_n or settings.rerank_top_n
    if not chunks:
        return []

    rerank_started = time.perf_counter()
    logger.info("reranking", model=settings.reranker_model, candidates=len(chunks))
    try:
        cross_encoder = _get_cross_encoder()
        pairs = [(query, c.chunk_text) for c in chunks]
        scores = [float(score) for score in cross_encoder.predict(pairs).tolist()]
    except Exception as exc:
        logger.error("reranking_failed", error_type=type(exc).__name__)
        raise RuntimeError("The reranking model is unavailable.") from exc

    normalized_scores = [
        1.0 / (1.0 + exp(-score)) if score >= 0 else exp(score) / (1.0 + exp(score))
        for score in scores
    ]

    ranked = sorted(
        zip(chunks, scores, normalized_scores),
        key=lambda item: item[2],
        reverse=True,
    )
    reranked = []
    for chunk, raw_score, normalized_score in ranked:
        chunk.rerank_score = raw_score
        chunk.score = normalized_score
    for chunk, _, _ in ranked[:n]:
        reranked.append(chunk)
    logger.debug(
        "chat_stage_timing",
        stage="rerank",
        elapsed_ms=round((time.perf_counter() - rerank_started) * 1000, 1),
    )
    return reranked


def retrieve_and_rerank(
    query: str,
    user_roles: list[str],
    top_k: int | None = None,
    top_n: int | None = None,
) -> list[RetrievedChunk]:
    """Full retrieval pipeline: vector search â†’ ACL filter â†’ rerank."""
    candidates = retrieve(query, user_roles, top_k=top_k)
    return rerank(query, candidates, top_n=top_n)
