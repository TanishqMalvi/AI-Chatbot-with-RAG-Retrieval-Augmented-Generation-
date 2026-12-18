from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.main import configure_cors, settings


def _preflight(client: TestClient, origin: str):
    return client.options(
        "/api/v1/chat/stream",
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "authorization,content-type",
        },
    )


def test_cors_preflight_allows_configured_origin(monkeypatch):
    monkeypatch.setattr(settings, "frontend_origins", "https://my-site.netlify.app")
    monkeypatch.setattr(settings, "allow_netlify_deploy_previews", False)
    test_app = FastAPI()
    configure_cors(test_app)
    client = TestClient(test_app)

    response = _preflight(client, "https://my-site.netlify.app")

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "https://my-site.netlify.app"
    assert response.headers["access-control-allow-credentials"] == "true"


def test_cors_preflight_rejects_unconfigured_origin(monkeypatch):
    monkeypatch.setattr(settings, "frontend_origins", "https://my-site.netlify.app")
    monkeypatch.setattr(settings, "allow_netlify_deploy_previews", False)
    test_app = FastAPI()
    configure_cors(test_app)
    client = TestClient(test_app)

    response = _preflight(client, "https://attacker.example")

    assert response.status_code == 400
    assert "access-control-allow-origin" not in response.headers
