"""The tool catalog against a real PostgreSQL (the `api` fixture, see conftest.py).

Most tests sign in as the fake user (X-Test-GPN picks the GPN; config.test.yaml has the admins).
GET /published checks real tokens, signed by a key made here (as in test_auth.py), because it
accepts app-only tokens; so do the tests that read the GPN from a real token.
"""

import json
import logging
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import URL, create_engine, text

from app.core.config import settings
from app.schemas import PublishedCatalog, ToolSpec

EXAMPLE = Path(__file__).parent / "data" / "catalog.example.json"
# A copy of the MCP server's own example (staat-assist-mcp-poc: tests/data/catalog.example.json).
MCP_EXAMPLE = Path(__file__).parent / "data" / "catalog.mcp.example.json"

ADMIN = {"X-Test-GPN": "12345678"}  # in catalog.admin_users of config.test.yaml

BACKEND = {
    "name": "orders",
    "base_url": "https://orders.example.com/api/",
    "scopes": ["api://orders/.default"],
}
TOOL = {
    "name": "get",
    "group": "orders",
    "description": "Get an order.",
    "input_schema": {"type": "object", "properties": {"order_id": {"type": "string"}}},
    "backend": "orders",
    "method": "GET",
    "path": "/orders/{order_id}",
}


def put(api: TestClient, kind: str, name: str, spec: dict[str, Any]):
    return api.put(f"/api/catalog/{kind}/{name}", json=spec, headers=ADMIN)


def save(api: TestClient, kind: str, name: str, spec: dict[str, Any]) -> dict:
    response = put(api, kind, name, spec)
    assert response.status_code == 200, response.text
    return response.json()


def publish(api: TestClient, kind: str, name: str):
    return api.post(f"/api/catalog/{kind}/{name}/publish", headers=ADMIN)


def published_ok(api: TestClient, kind: str, name: str) -> dict:
    response = publish(api, kind, name)
    assert response.status_code == 200, response.text
    return response.json()


def problems(response) -> set[tuple[str, str]]:
    """The (field, start of the message) pairs of a 422 from publish."""
    assert response.status_code == 422, response.text
    return {(p["field"], p["message"]) for p in response.json()["detail"]}


def fields(response) -> list[str]:
    """The fields with a problem, each once."""
    return sorted({field for field, _ in problems(response)})


def orders_backend_and_tool(api: TestClient) -> None:
    save(api, "backends", "orders", BACKEND)
    published_ok(api, "backends", "orders")
    save(api, "tools", "orders_get", TOOL)
    published_ok(api, "tools", "orders_get")


# ---- Drafts ----------------------------------------------------------------------------------


def test_create_read_replace_and_delete_drafts(api):
    created = save(api, "backends", "orders", BACKEND)
    assert created["state"] == "draft"
    assert created["published"] is None
    assert (created["updatedBy"], created["updatedByName"]) == ("anna", "Anna")
    assert set(created) == {
        "name",
        "draft",
        "published",
        "state",
        "updatedBy",
        "updatedByName",
        "updatedAt",
        "publishedBy",
        "publishedByName",
        "publishedAt",
    }
    # Stored with every default filled in, the trailing / gone.
    draft = created["draft"]
    assert draft["base_url"] == "https://orders.example.com/api"
    assert (draft["auth"], draft["timeout_seconds"], draft["enabled"]) == ("obo", 30.0, True)

    assert api.get("/api/catalog/backends/orders").json() == created
    replaced = save(api, "backends", "orders", BACKEND | {"timeout_seconds": 5})
    assert replaced["draft"]["timeout_seconds"] == 5
    assert replaced["updatedAt"] > created["updatedAt"]
    save(api, "backends", "billing", BACKEND | {"name": "billing"})
    assert [b["name"] for b in api.get("/api/catalog/backends").json()["items"]] == ["billing", "orders"]

    tool = save(api, "tools", "orders_get", TOOL)
    assert tool["draft"]["mode"] == "rest"
    assert [t["name"] for t in api.get("/api/catalog/tools").json()["items"]] == ["orders_get"]

    assert api.delete("/api/catalog/tools/orders_get", headers=ADMIN).status_code == 204
    assert api.get("/api/catalog/tools/orders_get").status_code == 404
    assert api.delete("/api/catalog/tools/orders_get", headers=ADMIN).status_code == 404
    assert api.delete("/api/catalog/backends/billing", headers=ADMIN).status_code == 204
    assert api.get("/api/catalog/backends/nothing").json() == {"detail": "Backend not found."}


