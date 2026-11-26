"""Health probes, CORS and settings."""

import pytest
from pydantic import ValidationError

from app.core.config import Settings, settings

UI_ORIGIN = settings.cors_origins[0]


def test_liveness_needs_neither_a_token_nor_a_database(anonymous):
    response = anonymous.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_ready_when_the_database_answers(api):
    assert api.get("/readyz").json() == {"status": "ok"}


def test_not_ready_without_the_database(anonymous):
    response = anonymous.get("/readyz")
    assert response.status_code == 503
    assert response.json() == {"detail": "The database is unavailable."}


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


# The browser hides a response without the CORS header, so errors need it as well.
def test_a_sign_in_error_reaches_the_web_app(anonymous):
    response = anonymous.get("/api/projects", headers={"Origin": UI_ORIGIN})
    assert response.status_code == 401
    assert response.headers["access-control-allow-origin"] == UI_ORIGIN


def test_a_database_error_reaches_the_web_app(no_database):
    response = no_database.get("/api/projects", headers={"Origin": UI_ORIGIN})
    assert response.status_code == 503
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


def test_api_docs_are_scalar(anonymous):
    docs = anonymous.get("/docs")
    assert docs.status_code == 200
    assert "@scalar/api-reference@" in docs.text
    assert "/openapi.json" in docs.text
    # Nothing on the page sends our API description to Scalar's cloud.
    assert '"agent": {"disabled": true}' in docs.text
    assert '"showDeveloperTools": "never"' in docs.text
    # Swagger UI and ReDoc are switched off.
    assert anonymous.get("/redoc").status_code == 404


def test_settings_from_the_environment(monkeypatch):
    monkeypatch.setenv("ENTRA_TENANT_ID", "tenant")
    monkeypatch.setenv("ENTRA_API_AUDIENCE", "api://one, two")
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:secret@db.example:5432/app?sslmode=require")
    monkeypatch.setenv("CORS_ORIGINS", "https://a.example,https://b.example")
    from_environment = Settings(_env_file=None)
    assert from_environment.entra_api_audience == ["api://one", "two"]
    assert from_environment.cors_origins == ["https://a.example", "https://b.example"]
    # A plain PostgreSQL URL is used with the psycopg 3 driver.
    assert (
        from_environment.database_url
        == "postgresql+psycopg://user:secret@db.example:5432/app?sslmode=require"
    )


@pytest.mark.parametrize("name", ["ENTRA_TENANT_ID", "ENTRA_API_AUDIENCE", "DATABASE_URL"])
def test_required_settings_must_not_be_empty(monkeypatch, name):
    monkeypatch.setenv(name, "")
    with pytest.raises(ValidationError, match=name.lower()):
        Settings(_env_file=None)
