"""
Embedding module.

Supports fastembed (in-process ONNX, Render-safe), HuggingFace / sentence-transformers
(local, in-process), Ollama (local server, dev only), and OpenAI (hosted).

The embedding provider is configured independently from chat generation via
EMBEDDING_PROVIDER. NOTE: changing the embedding model/provider changes vector
dimensions/semantics — you must re-ingest all documents (see scripts/reingest.py).
"""

from __future__ import annotations

from functools import lru_cache
from typing import Protocol

import structlog

from app.config import get_settings

logger = structlog.get_logger(__name__)
settings = get_settings()
_embedder_initialization_error: Exception | None = None


class EmbedderProtocol(Protocol):
    """Minimal interface any embedder must satisfy."""

    def embed_documents(self, texts: list[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...


class _FastembedEmbedder:
    """In-process ONNX embedder via fastembed (no external server; Render-safe)."""

    def __init__(self, model: str) -> None:
        from fastembed import TextEmbedding  # type: ignore

        self._model = TextEmbedding(model_name=model, local_files_only=True)

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        # fastembed may return a list or a generator depending on version.
        return [[float(x) for x in v] for v in list(self._model.embed(texts))]

    def embed_query(self, text: str) -> list[float]:
        return [float(x) for x in list(self._model.embed([text]))[0]]


@lru_cache(maxsize=1)
def get_embedder() -> EmbedderProtocol:
    """
    Return a cached embedder instance.

    - fastembed (default): ONNX model in-process via fastembed. No server needed;
      suitable for Render free tier. Changing model requires re-ingestion.
    - huggingface: sentence-transformers locally; the model must already be cached.
    - openai: Uses OpenAI text-embedding model. Requires OPENAI_API_KEY.
    - ollama: Uses Ollama nomic-embed-text locally. Requires Ollama running
      (cannot run on Render). Run: ollama pull nomic-embed-text
    """
    if _embedder_initialization_error is not None:
        raise RuntimeError("The configured embedding model failed during startup.") from _embedder_initialization_error

    provider = settings.embedding_provider

    if provider == "ollama":
        from langchain_ollama import OllamaEmbeddings

        ollama_url = settings.ollama_base_url
        model = "nomic-embed-text"
        logger.info("loading_embedder", provider="ollama", model=model, base_url=ollama_url)
        return OllamaEmbeddings(
            model=model,
            base_url=ollama_url,
            client_kwargs={"timeout": settings.llm_timeout_seconds},
        )

    if provider == "fastembed":
        model = settings.fastembed_model
        logger.info("loading_embedder", provider="fastembed", model=model)
        return _FastembedEmbedder(model)

    if provider == "huggingface":
        from langchain_huggingface import HuggingFaceEmbeddings

        model = settings.huggingface_embedding_model
        logger.info("loading_embedder", provider="huggingface", model=model)
        return HuggingFaceEmbeddings(
            model_name=model,
            model_kwargs={"local_files_only": True},
        )

    # Default: OpenAI embeddings
    from langchain_openai import OpenAIEmbeddings

    model = settings.openai_embedding_model
    logger.info("loading_embedder", provider="openai", model=model)
    return OpenAIEmbeddings(
        model=model,
        openai_api_key=settings.openai_api_key,
        timeout=settings.llm_timeout_seconds,
        max_retries=1,
    )


def warm_embedder() -> None:
    """Load the selected embedding provider and perform a bounded warm-up call."""
    global _embedder_initialization_error
    try:
        get_embedder().embed_query("HealthTech retrieval warm-up")
        _embedder_initialization_error = None
    except Exception as exc:
        _embedder_initialization_error = exc
        logger.error("embedding_warmup_failed", error_type=type(exc).__name__)
        raise