def test_a_draft_may_be_unfinished_but_its_fields_must_be_valid(api):
    # A tool whose backend does not exist yet, with an sse block on a REST tool: saved anyway.
    save(api, "tools", "orders_get", TOOL | {"backend": "later", "sse": {}})

    mismatch = put(api, "tools", "orders_list", TOOL)
    assert problems(mismatch) == {("name", "The path names 'orders_list', the spec 'orders_get'.")}
    assert put(api, "backends", "Orders", BACKEND | {"name": "Orders"}).status_code == 422
    wrong = [
        BACKEND | {"base_url": "ftp://orders.example.com"},
        BACKEND | {"base_url": "/api"},
        BACKEND | {"auth": "basic"},
        BACKEND | {"api_key": "s3cret"},  # unknown field: only api_key_ref, the secret's name
        BACKEND | {"timeout_seconds": 0},
    ]
    for spec in wrong:
        assert put(api, "backends", "orders", spec).status_code == 422, spec
    wrong = [
        TOOL | {"description": " "},
        TOOL | {"input_schema": {"type": "array"}},
        TOOL | {"path": "orders/{order_id}"},
        TOOL | {"method": "HEAD"},
        TOOL | {"mode": "websocket"},
        TOOL | {"sse": {"decoder": "xml"}},
        TOOL | {"errors": [{"status": 42, "message": "x"}]},
        TOOL | {"errors": [{"status": 200, "message": "x"}]},  # 300 to 599
        TOOL | {"annotations": {"readonlyHint": True}},  # misspelt: only the MCP hints
        TOOL | {"annotations": {"read_only_hint": True}},  # the MCP name is readOnlyHint
        TOOL | {"annotations": {"readOnlyHint": "yes"}},  # a boolean
        TOOL | {"annotations": {"title": 3}},
        TOOL | {"path": "/orders/{order.id}"},  # placeholders are plain names
        TOOL | {"path": "/orders/{order_id"},
        TOOL | {"path": "/orders/{}"},
        TOOL | {"group": "orders_" + "x" * 60},  # the tool name would be over 64 characters
        {k: v for k, v in TOOL.items() if k != "description"},
    ]
    for spec in wrong:
        name = f"{spec['group']}_{spec['name']}"
        assert put(api, "tools", name, spec).status_code == 422, spec
    assert api.get("/api/catalog/tools/orders_get").json()["draft"]["backend"] == "later"


def test_text_that_postgresql_cannot_store_is_refused_not_a_500(api):
    # A NUL character, anywhere in a spec, also deep inside a template.
    wrong = {
        "description": TOOL | {"description": "Get an order.\u0000"},
        "body.note.0": TOOL | {"body": {"note": ["a\u0000b"]}},
    }
    for where, spec in wrong.items():
        response = put(api, "tools", "orders_get", spec)
        assert response.status_code == 422, where
        assert response.json()["detail"][0]["msg"].startswith(f"Value error, {where}: has a character"), where
    assert put(api, "backends", "orders", BACKEND | {"headers": {"X-Note": "a\u0000b"}}).status_code == 422


