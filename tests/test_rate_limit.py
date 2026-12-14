"""Tests for request throttling."""

from __future__ import annotations

import asyncio
import uuid

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from app.config import get_settings
from app.security.rate_limit import enforce_rate_limit, limit_login


def _request(ip: str = "127.0.0.1", body: bytes = b"") -> Request:
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/test",
        "raw_path": b"/test",
        "query_string": b"",
        "headers": [],
        "client": (ip, 12345),
        "server": ("testserver", 80),
    }
    sent = False

    async def receive():
        nonlocal sent
        if sent:
            return {"type": "http.disconnect"}
        sent = True
        return {"type": "http.request", "body": body, "more_body": False}

    return Request(scope, receive)


def test_rate_limit_counts_per_user_and_ip(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "app_env", "test")
    user_id = str(uuid.uuid4())
    request = _request()

    asyncio.run(enforce_rate_limit(request, "chat-test", user_id=user_id, limit=1))
    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(
            enforce_rate_limit(
                _request("127.0.0.2"),
                "chat-test",
                user_id=user_id,
                limit=1,
            )
        )

    assert exc_info.value.status_code == 429

    ip_scope = f"chat-ip-test-{uuid.uuid4()}"
    asyncio.run(enforce_rate_limit(request, ip_scope, user_id=str(uuid.uuid4()), limit=1))
    with pytest.raises(HTTPException) as ip_exc:
        asyncio.run(
            enforce_rate_limit(
                request,
                ip_scope,
                user_id=str(uuid.uuid4()),
                limit=1,
            )
        )
    assert ip_exc.value.status_code == 429


def test_login_rate_limit_counts_email_across_client_ips(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "app_env", "test")
    monkeypatch.setattr(settings, "rate_limit_auth_per_minute", 1)
    body = b'{"email":"person@example.com","password":"ignored"}'

    asyncio.run(limit_login(_request("127.0.0.1", body)))
    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(limit_login(_request("127.0.0.2", body)))

    assert exc_info.value.status_code == 429


def test_rate_limit_can_skip_proxy_ip_bucket(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "app_env", "test")
    scope = f"chat-proxy-test-{uuid.uuid4()}"

    asyncio.run(
        enforce_rate_limit(
            _request("127.0.0.1"),
            scope,
            user_id="first-user",
            use_ip=False,
            limit=1,
        )
    )
    asyncio.run(
        enforce_rate_limit(
            _request("127.0.0.1"),
            scope,
            user_id="second-user",
            use_ip=False,
            limit=1,
        )
    )


def test_redis_failure_falls_back_to_memory(monkeypatch):
    from app.security import rate_limit

    settings = get_settings()
    monkeypatch.setattr(settings, "app_env", "production")
    memory_calls = []

    def fail_redis(key):
        raise ConnectionError("Redis unavailable")

    def increment_memory(key, window):
        memory_calls.append((key, window))
        return 1

    monkeypatch.setattr(rate_limit, "_increment_redis", fail_redis)
    monkeypatch.setattr(rate_limit, "_increment_memory", increment_memory)

    asyncio.run(
        rate_limit.enforce_rate_limit(
            _request(),
            "redis-fallback-test",
            use_ip=True,
            limit=1,
        )
    )

    assert len(memory_calls) == 1
