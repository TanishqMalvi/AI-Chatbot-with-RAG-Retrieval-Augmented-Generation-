"""Redis-backed fixed-window rate limiting for authenticated and public routes."""

from __future__ import annotations

import asyncio
import hashlib
import time
from functools import lru_cache
from threading import Lock

import structlog
from fastapi import Depends, HTTPException, Request, status
from redis import Redis

from app.auth.jwt_handler import UserContext, get_current_user
from app.config import get_settings

logger = structlog.get_logger(__name__)
settings = get_settings()
_WINDOW_SECONDS = 60
_memory_counts: dict[str, int] = {}
_memory_lock = Lock()


@lru_cache(maxsize=1)
def _redis_client() -> Redis:
    return Redis.from_url(
        settings.redis_url,
        socket_connect_timeout=3,
        socket_timeout=3,
        decode_responses=True,
    )


def _increment_redis(key: str) -> int:
    client = _redis_client()
    with client.pipeline() as pipeline:
        pipeline.incr(key)
        pipeline.expire(key, _WINDOW_SECONDS + 1)
        count, _ = pipeline.execute()
    return int(count)


def _increment_memory(key: str, current_window: int) -> int:
    with _memory_lock:
        for existing in list(_memory_counts):
            if existing.rsplit(":", 1)[-1] != str(current_window):
                del _memory_counts[existing]
        _memory_counts[key] = _memory_counts.get(key, 0) + 1
        return _memory_counts[key]


async def enforce_rate_limit(
    request: Request,
    scope: str,
    *,
    user_id: str | None = None,
    use_ip: bool = True,
    limit: int,
) -> None:
    now = int(time.time())
    window = now // _WINDOW_SECONDS
    client_ip = request.client.host if request.client else "unknown"
    identities = [("ip", client_ip)] if use_ip else []
    if user_id:
        identities.append(("user", user_id))

    try:
        for kind, identity in identities:
            digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()
            key = f"ratelimit:{scope}:{kind}:{digest}:{window}"
            if settings.app_env == "test":
                count = await asyncio.to_thread(_increment_memory, key, window)
            else:
                try:
                    count = await asyncio.to_thread(_increment_redis, key)
                except Exception as exc:
                    logger.warning(
                        "rate_limit_redis_unavailable_using_memory",
                        scope=scope,
                        error_type=type(exc).__name__,
                    )
                    count = await asyncio.to_thread(_increment_memory, key, window)
            if count > limit:
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail="Too many requests. Please try again later.",
                    headers={"Retry-After": str(_WINDOW_SECONDS - now % _WINDOW_SECONDS)},
                )
    except HTTPException:
        raise


async def limit_signup(request: Request) -> None:
    email = await _request_email(request)
    await enforce_rate_limit(
        request,
        "signup",
        user_id=email,
        limit=settings.rate_limit_auth_per_minute,
    )


async def limit_login(request: Request) -> None:
    email = await _request_email(request)
    await enforce_rate_limit(
        request,
        "login",
        user_id=email,
        limit=settings.rate_limit_auth_per_minute,
    )


async def _request_email(request: Request) -> str | None:
    try:
        body = await request.json()
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(body, dict):
        return None
    email = body.get("email")
    return email.strip().lower() if isinstance(email, str) and email.strip() else None


async def limit_chat(
    request: Request,
    user: UserContext = Depends(get_current_user),
) -> None:
    await enforce_rate_limit(
        request,
        "chat",
        user_id=user.user_id,
        use_ip=False,
        limit=settings.rate_limit_chat_per_minute,
    )