def test_free_text_in_a_tool_or_backend_is_limited(api):
    assert put(api, "tools", "orders_get", TOOL | {"description": "x" * 4001}).status_code == 422
    assert save(api, "tools", "orders_get", TOOL | {"description": "x" * 4000})["state"] == "draft"

    # One limit for everything else: the whole spec as JSON, wherever the text is.
    too_large = [
        TOOL | {"body": {"note": "x" * 50_000}},
        TOOL | {"errors": [{"status": 404, "message": "x" * 50_000}]},
        TOOL | {"input_schema": {"type": "object", "properties": {"a": {"description": "x" * 50_000}}}},
    ]
    for spec in too_large:
        response = put(api, "tools", "orders_get", spec)
        assert response.status_code == 422
        assert "the tool is too large" in response.json()["detail"][0]["msg"]
    response = put(api, "backends", "orders", BACKEND | {"headers": {"X-Note": "x" * 50_000}})
    assert "the backend is too large" in response.json()["detail"][0]["msg"]
    assert save(api, "tools", "orders_get", TOOL | {"body": {"note": "x" * 40_000}})["state"] == "draft"


def test_a_refused_body_is_not_sent_back(api):
    """A 422 says what is wrong and where; it does not echo megabytes of input."""
    response = put(api, "tools", "orders_get", TOOL | {"method": "HEAD", "body": {"note": "x" * 60_000}})
    assert response.status_code == 422
    assert len(response.content) < 1000
    for error in response.json()["detail"]:
        assert set(error) == {"type", "loc", "msg"}
    assert ["body", "method"] in [error["loc"] for error in response.json()["detail"]]


def test_annotations_are_the_mcp_hints_and_unset_ones_are_left_out(api):
    hints = {
        "title": "Get an order",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    }
    assert save(api, "tools", "orders_get", TOOL | {"annotations": hints})["draft"]["annotations"] == hints
    assert save(api, "tools", "orders_get", TOOL | {"annotations": {"readOnlyHint": True}})["draft"][
        "annotations"
    ] == {"readOnlyHint": True}
    assert save(api, "tools", "orders_get", TOOL)["draft"]["annotations"] == {}


def test_not_for_is_trimmed_limited_and_left_out_when_empty(api, sign):
    not_for = "Listing orders: ask the assistant instead.\nCancelling an order."
    assert (
        save(api, "tools", "orders_get", TOOL | {"not_for": f"  {not_for}\n"})["draft"]["not_for"] == not_for
    )
    assert put(api, "tools", "orders_get", TOOL | {"not_for": "x" * 1001}).status_code == 422
    assert save(api, "tools", "orders_get", TOOL | {"not_for": "x" * 1000})["state"] == "draft"
    # Empty is left out, so an MCP server that does not know the field still loads the tool.
    assert "not_for" not in save(api, "tools", "orders_get", TOOL | {"not_for": " \n "})["draft"]
    assert "not_for" not in save(api, "tools", "orders_get", TOOL)["draft"]

    orders_backend_and_tool(api)
    feed = api.get("/api/catalog/published", headers=bearer(sign())).json()
    assert "not_for" not in feed["tools"][0]
    save(api, "tools", "orders_get", TOOL | {"not_for": not_for})
    published_ok(api, "tools", "orders_get")
    feed = api.get("/api/catalog/published", headers=bearer(sign())).json()
    assert feed["tools"][0]["not_for"] == not_for


# ---- Publish ---------------------------------------------------------------------------------


def test_publish_a_backend_and_a_tool(api):
    save(api, "backends", "orders", BACKEND)
    backend = published_ok(api, "backends", "orders")
    assert backend["state"] == "published"
    assert backend["published"] == backend["draft"]
    assert (backend["publishedBy"], backend["publishedByName"]) == ("anna", "Anna")
    assert backend["publishedAt"] is not None

    save(api, "tools", "orders_get", TOOL)
    assert published_ok(api, "tools", "orders_get")["state"] == "published"

    # A changed draft does not change what is published until it is published again.
    response = api.put(
        "/api/catalog/tools/orders_get",
        json=TOOL | {"description": "Get one order."},
        headers=ADMIN | {"X-Test-User": "ben"},
    )
    changed = response.json()
    assert changed["state"] == "changed"
    assert (changed["updatedByName"], changed["publishedByName"]) == ("Ben", "Anna")
    assert changed["published"]["description"] == "Get an order."
    assert published_ok(api, "tools", "orders_get")["published"]["description"] == "Get one order."
    assert publish(api, "tools", "orders_nothing").status_code == 404


