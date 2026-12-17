"""sql/seed_catalog_staat.sql, sql/seed_catalog_hello_app.sql, sql/seed_catalog_contacts_app.sql and
sql/seed_catalog_user_profile.sql against a real PostgreSQL: they run (twice), and what they insert is
what the API itself would have stored and published."""

from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import URL, create_engine, text

from app.api.routes.catalog import tool_problems
from app.schemas import AppSpec, BackendSpec, ToolSpec

SEED_SQL = Path(__file__).parent.parent / "sql" / "seed_catalog_staat.sql"
HELLO_APP_SQL = Path(__file__).parent.parent / "sql" / "seed_catalog_hello_app.sql"
CONTACTS_APP_SQL = Path(__file__).parent.parent / "sql" / "seed_catalog_contacts_app.sql"
USER_PROFILE_SQL = Path(__file__).parent.parent / "sql" / "seed_catalog_user_profile.sql"

BACKENDS = ["assistant", "contacts", "insights"]
TOOLS = ["assistant_ask", "assistant_chat", "contacts_search", "insights_get"]


def run_seed(url: URL, script: Path = SEED_SQL) -> int:
    """Runs the script, as you would with psql; returns the number of revisions afterwards."""
    engine = create_engine(url)
    with engine.begin() as connection:
        connection.exec_driver_sql(script.read_text())
    with engine.connect() as connection:
        revisions = connection.execute(text("SELECT count(*) FROM catalog_revisions")).scalar_one()
    engine.dispose()
    return revisions


def entries(api: TestClient, kind: str) -> dict[str, dict]:
    response = api.get(f"/api/catalog/{kind}")
    assert response.status_code == 200, response.text
    return {item["name"]: item for item in response.json()["items"]}


def test_the_seed_publishes_the_staat_backends_and_tools(api: TestClient, schema_url: URL) -> None:
    assert run_seed(schema_url) == 7

    backends, tools = entries(api, "backends"), entries(api, "tools")
    assert (sorted(backends), sorted(tools)) == (BACKENDS, TOOLS)
    for item in [*backends.values(), *tools.values()]:
        assert item["state"] == "published", item["name"]
        assert (item["updatedBy"], item["publishedByName"]) == ("seed", "Seed script")

    # Stored as the API stores a spec: valid, every default filled in, nothing publish would refuse.
    for name, item in backends.items():
        spec = BackendSpec.model_validate(item["published"])
        assert spec.model_dump(mode="json") == item["published"], name
        assert spec.name == name
    for name, item in tools.items():
        spec = ToolSpec.model_validate(item["published"])
        assert spec.model_dump(mode="json") == item["published"], name
        assert spec.tool_name == name
        assert tool_problems(spec) == [], name
        assert spec.backend in backends, name

    history = api.get("/api/catalog/tools/contacts_search/revisions").json()["items"]
    assert [revision["version"] for revision in history] == [1]


def test_the_seed_can_run_again(api: TestClient, schema_url: URL) -> None:
    run_seed(schema_url)
    assert run_seed(schema_url) == 7  # nothing changed: no new revisions

    # A record edited and published in the UI meanwhile is put back, as a new revision.
    engine = create_engine(schema_url)
    with engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE catalog_revisions SET spec = spec || '{\"enabled\": false}' "
                "WHERE kind = 'backend' AND name = 'contacts'"
            )
        )
    engine.dispose()
    assert run_seed(schema_url) == 8
    history = api.get("/api/catalog/backends/contacts/revisions").json()["items"]
    assert [revision["version"] for revision in history] == [2, 1]
    assert history[0]["spec"]["enabled"] is True


