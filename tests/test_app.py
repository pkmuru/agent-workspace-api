"""Health probes, CORS and settings."""

from __future__ import annotations

import pytest
from conftest import UI_ORIGIN, make_settings
from pydantic import ValidationError

from app.core.config import Settings


def test_liveness_needs_neither_a_token_nor_a_database(anonymous):
    response = anonymous.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_readiness_follows_the_database(anonymous, api):
    assert api.get("/readyz").json() == {"status": "ok"}
    down = anonymous.get("/readyz")
    assert down.status_code == 503
    assert down.json() == {"detail": "The database is unavailable."}


def test_the_web_app_may_call_from_its_origin(anonymous):
    preflight = anonymous.options(
        "/api/projects/123",
        headers={
            "Origin": UI_ORIGIN,
            "Access-Control-Request-Method": "PATCH",
            "Access-Control-Request-Headers": "authorization,content-type",
        },
    )
    assert preflight.status_code == 200
    assert preflight.headers["access-control-allow-origin"] == UI_ORIGIN
    assert "PATCH" in preflight.headers["access-control-allow-methods"]
    assert "authorization" in preflight.headers["access-control-allow-headers"].lower()

    elsewhere = anonymous.options(
        "/api/projects",
        headers={"Origin": "https://elsewhere.example", "Access-Control-Request-Method": "GET"},
    )
    assert elsewhere.status_code == 400
    assert "access-control-allow-origin" not in elsewhere.headers


def test_errors_reach_the_web_app_too(anonymous, no_database):
    """The browser hides a response without the CORS header, so errors need it as well."""
    for response in (
        anonymous.get("/api/projects", headers={"Origin": UI_ORIGIN}),  # 401
        no_database.get("/api/projects", headers={"Origin": UI_ORIGIN}),  # 503
    ):
        assert response.headers["access-control-allow-origin"] == UI_ORIGIN


def test_api_docs_describe_the_routes(anonymous):
    paths = anonymous.get("/openapi.json").json()["paths"]
    assert set(paths) == {
        "/healthz",
        "/readyz",
        "/api/people",
        "/api/projects",
        "/api/projects/{project_id}",
        "/api/threads/{thread_id}/project",
    }
    assert paths["/api/people"]["get"]["security"] == [{"HTTPBearer": []}]
    assert "security" not in paths["/healthz"]["get"]


def test_settings_from_the_environment(monkeypatch):
    monkeypatch.setenv("ENTRA_TENANT_ID", "tenant")
    monkeypatch.setenv("ENTRA_API_AUDIENCE", "api://one, two")
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:secret@db.example:5432/app?sslmode=require")
    monkeypatch.setenv("CORS_ORIGINS", "https://a.example,https://b.example")
    settings = Settings(_env_file=None)
    assert settings.entra_api_audience == ["api://one", "two"]
    assert settings.cors_origins == ["https://a.example", "https://b.example"]
    # A plain PostgreSQL URL is used with the psycopg 3 driver.
    assert settings.database_url == "postgresql+psycopg://user:secret@db.example:5432/app?sslmode=require"


@pytest.mark.parametrize("missing", ["entra_tenant_id", "entra_api_audience", "database_url"])
def test_required_settings_must_not_be_empty(missing):
    empty = [] if missing == "entra_api_audience" else ""
    with pytest.raises(ValidationError, match=missing):
        make_settings(**{missing: empty})