def test_publish_reports_every_problem_at_once(api):
    save(api, "backends", "orders", BACKEND | {"base_url": "https://evil.example.net", "scopes": []})
    assert problems(publish(api, "backends", "orders")) == {
        ("base_url", "The host evil.example.net is not in catalog.allowed_hosts."),
        ("scopes", "auth obo needs at least one scope."),
    }
    save(api, "backends", "keyed", BACKEND | {"name": "keyed", "auth": "api_key"})
    assert fields(publish(api, "backends", "keyed")) == ["api_key_ref"]

    broken = TOOL | {
        "backend": "missing",
        "input_schema": {"type": "object", "properties": {"order_id": {"type": "text"}}},
        "path": "/orders/{order_id}/lines/{line}",
        "query": {"q": "${args.query}", "id": "${args.order_id}"},
        "body": [{"customer": {"id": "${args.customer.id}", "note": "${args.} and ${user.id}"}}],
        "headers": {"X-Tenant": "tenant-${args.tenant}"},
        "select": "items[",
        "sse": {"decoder": "text"},
    }
    save(api, "tools", "orders_get", broken)
    response = publish(api, "tools", "orders_get")
    assert fields(response) == [
        "backend",
        "body",
        "headers",
        "input_schema",
        "path",
        "query",
        "select",
        "sse",
    ]
    found = problems(response)
    assert ("backend", "The backend missing does not exist.") in found
    assert ("path", "{line} is not a property of input_schema.") in found
    assert ("query", "${args.query}: not a property of input_schema.") in found
    plain = "only ${args.<name>} is allowed, with a plain argument name."
    assert {("body", f"${{args.customer.id}}: {plain}"), ("body", f"${{args.}}: {plain}")} <= found
    assert ("body", f"${{user.id}}: {plain}") in found
    assert ("sse", "Only allowed with mode sse.") in found
    assert api.get("/api/catalog/tools/orders_get").json()["state"] == "draft"


def test_publish_refuses_a_description_longer_than_the_model_accepts(api):
    """OpenAI and Azure OpenAI refuse a tool description over 1,024 characters. What counts is
    the text the agent gets: the description plus the "Not for" section and its heading."""
    save(api, "backends", "orders", BACKEND)
    published_ok(api, "backends", "orders")

    save(api, "tools", "orders_get", TOOL | {"description": "x" * 1025})  # a draft may be longer
    assert problems(publish(api, "tools", "orders_get")) == {
        (
            "description",
            "The description is 1,025 characters; the agents' model accepts at most 1,024 for a tool. "
            "Shorten it.",
        )
    }
    # 1,000 + a blank line + "Do not use this tool for:" + a line break + 10 = 1,038.
    save(api, "tools", "orders_get", TOOL | {"description": "x" * 1000, "not_for": "y" * 10})
    message = (
        'The description with its "Not for" section is 1,038 characters; the agents\' model accepts at most '
        "1,024 for a tool. Shorten it."
    )
    assert problems(publish(api, "tools", "orders_get")) == {("not_for", message)}

    save(api, "tools", "orders_get", TOOL | {"description": "x" * 986, "not_for": "y" * 10})  # 1,024
    published_ok(api, "tools", "orders_get")
    save(api, "tools", "orders_get", TOOL | {"description": "x" * 1024})
    published_ok(api, "tools", "orders_get")


def test_the_description_the_agent_reads_is_joined_as_the_mcp_server_does():
    # The same strings as in the MCP server's test (tests/test_catalog_specs.py there).
    assert ToolSpec.model_validate(TOOL).agent_description == "Get an order."
    assert ToolSpec.model_validate(TOOL | {"not_for": " \n "}).agent_description == "Get an order."
    spec = ToolSpec.model_validate(
        TOOL | {"not_for": "  Listing orders: use orders_list instead.\nCancelling.\n"}
    )
    assert spec.agent_description == (
        "Get an order.\n\nDo not use this tool for:\nListing orders: use orders_list instead.\nCancelling."
    )


