"""Phase 6 deployment-readiness / security regression tests."""

from __future__ import annotations

import time
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.auth.jwt_handler import create_access_token, hash_password
from app.database import SessionLocal, init_db
from app.main import app
from app.models.user import User

client = TestClient(app)


@pytest.fixture(scope="module", autouse=True)
def _db():
    init_db()
    yield


def make_user(roles: list[str], suffix: str = "") -> tuple[str, str]:
    email = f"p6{suffix}_{uuid.uuid4().hex[:8]}@example.com"
    db = SessionLocal()
    try:
        uid = str(uuid.uuid4())
        from datetime import UTC, datetime

        db.add(
            User(
                id=uid,
                email=email,
                hashed_password=hash_password("StrongPassword123!"),
                roles=",".join(roles),
                created_at=datetime.now(UTC),
            )
        )
        db.commit()
        return uid, create_access_token(subject=uid, roles=roles)
    finally:
        db.close()


def hdr(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_llm_error_returns_5xx_quickly():
    """Mocked Groq/LLM raising must surface as 503, not hang or 200."""
    from app.retrieval.retriever import RetrievedChunk

    _, token = make_user(["all-employees"], "llm")
    chunks = [RetrievedChunk("c1", "PTO is 20 days", 0.95, {"filename": "x.md"})]
    mock_llm = MagicMock()
    mock_llm.ainvoke = AsyncMock(side_effect=RuntimeError("groq unavailable"))
    start = time.perf_counter()
    with (
        patch("app.api.chat.rewrite_query", new=AsyncMock(return_value=["q"])),
        patch("app.api.chat.retrieve_and_rerank", return_value=chunks),
        patch("app.api.chat.get_llm", return_value=mock_llm),
    ):
        resp = client.post("/api/v1/chat", json={"query": "PTO?"}, headers=hdr(token))
    elapsed = time.perf_counter() - start
    assert resp.status_code == 503
    # Fails fast relative to the 30s LLM timeout (cold guardrail load may add seconds).
    assert elapsed < 30


def test_retrieval_acl_does_not_leak_across_roles():
    """Role A's filter must never contain role B's tag (no cross-role cache leak)."""
    from app.retrieval import retriever

    seen: list[str] = []

    class FakeEmbedder:
        def embed_query(self, _q):
            return [0.1, 0.2]

    class FakeStore:
        def similarity_search_by_vector_with_relevance_scores(self, _e, **kw):
            seen.append(str(kw.get("filter")))
            return []

    orig_embed, orig_store, orig_norm = retriever.get_embedder, retriever.get_vector_store, retriever.normalize_query
    retriever.get_embedder = FakeEmbedder  # type: ignore
    retriever.get_vector_store = FakeStore  # type: ignore
    retriever.normalize_query = lambda q: (q, [])  # type: ignore
    try:
        retriever.retrieve("salary bands", ["hr-team"])
        retriever.retrieve("salary bands", ["engineering"])
    finally:
        retriever.get_embedder, retriever.get_vector_store, retriever.normalize_query = orig_embed, orig_store, orig_norm  # type: ignore
    assert "hr-team" in seen[0] and "engineering" not in seen[0]
    assert "engineering" in seen[1] and "hr-team" not in seen[1]


def test_no_token_minting_endpoint_and_forged_admin_rejected():
    """No /api/v1/token endpoint; a forged admin claim in JWT is ignored (DB roles win)."""
    resp = client.post("/api/v1/token", json={"user_id": "x", "roles": ["admin"]})
    assert resp.status_code == 404

    uid, _ = make_user(["user"], "forge")
    forged = create_access_token(subject=uid, roles=["admin"])
    resp = client.post(
        "/api/v1/ingest/file",
        files={"file": ("a.txt", b"hello", "text/plain")},
        headers=hdr(forged),
    )
    assert resp.status_code == 403  # DB role is 'user', forged claim ignored


def test_signup_assigns_default_role_only():
    email = f"p6signup_{uuid.uuid4().hex[:8]}@example.com"
    resp = client.post("/api/v1/signup", json={"email": email, "password": "StrongPassword123!"})
    assert resp.status_code == 201
    db = SessionLocal()
    try:
        user = db.query(User).filter(User.email == email).first()
        assert user is not None
        assert user.get_roles() == ["all-employees"]
    finally:
        db.query(User).filter(User.email == email).delete()
        db.commit()
        db.close()


def test_ingest_rejects_arbitrary_paths_and_types():
    _, admin_token = make_user(["admin"], "ing")
    # Removed directory-ingestion route: arbitrary server paths cannot be ingested.
    resp = client.post("/api/v1/ingest/directory", params={"directory": "/etc"}, headers=hdr(admin_token))
    assert resp.status_code == 404
    # Path-traversal filename with unsupported extension is rejected.
    resp = client.post(
        "/api/v1/ingest/file",
        files={"file": ("../../evil.exe", b"MZ", "application/octet-stream")},
        headers=hdr(admin_token),
    )
    assert resp.status_code == 415


def test_feedback_requires_auth_and_records_rating():
    _, token = make_user(["all-employees"], "fb")
    unauth = client.post("/api/v1/feedback", json={"request_id": "r1", "rating": "up"})
    assert unauth.status_code in (401, 403)
    ok = client.post("/api/v1/feedback", json={"request_id": "r1", "rating": "up"}, headers=hdr(token))
    assert ok.status_code == 200
    bad = client.post("/api/v1/feedback", json={"request_id": "r1", "rating": "meh"}, headers=hdr(token))
    assert bad.status_code == 422


def test_ready_endpoint_shape():
    resp = client.get("/ready")
    assert resp.status_code in (200, 503)
    body = resp.json()
    assert "ready" in body and "components" in body
