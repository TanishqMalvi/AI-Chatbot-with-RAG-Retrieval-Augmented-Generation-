"""
Application configuration using Pydantic Settings.
All values are read from environment variables or .env file.
"""

from __future__ import annotations

import os
from functools import lru_cache
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # Application
    app_name: str = "HealthTech-RAG-Assistant"
    app_env: Literal["development", "production", "test"] = "development"
    log_level: str = "INFO"

    # OpenAI
    openai_api_key: str = Field(default="", description="OpenAI API key")
    openai_embedding_model: str = "text-embedding-ada-002"
    openai_chat_model: str = "gpt-4o-mini"

    # LLM Provider (chat generation only)
    llm_provider: Literal["openai", "anthropic", "groq", "gemini", "openrouter"] = "openai"
    anthropic_api_key: str = ""
    anthropic_model: str = "claude-3-5-sonnet-20241022"

    # Groq (OpenAI-compatible, hosted)
    groq_api_key: str = ""
    groq_model: str = "llama-3.1-8b-instant"

    # Ollama (free, local - kept for embedding provider only)
    ollama_base_url: str = "http://localhost:11434"
    ollama_model: str = "llama3.2"

    # Google Gemini
    gemini_api_key: str = ""
    gemini_model: str = "gemini-1.5-flash"
    gemini_embedding_model: str = "models/text-embedding-004"

    # OpenRouter
    openrouter_api_key: str = ""
    openrouter_model: str = "openrouter/free"
    openrouter_base_url: str = "https://openrouter.ai/api/v1"

    # Embedding provider
    embedding_provider: Literal["openai", "ollama", "huggingface", "fastembed"] = "fastembed"
    huggingface_api_key: str = ""
    huggingface_embedding_model: str = "sentence-transformers/all-MiniLM-L6-v2"
    # fastembed model (ONNX, in-process; runs on Render free tier without Ollama)
    fastembed_model: str = "BAAI/bge-small-en-v1.5"

    # Data directory auto-ingested on startup when the vector store is empty
    data_dir: str = "./data"

    # Vector DB
    vector_db: Literal["chroma", "pinecone"] = "chroma"
    chroma_persist_dir: str = "./chroma_db"
    chroma_collection: str = "healthtech_rag"
    pinecone_api_key: str = ""
    pinecone_environment: str = "us-east-1-aws"
    pinecone_index_name: str = "healthtech-rag"

    # Redis
    redis_url: str = "redis://localhost:6379/0"

    # Database
    database_url: str = "sqlite:///./healthtech_rag.db"

    # JWT
    jwt_secret_key: str = ""
    jwt_algorithm: str = "HS256"
    jwt_access_token_expire_minutes: int = 15

    # Public API and request limits
    frontend_origins: str = "http://localhost:3000"
    llm_timeout_seconds: int = 30
    retrieval_timeout_seconds: int = 60
    max_output_tokens: int = 600
    max_conversation_turns: int = 12
    max_history_message_chars: int = 2000
    max_upload_bytes: int = 10 * 1024 * 1024
    max_webhook_bytes: int = 64 * 1024
    enable_query_rewriting: bool = False
    rate_limit_chat_per_minute: int = 20
    rate_limit_auth_per_minute: int = 5

    # Admin seeding
    admin_email: str = ""
    admin_password: str = ""

    # Retrieval
    retrieval_top_k: int = 10
    rerank_top_n: int = 4
    max_context_chunks: int = 4
    reranker_model: str = "cross-encoder/ms-marco-MiniLM-L-6-v2"
    reranker_local_files_only: bool = True

    # Guardrails
    enable_pii_redaction: bool = True
    enable_prompt_injection_check: bool = True
    enable_hallucination_check: bool = False
    confidence_threshold: float = 0.01028770
    # spaCy model used by Presidio; small model keeps image size/RAM low on Render
    spacy_model: str = "en_core_web_sm"

    # LangSmith
    langchain_tracing_v2: bool = False
    langchain_api_key: str = ""
    langchain_project: str = "healthtech-rag"

    # Ingestion
    ingest_batch_size: int = 32
    ingest_webhook_secret: str = ""

    @field_validator("groq_api_key")
    @classmethod
    def warn_missing_groq_key(cls, v: str) -> str:
        if not v:
            import warnings
            warnings.warn("GROQ_API_KEY is not set.", stacklevel=2)
        return v

    @field_validator("openai_api_key")
    @classmethod
    def warn_missing_openai_key(cls, v: str) -> str:
        if not v:
            import warnings
            warnings.warn("OPENAI_API_KEY is not set.", stacklevel=2)
        return v


def validate_required_env() -> list[str]:
    """
    Return a list of missing required environment variables with a readable message.

    Required in all environments:
    - JWT_SECRET_KEY (must be >= 32 chars; also validated in app.main)
    - The API key for the configured LLM_PROVIDER
    - The API key for the configured EMBEDDING_PROVIDER (if cloud-based)
    - REDIS_URL (rate limiting fails closed without it)
    """
    errors: list[str] = []

    s = get_settings()
    secret = os.environ.get("JWT_SECRET_KEY") or s.jwt_secret_key or ""
    if not secret:
        errors.append(
            "JWT_SECRET_KEY is not set. Set a random value of at least 32 characters. "
            'Generate one with: python -c "import secrets; print(secrets.token_urlsafe(48))"'
        )
    elif len(secret.strip()) < 32:
        errors.append("JWT_SECRET_KEY must be at least 32 characters long.")
    provider_keys = {
        "groq": ("GROQ_API_KEY", s.groq_api_key),
        "openai": ("OPENAI_API_KEY", s.openai_api_key),
        "anthropic": ("ANTHROPIC_API_KEY", s.anthropic_api_key),
        "gemini": ("GEMINI_API_KEY", s.gemini_api_key),
        "openrouter": ("OPENROUTER_API_KEY", s.openrouter_api_key),
    }
    if s.llm_provider in provider_keys:
        env_name, value = provider_keys[s.llm_provider]
        if not value:
            errors.append(
                f"{env_name} is not set but LLM_PROVIDER={s.llm_provider} requires it."
            )

    if s.embedding_provider == "openai" and not s.openai_api_key:
        errors.append("OPENAI_API_KEY is not set but EMBEDDING_PROVIDER=openai requires it.")
    if s.embedding_provider == "ollama":
        errors.append(
            "EMBEDDING_PROVIDER=ollama requires a running Ollama server at OLLAMA_BASE_URL. "
            "Ollama cannot run on Render. Use EMBEDDING_PROVIDER=fastembed or 'huggingface' instead."
        )

    if s.app_env == "production" and s.redis_url in ("", "redis://localhost:6379/0"):
        errors.append(
            "REDIS_URL is not set to a production Redis (e.g. Upstash rediss://...); "
            "rate limiting fails closed without it."
        )

    return errors


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