def test_error_messages_are_templates_too(api):
    save(api, "backends", "orders", BACKEND)
    published_ok(api, "backends", "orders")
    errors = [
        {"status": 404, "message": "There is no order ${args.order_id}."},
        {"status": 400, "message": "Bad ${args.order}"},
        {"status": 409, "message": "Unclosed ${args.order_id"},
    ]
    save(api, "tools", "orders_get", TOOL | {"errors": errors})
    assert problems(publish(api, "tools", "orders_get")) == {
        ("errors.1.message", "${args.order}: not a property of input_schema."),
        ("errors.2.message", "${args.order_id: only ${args.<name>} is allowed, with a plain argument name."),
    }


def test_without_allowed_hosts_any_host_may_be_published(api, monkeypatch):
    save(api, "backends", "orders", BACKEND | {"base_url": "https://anywhere.example.net"})
    assert fields(publish(api, "backends", "orders")) == ["base_url"]  # config.test.yaml restricts
    monkeypatch.setattr(settings.catalog, "allowed_hosts", [])  # the default in config.yaml
    assert published_ok(api, "backends", "orders")["published"]["base_url"] == "https://anywhere.example.net"


def test_a_tool_cannot_be_published_before_its_backend(api):
    save(api, "backends", "orders", BACKEND)
    save(api, "tools", "orders_get", TOOL)
    assert problems(publish(api, "tools", "orders_get")) == {
        ("backend", "The backend orders is not published.")
    }
    published_ok(api, "backends", "orders")
    published_ok(api, "tools", "orders_get")


def test_a_backend_in_use_cannot_be_deleted_or_unpublished(api):
    orders_backend_and_tool(api)
    unpublish = api.post("/api/catalog/backends/orders/unpublish", headers=ADMIN)
    assert unpublish.status_code == 409
    assert unpublish.json() == {"detail": "The published tool orders_get uses this backend."}
    delete = api.delete("/api/catalog/backends/orders", headers=ADMIN)
    assert delete.status_code == 409
    assert delete.json() == {"detail": "The tool orders_get uses this backend."}
    assert api.get("/api/catalog/backends/orders").json()["state"] == "published"  # rolled back

    tool = api.post("/api/catalog/tools/orders_get/unpublish", headers=ADMIN)
    assert tool.status_code == 200
    unpublished = tool.json()
    assert (unpublished["state"], unpublished["published"], unpublished["publishedAt"]) == (
        "draft",
        None,
        None,
    )
    assert (unpublished["publishedBy"], unpublished["publishedByName"]) == (None, None)
    # Its draft still uses the backend: it may be unpublished, not deleted.
    assert api.post("/api/catalog/backends/orders/unpublish", headers=ADMIN).status_code == 200
    assert api.delete("/api/catalog/backends/orders", headers=ADMIN).status_code == 409
    api.delete("/api/catalog/tools/orders_get", headers=ADMIN)
    assert api.delete("/api/catalog/backends/orders", headers=ADMIN).status_code == 204


def test_revisions_and_restore(api):
    save(api, "backends", "orders", BACKEND)
    published_ok(api, "backends", "orders")
    save(api, "backends", "orders", BACKEND | {"timeout_seconds": 5})
    published_ok(api, "backends", "orders")
    revisions = api.get("/api/catalog/backends/orders/revisions").json()["items"]
    assert [(r["version"], r["spec"]["timeout_seconds"]) for r in revisions] == [(2, 5), (1, 30)]
    assert (revisions[0]["publishedBy"], revisions[0]["publishedByName"]) == ("anna", "Anna")
    assert set(revisions[0]) == {"version", "spec", "publishedBy", "publishedByName", "publishedAt"}

    restored = api.post("/api/catalog/backends/orders/revisions/1/restore", headers=ADMIN)
    assert restored.status_code == 200
    assert restored.json()["draft"]["timeout_seconds"] == 30
    assert restored.json()["published"]["timeout_seconds"] == 5  # publishing is a separate step
    assert restored.json()["state"] == "changed"
    published_ok(api, "backends", "orders")
    assert [r["version"] for r in api.get("/api/catalog/backends/orders/revisions").json()["items"]] == [
        3,
        2,
        1,
    ]
    assert api.post("/api/catalog/backends/orders/revisions/9/restore", headers=ADMIN).status_code == 404

    # The history outlives a delete, and a restore brings the backend back.
    api.delete("/api/catalog/backends/orders", headers=ADMIN)
    assert len(api.get("/api/catalog/backends/orders/revisions").json()["items"]) == 3
    back = api.post("/api/catalog/backends/orders/revisions/2/restore", headers=ADMIN).json()
    assert (back["state"], back["draft"]["timeout_seconds"]) == ("draft", 5)
    assert api.get("/api/catalog/tools/orders_get/revisions").json() == {"items": []}