def test_the_hello_app_seed_publishes_an_app_and_the_tool_that_opens_it(
    api: TestClient, schema_url: URL, sign
) -> None:
    assert run_seed(schema_url, HELLO_APP_SQL) == 2
    assert run_seed(schema_url, HELLO_APP_SQL) == 2  # again: nothing changed

    app, tool = entries(api, "apps")["hello"], entries(api, "tools")["hello_greet"]
    for item in (app, tool):
        assert item["state"] == "published", item["name"]
    assert entries(api, "backends") == {}  # the page needs only a name: nothing to call
    assert AppSpec.model_validate(app["published"]).model_dump(mode="json") == app["published"]
    spec = ToolSpec.model_validate(tool["published"])
    assert spec.model_dump(mode="json") == tool["published"]
    assert tool_problems(spec) == []
    assert (spec.backend, spec.method, spec.path, spec.app) == (None, None, None, "hello")

    catalog = api.get("/api/catalog/published", headers={"Authorization": f"Bearer {sign()}"}).json()
    assert [a["name"] for a in catalog["apps"]] == ["hello"]
    assert [(t["group"], t["name"], t["app"]) for t in catalog["tools"]] == [("hello", "greet", "hello")]
    assert not {"backend", "method", "path"} & set(catalog["tools"][0])


def test_the_user_profile_seed_publishes_the_tool_and_this_api_as_its_backend(
    api: TestClient, schema_url: URL, sign
) -> None:
    assert run_seed(schema_url, USER_PROFILE_SQL) == 2
    assert run_seed(schema_url, USER_PROFILE_SQL) == 2  # again: nothing changed

    backend, tool = entries(api, "backends")["workspace"], entries(api, "tools")["user_profile"]
    for item in (backend, tool):
        assert item["state"] == "published", item["name"]
    backend_spec = BackendSpec.model_validate(backend["published"])
    assert backend_spec.model_dump(mode="json") == backend["published"]
    assert backend_spec.auth == "obo"  # the user's own token, exchanged: GET /api/me answers for them
    spec = ToolSpec.model_validate(tool["published"])
    assert spec.model_dump(mode="json") == tool["published"]
    assert tool_problems(spec) == []
    assert (spec.backend, spec.method, spec.path) == ("workspace", "GET", "/api/me")
    assert spec.input_schema["properties"] == {}  # the agent passes nothing about the user

    catalog = api.get("/api/catalog/published", headers={"Authorization": f"Bearer {sign()}"}).json()
    assert [(t["group"], t["name"]) for t in catalog["tools"]] == [("user", "profile")]


def test_the_contacts_app_seed_publishes_an_app_that_gets_its_data_and_a_tool_that_opens_it(
    api: TestClient, schema_url: URL, sign
) -> None:
    assert run_seed(schema_url) == 7
    assert run_seed(schema_url, CONTACTS_APP_SQL) == 9  # the app and show_contacts
    assert run_seed(schema_url, CONTACTS_APP_SQL) == 9  # again: nothing changed

    app, tools = entries(api, "apps")["contacts"], entries(api, "tools")
    show, search = tools["show_contacts"], tools["contacts_search"]
    for item in (app, show, search):
        assert item["state"] == "published", item["name"]
    app_spec = AppSpec.model_validate(app["published"])
    assert app_spec.model_dump(mode="json") == app["published"]
    assert (app_spec.display, app_spec.tools) == ("drawer", ["contacts_search"])
    spec = ToolSpec.model_validate(show["published"])
    assert spec.model_dump(mode="json") == show["published"]
    assert tool_problems(spec) == []
    assert (spec.backend, spec.app) == (None, "contacts")
    # The data tool stays as the STAAT seed made it: no app opens when the agent searches.
    assert "app" not in search["published"]
    history = api.get("/api/catalog/tools/contacts_search/revisions").json()["items"]
    assert [revision["version"] for revision in history] == [1]

    catalog = api.get("/api/catalog/published", headers={"Authorization": f"Bearer {sign()}"}).json()
    served_app = next(a for a in catalog["apps"] if a["name"] == "contacts")
    assert (served_app["display"], served_app["tools"]) == ("drawer", ["contacts_search"])
    by_name = {f"{t['group']}_{t['name']}": t for t in catalog["tools"]}
    assert by_name["show_contacts"]["app"] == "contacts"
    assert "backend" not in by_name["show_contacts"]
    assert "app" not in by_name["contacts_search"]
