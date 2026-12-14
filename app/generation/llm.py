"""
LLM factory.
Providers: openai | anthropic | groq | gemini | openrouter
"""

from __future__ import annotations

import structlog
from langchain_core.language_models.chat_models import BaseChatModel

from app.config import get_settings

logger = structlog.get_logger(__name__)
settings = get_settings()
_llm_instance: BaseChatModel | None = None
_llm_initialization_error: Exception | None = None


def get_llm() -> BaseChatModel:
    if _llm_instance is not None:
        return _llm_instance
    if _llm_initialization_error is not None:
        raise RuntimeError("The configured LLM client failed to initialize.") from _llm_initialization_error
    raise RuntimeError("The configured LLM client has not been initialized.")


def initialize_llm() -> BaseChatModel:
    """Create the configured provider client once during application startup."""
    global _llm_instance, _llm_initialization_error
    if _llm_instance is not None:
        return _llm_instance
    try:
        _llm_instance = _build_configured_llm()
        _llm_initialization_error = None
        return _llm_instance
    except Exception as exc:
        _llm_initialization_error = exc
        logger.error(
            "llm_initialization_failed",
            provider=settings.llm_provider,
            error_type=type(exc).__name__,
        )
        raise


def _build_configured_llm() -> BaseChatModel:
    if settings.llm_provider == "anthropic":
        return _build_anthropic()
    if settings.llm_provider == "groq":
        return _build_groq()
    if settings.llm_provider == "gemini":
        return _build_gemini()
    if settings.llm_provider == "openrouter":
        return _build_openrouter()
    return _build_openai()


def _build_openai() -> BaseChatModel:
    from langchain_openai import ChatOpenAI
    logger.info("loading_llm", provider="openai", model=settings.openai_chat_model)
    return ChatOpenAI(
        model=settings.openai_chat_model,
        openai_api_key=settings.openai_api_key,
        temperature=0.1,
        max_tokens=settings.max_output_tokens,
        timeout=settings.llm_timeout_seconds,
        max_retries=1,
    )


def _build_groq() -> BaseChatModel:
    from langchain_groq import ChatGroq
    logger.info("loading_llm", provider="groq", model=settings.groq_model)
    return ChatGroq(
        model=settings.groq_model,
        groq_api_key=settings.groq_api_key,
        temperature=0.1,
        max_tokens=settings.max_output_tokens,
        timeout=settings.llm_timeout_seconds,
        max_retries=1,
    )


def _build_anthropic() -> BaseChatModel:
    from langchain_anthropic import ChatAnthropic
    logger.info("loading_llm", provider="anthropic", model=settings.anthropic_model)
    return ChatAnthropic(
        model=settings.anthropic_model,
        anthropic_api_key=settings.anthropic_api_key,
        temperature=0.1,
        max_tokens=settings.max_output_tokens,
        timeout=settings.llm_timeout_seconds,
        max_retries=1,
    )


def _build_gemini() -> BaseChatModel:
    from langchain_google_genai import ChatGoogleGenerativeAI
    logger.info("loading_llm", provider="gemini", model=settings.gemini_model)
    return ChatGoogleGenerativeAI(
        model=settings.gemini_model,
        google_api_key=settings.gemini_api_key,
        temperature=0.1,
        max_output_tokens=settings.max_output_tokens,
        timeout=settings.llm_timeout_seconds,
        max_retries=1,
    )


def _build_openrouter() -> BaseChatModel:
    from langchain_openai import ChatOpenAI
    logger.info("loading_llm", provider="openrouter", model=settings.openrouter_model)
    return ChatOpenAI(
        model=settings.openrouter_model,
        openai_api_key=settings.openrouter_api_key,
        openai_api_base=settings.openrouter_base_url,
        temperature=0.1,
        max_tokens=settings.max_output_tokens,
        timeout=settings.llm_timeout_seconds,
        max_retries=1,
    )