def test_changes_need_a_gpn_in_admin_users(api):
    save(api, "backends", "orders", BACKEND)
    published_ok(api, "backends", "orders")
    changes = [
        ("PUT", "/api/catalog/backends/orders", BACKEND),
        ("PUT", "/api/catalog/tools/orders_get", TOOL),
        ("DELETE", "/api/catalog/backends/orders", None),
        ("POST", "/api/catalog/backends/orders/publish", None),
        ("POST", "/api/catalog/backends/orders/unpublish", None),
        ("POST", "/api/catalog/backends/orders/revisions/1/restore", None),
    ]
    refused = {
        "": "Your token has no user_gpn claim.",
        "99999999": "You are not in catalog.admin_users.",
        "12323": "You are not in catalog.admin_users.",  # the admin is 012323: exact strings
        "12345678 ": "You are not in catalog.admin_users.",
    }
    for gpn, detail in refused.items():
        for method, url, body in changes:
            response = api.request(method, url, json=body, headers={"X-Test-GPN": gpn})
            assert response.status_code == 403, (gpn, method, url)
            assert response.json() == {"detail": detail}
    # A GPN with a leading zero is an admin as written in config.test.yaml.
    assert put(api, "backends", "orders", BACKEND).status_code == 200
    assert (
        api.put("/api/catalog/backends/orders", json=BACKEND, headers={"X-Test-GPN": "012323"}).status_code
        == 200
    )
    # Reading needs only a sign-in.
    assert api.get("/api/catalog/backends").status_code == 200
    assert api.get("/api/catalog/backends/orders").json()["state"] == "published"
    assert api.get("/api/catalog/backends/orders/revisions").status_code == 200


def test_access_says_whether_the_user_may_edit(api):
    assert api.get("/api/catalog/access", headers=ADMIN).json() == {"canEdit": True, "reason": None}
    assert api.get("/api/catalog/access", headers={"X-Test-GPN": "012323"}).json()["canEdit"] is True
    assert api.get("/api/catalog/access", headers={"X-Test-GPN": "777"}).json() == {
        "canEdit": False,
        "reason": "You are not in catalog.admin_users.",
    }
    assert api.get("/api/catalog/access").json() == {
        "canEdit": False,
        "reason": "Your token has no user_gpn claim.",
    }


# ---- Real tokens: GET /published, and the GPN claim ------------------------------------------
# `sign` (conftest.py) makes the tokens.


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_published_accepts_any_valid_token_for_this_api(api, sign):
    url = "/api/catalog/published"
    assert api.get(url, headers=bearer(sign())).status_code == 200  # the MCP server, app-only
    assert api.get(url, headers=bearer(sign(roles=["Anything"]))).status_code == 200  # roles are ignored
    assert api.get(url, headers=bearer(sign(scp="access_as_user"))).status_code == 200  # a user, no GPN

    # A user's token must carry this API's scope, as everywhere.
    other_scope = api.get(url, headers=bearer(sign(scp="other_scope")))
    assert other_scope.status_code == 403
    assert other_scope.json() == {"detail": "Missing required scope"}
    assert api.get(url).status_code == 401
    assert api.get(url, headers=bearer(sign(aud="api://another-api"))).status_code == 401


