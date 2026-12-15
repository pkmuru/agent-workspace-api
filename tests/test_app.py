"""Health probes, CORS and the API docs."""

from app.core.config import settings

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


def test_the_web_app_can_read_a_claims_challenge(anonymous):
    response = anonymous.get("/healthz", headers={"Origin": UI_ORIGIN})
    assert "www-authenticate" in response.headers["access-control-expose-headers"].lower()


def test_a_database_error_reaches_the_web_app(no_database):
    response = no_database.get("/api/projects", headers={"Origin": UI_ORIGIN})
    assert response.status_code == 503
    assert response.headers["access-control-allow-origin"] == UI_ORIGIN


def test_api_docs_describe_the_routes(anonymous):
    paths = anonymous.get("/openapi.json").json()["paths"]
    assert set(paths) == {
        "/healthz",
        "/readyz",
        "/api/me",
        "/api/people",
        "/api/m365-agents",
        "/api/projects",
        "/api/projects/{project_id}",
        "/api/threads/{thread_id}/project",
        "/api/catalog/access",
        "/api/catalog/options",
        "/api/catalog/classification",
        "/api/catalog/register",
        "/api/catalog/tools/check",
        "/api/catalog/backends",
        "/api/catalog/tools",
        "/api/catalog/apps",
        "/api/catalog/backends/{name}",
        "/api/catalog/tools/{name}",
        "/api/catalog/apps/{name}",
        "/api/catalog/{kind}/{name}",
        "/api/catalog/{kind}/{name}/publish",
        "/api/catalog/{kind}/{name}/unpublish",
        "/api/catalog/{kind}/{name}/revisions",
        "/api/catalog/{kind}/{name}/revisions/{version}/restore",
        "/api/catalog/openapi/operations",
        "/api/catalog/openapi/tool",
        "/api/catalog/published",
        "/api/skills",
        "/api/skills/agents",
        "/api/skills/deleted",
        "/api/skills/agents/{agent_id}",
        "/api/skills/published",
        "/api/skills/{name}",
        "/api/skills/{name}/publish",
        "/api/skills/{name}/unpublish",
        "/api/skills/{name}/revisions",
        "/api/skills/{name}/revisions/{version}",
        "/api/skills/{name}/revisions/{version}/restore",
        "/api/prompts",
        "/api/prompts/preview",
        "/api/prompts/published",
        "/api/prompts/{name}",
        "/api/prompts/{name}/publish",
        "/api/prompts/{name}/unpublish",
        "/api/prompts/{name}/revisions",
        "/api/prompts/{name}/revisions/{version}/restore",
    }
    assert paths["/api/people"]["get"]["security"] == [{"HTTPBearer": []}]
    # The routes for the MCP server and the agents check the bearer token too, outside the
    # router-wide sign-in.
    assert paths["/api/catalog/published"]["get"]["security"] == [{"HTTPBearer": []}]
    assert paths["/api/skills/published"]["get"]["security"] == [{"HTTPBearer": []}]
    assert paths["/api/prompts/published"]["get"]["security"] == [{"HTTPBearer": []}]
    assert paths["/api/skills/{name}/revisions/{version}"]["get"]["security"] == [{"HTTPBearer": []}]
    # The specs are in the docs: they are the contracts with the MCP server and the agents.
    schemas = anonymous.get("/openapi.json").json()["components"]["schemas"]
    assert {"BackendSpec", "ToolSpec", "ServedTool", "PublishedCatalog"} <= set(schemas)
    assert {"SkillSpec", "PublishedSkills", "SkillRevisionOut"} <= set(schemas)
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
