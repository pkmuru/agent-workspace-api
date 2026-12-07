"""The seed scripts sql/seed_catalog_*.sql against a real PostgreSQL: each runs (twice), and what
it inserts is what the API itself would have stored and published."""

import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from jsonschema.validators import validator_for
from sqlalchemy import URL, create_engine, text

from app.api.routes.catalog import tool_problems
from app.schemas import BackendSpec, ToolSpec

STAAT_SQL = Path(__file__).parent.parent / "sql" / "seed_catalog_staat.sql"
DOCUMENTS_SQL = Path(__file__).parent.parent / "sql" / "seed_catalog_documents.sql"
# A deck and a workbook as the agent writes them: arguments of the two documents tools.
EXAMPLE_DECK = Path(__file__).parent / "data" / "presentation.example.json"
EXAMPLE_WORKBOOK = Path(__file__).parent / "data" / "workbook.example.json"


def run_seed(url: URL, script: Path) -> int:
    """Runs the script, as you would with psql; returns the number of revisions afterwards."""
    engine = create_engine(url)
    with engine.begin() as connection:
        # exec_driver_sql reads % as a placeholder (psql does not): %% is one %.
        connection.exec_driver_sql(script.read_text().replace("%", "%%"))
    with engine.connect() as connection:
        revisions = connection.execute(text("SELECT count(*) FROM catalog_revisions")).scalar_one()
    engine.dispose()
    return revisions


def entries(api: TestClient, kind: str) -> dict[str, dict]:
    response = api.get(f"/api/catalog/{kind}")
    assert response.status_code == 200, response.text
    return {item["name"]: item for item in response.json()["items"]}


@pytest.mark.parametrize(
    ("script", "backend_names", "tool_names"),
    [
        pytest.param(
            STAAT_SQL,
            ["assistant", "contacts", "insights"],
            ["assistant_ask", "assistant_chat", "contacts_search", "insights_get"],
            id="staat",
        ),
        pytest.param(
            DOCUMENTS_SQL,
            ["workspace"],
            ["documents_create_presentation", "documents_create_workbook"],
            id="documents",
        ),
    ],
)
def test_the_seed_publishes_its_backends_and_tools(
    api: TestClient, schema_url: URL, script: Path, backend_names: list[str], tool_names: list[str]
) -> None:
    assert run_seed(schema_url, script) == len(backend_names) + len(tool_names)

    backends, tools = entries(api, "backends"), entries(api, "tools")
    assert (sorted(backends), sorted(tools)) == (backend_names, tool_names)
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

    history = api.get(f"/api/catalog/tools/{tool_names[0]}/revisions").json()["items"]
    assert [revision["version"] for revision in history] == [1]


def test_the_seed_can_run_again(api: TestClient, schema_url: URL) -> None:
    run_seed(schema_url, STAAT_SQL)
    assert run_seed(schema_url, STAAT_SQL) == 7  # nothing changed: no new revisions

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
    assert run_seed(schema_url, STAAT_SQL) == 8
    history = api.get("/api/catalog/backends/contacts/revisions").json()["items"]
    assert [revision["version"] for revision in history] == [2, 1]
    assert history[0]["spec"]["enabled"] is True


def test_the_seeds_leave_each_others_records_alone(api: TestClient, schema_url: URL) -> None:
    run_seed(schema_url, STAAT_SQL)
    assert run_seed(schema_url, DOCUMENTS_SQL) == 7 + 3
    assert run_seed(schema_url, DOCUMENTS_SQL) == 10  # again: nothing changed
    assert run_seed(schema_url, STAAT_SQL) == 10
    assert (len(entries(api, "backends")), len(entries(api, "tools"))) == (4, 6)


def object_schemas(node: Any, where: str = "$") -> Iterator[tuple[str, dict[str, Any]]]:
    """Every object schema in a JSON Schema, with where it is."""
    if isinstance(node, dict):
        if "properties" in node:
            yield where, node
        for key, value in node.items():
            yield from object_schemas(value, f"{where}.{key}")
    elif isinstance(node, list):
        for index, value in enumerate(node):
            yield from object_schemas(value, f"{where}[{index}]")


def render(template: dict[str, Any], arguments: dict[str, Any]) -> dict[str, Any]:
    """The body the MCP server sends for a template of whole arguments ("${args.x}"), as
    src/staat_mcp/catalog/specs.py renders it: the argument itself, and an empty one left out."""
    body = {}
    for key, value in template.items():
        whole = re.fullmatch(r"\$\{args\.(\w+)\}", value)
        assert whole, f"{key}: {value}"
        if arguments.get(whole.group(1)) not in (None, "", [], {}):
            body[key] = arguments[whole.group(1)]
    return body


@pytest.mark.parametrize(
    ("tool_name", "example", "objects", "named", "named_after_title"),
    [
        pytest.param(
            "documents_create_presentation",
            EXAMPLE_DECK,
            10,  # arguments, slide, table, chart, series, 2 columns, 3 bullets
            "Q3 review.pptx",
            "Q3 client review.pptx",
            id="presentation",
        ),
        pytest.param(
            "documents_create_workbook",
            EXAMPLE_WORKBOOK,
            3,  # arguments, sheet, column
            "Q3 NNM.xlsx",
            "Q3 net new money.xlsx",
            id="workbook",
        ),
    ],
)
def test_the_documents_tools_fit_this_api(
    api: TestClient,
    schema_url: URL,
    tool_name: str,
    example: Path,
    objects: int,
    named: str,
    named_after_title: str,
) -> None:
    """The agent's arguments, valid for the record's input_schema, are a spec that this API
    accepts once the MCP server has put them in the body."""
    run_seed(schema_url, DOCUMENTS_SQL)
    tool = ToolSpec.model_validate(entries(api, "tools")[tool_name]["published"])
    assert tool.method == "POST"

    # OpenAI's strict function calling: in every object every field is required (the optional
    # ones nullable) and no other field is allowed, and no string has a length limit.
    found = list(object_schemas(tool.input_schema))
    assert len(found) == objects
    for where, schema in found:
        assert schema["additionalProperties"] is False, where
        assert sorted(schema["required"]) == sorted(schema["properties"]), where  # jsonb reorders keys
    assert "maxLength" not in json.dumps(tool.input_schema)

    arguments = json.loads(example.read_text())
    validator_for(tool.input_schema)(tool.input_schema).validate(arguments)
    assert isinstance(tool.body, dict)
    response = api.request(tool.method, tool.path, json=render(tool.body, arguments))
    assert response.status_code == 201, response.text
    assert response.json()["ui"]["name"] == named  # file_name arrived, as fileName

    # The optional arguments null: left out of the body, and the file is named after its title.
    properties = tool.input_schema["properties"]
    assert isinstance(properties, dict)
    optional = [name for name, schema in properties.items() if isinstance(schema, dict) and "anyOf" in schema]
    arguments |= dict.fromkeys(optional)
    validator_for(tool.input_schema)(tool.input_schema).validate(arguments)
    response = api.request(tool.method, tool.path, json=render(tool.body, arguments))
    assert response.status_code == 201, response.text
    assert response.json()["ui"]["name"] == named_after_title