def test_the_gpn_comes_from_the_claim_named_in_user_claims(anonymous, sign):
    """The real token check (no database needed for /access)."""

    def access(**claims: Any) -> dict:
        response = anonymous.get("/api/catalog/access", headers=bearer(sign(scp="access_as_user", **claims)))
        assert response.status_code == 200, response.text
        return response.json()

    assert access(user_gpn="012323") == {"canEdit": True, "reason": None}
    assert access(user_gpn="12323")["reason"] == "You are not in catalog.admin_users."
    for missing in ({}, {"user_gpn": ""}, {"user_gpn": 12345678}, {"gpn": "12345678"}):
        assert access(**missing)["reason"] == "Your token has no user_gpn claim.", missing
    # The MCP server's app-only token is not a user: no /access for it.
    assert anonymous.get("/api/catalog/access", headers=bearer(sign(user_gpn="012323"))).status_code == 403


def test_published_has_only_published_and_enabled_records(api, sign):
    orders_backend_and_tool(api)
    save(api, "backends", "billing", BACKEND | {"name": "billing", "enabled": False})
    published_ok(api, "backends", "billing")
    save(api, "backends", "drafted", BACKEND | {"name": "drafted"})
    save(api, "tools", "orders_list", TOOL | {"name": "list", "enabled": False})
    published_ok(api, "tools", "orders_list")
    save(api, "tools", "orders_find", TOOL | {"name": "find"})
    # A newer draft is not served before it is published.
    save(api, "tools", "orders_get", TOOL | {"description": "Not yet."})

    catalog = api.get("/api/catalog/published", headers=bearer(sign())).json()
    assert set(catalog) == {"version", "backends", "tools"}
    assert [b["name"] for b in catalog["backends"]] == ["orders"]
    assert [(t["group"], t["name"], t["description"]) for t in catalog["tools"]] == [
        ("orders", "get", "Get an order.")
    ]
    assert catalog["backends"][0] == api.get("/api/catalog/backends/orders").json()["published"]


def test_published_leaves_out_a_tool_whose_backend_is_not_served(api, sign):
    orders_backend_and_tool(api)
    save(api, "backends", "billing", BACKEND | {"name": "billing"})
    published_ok(api, "backends", "billing")
    save(api, "tools", "billing_list", TOOL | {"group": "billing", "name": "list", "backend": "billing"})
    published_ok(api, "tools", "billing_list")
    # Disabling the backend (publishing it with enabled: false) takes its tools out as well.
    save(api, "backends", "billing", BACKEND | {"name": "billing", "enabled": False})
    published_ok(api, "backends", "billing")

    catalog = api.get("/api/catalog/published", headers=bearer(sign())).json()
    assert [b["name"] for b in catalog["backends"]] == ["orders"]
    assert [f"{t['group']}_{t['name']}" for t in catalog["tools"]] == ["orders_get"]


def write_published_row(schema_url: URL, table: str, name: str, published: dict) -> None:
    """A published row written straight into the table, as an old version of the API (or a
    hand-made fix in the database) could have left it."""
    engine = create_engine(schema_url)
    with engine.begin() as connection:
        connection.execute(
            text(
                f"INSERT INTO {table} (name, draft, published, updated_by, updated_by_name, published_at)"  # noqa: S608 - table is ours
                " VALUES (:name, CAST(:spec AS jsonb), CAST(:spec AS jsonb), 'dba', 'DBA', now())"
            ),
            {"name": name, "spec": json.dumps(published)},
        )
    engine.dispose()


def test_published_skips_and_logs_a_row_that_does_not_fit_the_spec_models(api, sign, schema_url, caplog):
    orders_backend_and_tool(api)
    write_published_row(schema_url, "catalog_backends", "legacy", BACKEND | {"name": "legacy", "retries": 3})
    write_published_row(schema_url, "catalog_tools", "orders_old", TOOL | {"name": "old", "description": ""})
    # A valid tool on the invalid backend: left out with its backend.
    write_published_row(
        schema_url, "catalog_tools", "legacy_get", TOOL | {"group": "legacy", "backend": "legacy"}
    )

    with caplog.at_level(logging.ERROR, logger="app.api.routes.catalog"):
        response = api.get("/api/catalog/published", headers=bearer(sign()))
    assert response.status_code == 200
    assert [b["name"] for b in response.json()["backends"]] == ["orders"]
    assert [f"{t['group']}_{t['name']}" for t in response.json()["tools"]] == ["orders_get"]
    logged = [record.getMessage() for record in caplog.records]
    assert len(logged) == 2
    assert logged[0].startswith(
        "Catalog backend legacy is not served, its published spec is invalid: retries:"
    )
    assert logged[1].startswith(
        "Catalog tool orders_old is not served, its published spec is invalid: description:"
    )


def test_published_has_an_etag_and_a_version_that_follows_publish_and_unpublish(api, sign):
    url = "/api/catalog/published"
    headers = bearer(sign())
    empty = api.get(url, headers=headers)
    assert empty.json()["backends"] == empty.json()["tools"] == []
    assert empty.headers["ETag"] == f'"{empty.json()["version"]}"'

    orders_backend_and_tool(api)
    first = api.get(url, headers=headers)
    assert first.json()["version"] != empty.json()["version"]
    unchanged = api.get(url, headers=headers | {"If-None-Match": first.headers["ETag"]})
    assert unchanged.status_code == 304
    assert unchanged.content == b""
    assert unchanged.headers["ETag"] == first.headers["ETag"]
    for if_none_match in (f'"x", W/{first.headers["ETag"]}', "*"):
        assert api.get(url, headers=headers | {"If-None-Match": if_none_match}).status_code == 304
    assert api.get(url, headers=headers | {"If-None-Match": '"x"'}).status_code == 200

    # Editing a draft changes nothing; publishing it does; unpublishing does too.
    save(api, "tools", "orders_get", TOOL | {"description": "Get one order."})
    assert api.get(url, headers=headers).json()["version"] == first.json()["version"]
    published_ok(api, "tools", "orders_get")
    second = api.get(url, headers=headers | {"If-None-Match": first.headers["ETag"]})
    assert second.status_code == 200
    assert second.json()["version"] not in {first.json()["version"], empty.json()["version"]}
    api.post("/api/catalog/tools/orders_get/unpublish", headers=ADMIN)
    third = api.get(url, headers=headers).json()
    assert third["tools"] == []
    assert third["version"] not in {first.json()["version"], second.json()["version"]}


# ---- The contract with the MCP server --------------------------------------------------------


def test_the_example_catalog_fits_the_spec_models_completely():
    """tests/data/catalog.example.json is also read by the MCP server's tests. It lists every
    field, defaults included, as GET /published sends it."""
    example = json.loads(EXAMPLE.read_text())
    assert PublishedCatalog.model_validate(example).model_dump(mode="json") == example


def test_the_mcp_servers_example_catalog_fits_the_spec_models():
    """The MCP server's example leaves defaults out; it must still be a valid catalog here."""
    example = json.loads(MCP_EXAMPLE.read_text())
    catalog = PublishedCatalog.model_validate(example)
    assert [b.name for b in catalog.backends] == [b["name"] for b in example["backends"]]
    assert [t.tool_name for t in catalog.tools] == [f"{t['group']}_{t['name']}" for t in example["tools"]]


def test_publishing_the_example_records_serves_the_same_documents(api, sign):
    example = json.loads(EXAMPLE.read_text())
    for backend in example["backends"]:
        save(api, "backends", backend["name"], backend)
        published_ok(api, "backends", backend["name"])
    for tool in example["tools"]:
        name = f"{tool['group']}_{tool['name']}"
        save(api, "tools", name, tool)
        published_ok(api, "tools", name)
    catalog = api.get("/api/catalog/published", headers=bearer(sign())).json()
    assert catalog | {"version": "example"} == example
