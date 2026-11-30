"""Import from OpenAPI (app/catalog_openapi.py and POST /api/catalog/openapi/...).

The conversion is tested on small specs written here; the routes with the fake sign-in (see
conftest.py), and once against the real database: an imported tool saves as a draft and
publishes once its backend does.
"""

import json
import re

import pytest

from app.catalog_openapi import MAX_SPEC_BYTES, OpenApiError, list_operations, to_tool

ADMIN = {"X-Test-GPN": "12345678"}  # in catalog.admin_users of config.test.yaml
OK = {"200": {"description": "OK."}}

SPEC = {
    "openapi": "3.0.3",
    "info": {"title": "Orders API", "version": "1.2.0"},
    "servers": [{"url": "https://{host}.example.com/api/v1", "variables": {"host": {"default": "orders"}}}],
    "components": {
        "securitySchemes": {
            "entra": {
                "type": "oauth2",
                "flows": {
                    "authorizationCode": {
                        "authorizationUrl": "https://login.example.com/authorize",
                        "tokenUrl": "https://login.example.com/token",
                        "scopes": {"api://orders/access_as_user": "Use the orders API"},
                    }
                },
            },
            "key": {"type": "apiKey", "in": "header", "name": "X-Orders-Key"},
        },
        "schemas": {
            "Order": {
                "type": "object",
                "required": ["title"],
                "properties": {
                    "id": {"type": "string", "readOnly": True},
                    "title": {"type": "string"},
                    "note": {"type": "string", "nullable": True},
                    "lines": {"type": "array", "items": {"$ref": "#/components/schemas/Line"}},
                },
            },
            "Line": {
                "type": "object",
                "properties": {
                    "sku": {"type": "string"},
                    "parts": {"type": "array", "items": {"$ref": "#/components/schemas/Line"}},
                },
            },
        },
    },
    "paths": {
        "/orders/{order-id}": {
            "parameters": [
                {"name": "order-id", "in": "path", "required": True, "schema": {"type": "string"}}
            ],
            "get": {
                "operationId": "getOrderById",
                "tags": ["Orders"],
                "summary": "Get an order",
                "description": "With its lines.",
                "parameters": [
                    {"name": "include_lines", "in": "query", "schema": {"type": "boolean"}},
                    {"name": "X-Trace-Id", "in": "header", "schema": {"type": "string"}},
                    {"name": "Authorization", "in": "header", "schema": {"type": "string"}},
                    {"name": "session", "in": "cookie", "schema": {"type": "string"}},
                ],
                "responses": {
                    "200": {"description": "The order."},
                    "404": {"description": "There is no such order.\nCheck the id."},
                },
            },
            "put": {
                "operationId": "replaceOrder",
                "tags": ["Orders"],
                "parameters": [{"name": "title", "in": "query", "schema": {"type": "string"}}],
                "requestBody": {
                    "required": True,
                    "content": {"application/json": {"schema": {"$ref": "#/components/schemas/Order"}}},
                },
                "responses": OK,
            },
        },
        "/orders": {
            "get": {
                "operationId": "watchOrders",
                "tags": ["Orders"],
                "deprecated": True,
                "parameters": [
                    {"name": "filter", "in": "query", "style": "deepObject", "schema": {"type": "object"}}
                ],
                "responses": {
                    "200": {
                        "description": "Events.",
                        "content": {"text/event-stream": {"schema": {"type": "string"}}},
                    }
                },
            },
            "post": {
                "tags": ["Orders"],
                "requestBody": {
                    "content": {
                        "application/json": {
                            "schema": {"type": "array", "items": {"$ref": "#/components/schemas/Order"}}
                        }
                    }
                },
                "responses": OK,
            },
        },
        "/files": {
            "post": {
                "operationId": "upload",
                "requestBody": {
                    "content": {
                        "multipart/form-data": {
                            "schema": {
                                "type": "object",
                                "properties": {"file": {"type": "string", "format": "binary"}},
                            }
                        }
                    }
                },
                "responses": OK,
            },
            "head": {"operationId": "checkFiles", "responses": OK},
        },
    },
}
TEXT = json.dumps(SPEC)


def spec_with(paths: dict) -> str:
    return json.dumps({"openapi": "3.1.0", "info": {"title": "Things", "version": "1"}, "paths": paths})


# ---- The conversion ----------------------------------------------------------------------------


def test_lists_every_endpoint_with_the_hints_for_its_backend():
    listed = list_operations(TEXT)

    assert (listed.title, listed.version, listed.suggested_backend) == ("Orders API", "1.2.0", "orders_api")
    assert listed.server == "https://orders.example.com/api/v1"
    assert listed.security == [
        "entra (oauth2): use obo, with api://orders/access_as_user",
        "key (API key in the X-Orders-Key header): use api_key, with api_key_header X-Orders-Key",
    ]
    endpoints = {operation.id: operation for operation in listed.operations}
    assert set(endpoints) == {
        "GET /orders/{order-id}",
        "PUT /orders/{order-id}",
        "GET /orders",
        "POST /orders",
        "POST /files",
        "HEAD /files",
    }
    assert endpoints["GET /orders/{order-id}"].tool_name == "orders_get_order_by_id"
    assert endpoints["POST /orders"].tool_name == "orders_post_orders"  # no operationId: method and path
    assert endpoints["GET /orders"].deprecated
    assert endpoints["GET /orders/{order-id}"].unsupported is None
    assert (
        endpoints["POST /files"].unsupported
        == "its body is multipart/form-data, and the MCP server sends JSON only"
    )
    assert endpoints["HEAD /files"].unsupported == "the catalog has no HEAD tools"


def test_parameters_become_arguments_and_the_request_keeps_their_names():
    result = to_tool(TEXT, "GET /orders/{order-id}", "orders")
    tool = result.tool.model_dump(mode="json")

    assert (tool["group"], tool["name"], tool["backend"]) == ("orders", "get_order_by_id", "orders")
    assert tool["description"] == "Get an order\n\nWith its lines."
    assert tool["annotations"] == {"readOnlyHint": True, "openWorldHint": False}
    assert tool["path"] == "/orders/{order_id}"
    assert tool["query"] == {"include_lines": "${args.include_lines}"}
    assert tool["headers"] == {"X-Trace-Id": "${args.x_trace_id}"}
    assert tool["body"] is None
    assert set(tool["input_schema"]["properties"]) == {"order_id", "include_lines", "x_trace_id"}
    assert tool["input_schema"]["required"] == ["order_id"]
    assert tool["errors"] == [{"status": 404, "contains": None, "message": "There is no such order."}]
    assert set(result.warnings) == {
        "The cookie session is left out: the MCP server sends no cookies.",
        "The header Authorization is left out: the backend's settings send it.",
        "The spec's server URL ends in /api/v1: the backend's base_url must too.",
    }


def test_a_json_body_is_flattened_and_a_clash_renames_the_parameter():
    tool = to_tool(TEXT, "PUT /orders/{order-id}", "orders").tool.model_dump(mode="json")

    assert tool["annotations"] == {"idempotentHint": True, "openWorldHint": False}
    assert tool["query"] == {"title": "${args.title_query}"}
    assert tool["body"] == {"title": "${args.title}", "note": "${args.note}", "lines": "${args.lines}"}
    schema = tool["input_schema"]
    assert "id" not in schema["properties"]  # readOnly: the backend sets it
    assert schema["properties"]["note"]["type"] == ["string", "null"]  # OpenAPI 3.0's nullable
    assert set(schema["required"]) == {"order_id", "title"}
    # A recursive schema stays a $ref into $defs.
    assert schema["$defs"]["Line"]["properties"]["parts"]["items"] == {"$ref": "#/$defs/Line"}


def test_a_body_that_is_not_an_object_is_one_argument():
    tool = to_tool(TEXT, "POST /orders", "orders").tool.model_dump(mode="json")

    assert tool["body"] == "${args.body}"
    assert tool["input_schema"]["properties"]["body"]["type"] == "array"


def test_an_event_stream_answer_becomes_an_sse_tool():
    result = to_tool(TEXT, "GET /orders", "orders")

    assert result.tool.mode == "sse"
    assert result.tool.sse is not None
    assert result.tool.sse.decoder == "text"
    assert any("filter has style deepObject" in warning for warning in result.warnings)
    assert any("event stream" in warning for warning in result.warnings)
    assert "The spec marks this endpoint as deprecated." in result.warnings


def test_yaml_as_people_write_it():
    text = """
openapi: 3.0.3
info: {title: Tickets, version: 1.0}
paths:
  /tickets/{id}:
    get:
      operationId: getTicket
      parameters:
        - {name: id, in: path, required: true, schema: {type: string, example: 2024-01-31}}
      responses:
        200: {description: The ticket.}
        404: {description: No such ticket.}
"""
    # The numbers (version 1.0, the status codes) and the date are text, as in JSON.
    assert list_operations(text).version == "1.0"
    tool = to_tool(text, "GET /tickets/{id}", "tickets").tool
    assert tool.tool_name == "api_get_ticket"
    assert [rule.message for rule in tool.errors] == ["No such ticket."]


def test_names_are_catalog_names_of_at_most_64_characters():
    long_id = "A" * 30 + "VeryLongOperationName" * 4
    text = spec_with(
        {
            "/items/{item_id}": {
                "get": {"operationId": "read_item_items__item_id__get", "tags": ["Items"], "responses": OK}
            },
            "/long": {
                "get": {"operationId": long_id, "tags": ["A Long Tag Name, With Words"], "responses": OK}
            },
            "/codes": {"get": {"operationId": "items_2fa", "tags": ["Items"], "responses": OK}},
        }
    )
    names = {operation.id: operation.tool_name for operation in list_operations(text).operations}

    assert names["GET /items/{item_id}"] == "items_read_item_items"  # cut at "__", as FastMCP does
    # Without the group, "2fa" would not start with a letter, so the name keeps it.
    assert names["GET /codes"] == "items_items_2fa"
    assert to_tool(text, "GET /codes", "things").tool.tool_name == "items_items_2fa"
    assert len(names["GET /long"]) <= 64
    assert re.fullmatch(r"[a-z][a-z0-9_]*", names["GET /long"])
    assert to_tool(text, "GET /long", "things").tool.tool_name == names["GET /long"]


def test_a_reference_that_points_nowhere_is_a_warning():
    text = json.dumps(
        {
            "openapi": "3.0.3",
            "info": {"title": "Things", "version": "1"},
            "components": {
                "schemas": {"Thing": {"type": "object", "properties": {"kind": {"$ref": "#/nowhere"}}}},
            },
            "paths": {
                "/things": {
                    "post": {
                        "parameters": [{"$ref": "#/components/parameters/Missing"}],
                        "requestBody": {
                            "content": {
                                "application/json": {"schema": {"$ref": "#/components/schemas/Thing"}}
                            }
                        },
                        "responses": OK,
                    }
                }
            },
        }
    )
    warnings = to_tool(text, "POST /things", "things").warnings

    # FastMCP leaves out the parameter without a word; the warning says why it is missing.
    assert (
        "The spec has no #/components/parameters/Missing: what uses it may be missing from the tool."
        in warnings
    )
    assert "The spec has no #/nowhere: what uses it may be missing from the tool." in warnings


def test_a_security_scheme_given_as_a_reference_is_read_where_it_points():
    schemes = {
        "shared": {"$ref": "#/components/securitySchemes/key"},
        "key": {"type": "apiKey", "in": "header", "name": "X-Key"},
    }
    text = json.dumps({**json.loads(spec_with({})), "components": {"securitySchemes": schemes}})

    assert list_operations(text).security == [
        "shared (API key in the X-Key header): use api_key, with api_key_header X-Key",
        "key (API key in the X-Key header): use api_key, with api_key_header X-Key",
    ]


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("openapi: [", "Not valid YAML"),
        ('{"openapi": ', "Not valid JSON"),
        ("- a list", "Not an OpenAPI document"),
        ('{"swagger": "2.0", "info": {}, "paths": {}}', "This is Swagger 2.0"),
        ('{"info": {}, "paths": {}}', "Not an OpenAPI 3 document"),
        ('{"openapi": "3.1.0", "paths": {}}', "Not a valid OpenAPI document"),
        ("a: &x [1]\nb: *x\n", "aliases"),
        ("#" * (MAX_SPEC_BYTES + 1), "larger than 5 MB"),
    ],
)
def test_a_spec_that_cannot_be_read_says_why(text, message):
    with pytest.raises(OpenApiError, match=message):
        list_operations(text)


def test_an_unknown_or_unsupported_endpoint_says_why():
    with pytest.raises(OpenApiError, match="The spec has no endpoint GET /nothing"):
        to_tool(TEXT, "GET /nothing", "orders")
    with pytest.raises(OpenApiError, match="multipart/form-data"):
        to_tool(TEXT, "POST /files", "orders")


# ---- The routes --------------------------------------------------------------------------------


def test_the_import_routes_are_for_catalog_admins(no_database):
    assert no_database.post("/api/catalog/openapi/operations", json={"spec": TEXT}).status_code == 403

    listed = no_database.post("/api/catalog/openapi/operations", json={"spec": TEXT}, headers=ADMIN)
    assert listed.status_code == 200, listed.text
    assert listed.json()["suggestedBackend"] == "orders_api"  # camelCase, as the rest of this API
    assert {"id", "operationId", "toolName", "unsupported"} <= listed.json()["operations"][0].keys()


def test_a_refused_spec_or_endpoint_is_a_422_with_the_reason(no_database):
    swagger = no_database.post(
        "/api/catalog/openapi/operations", json={"spec": '{"swagger": "2.0"}'}, headers=ADMIN
    )
    assert swagger.status_code == 422
    assert swagger.json()["detail"].startswith("This is Swagger 2.0")

    body = {"spec": TEXT, "operation": "GET /nothing", "backend": "orders"}
    unknown = no_database.post("/api/catalog/openapi/tool", json=body, headers=ADMIN)
    assert unknown.status_code == 422
    assert unknown.json()["detail"] == "The spec has no endpoint GET /nothing."


def test_what_publishing_would_refuse_comes_back_as_warnings(no_database):
    # The path names {id}, but the spec declares no such parameter.
    text = spec_with({"/things/{id}": {"get": {"operationId": "getThing", "responses": OK}}})
    body = {"spec": text, "operation": "GET /things/{id}", "backend": "things"}

    converted = no_database.post("/api/catalog/openapi/tool", json=body, headers=ADMIN)
    assert converted.status_code == 200, converted.text
    assert "path: {id} is not a property of input_schema." in converted.json()["warnings"]


def test_an_imported_tool_is_a_draft_that_publishes_once_its_backend_does(api):
    body = {"spec": TEXT, "operation": "GET /orders/{order-id}", "backend": "orders"}
    converted = api.post("/api/catalog/openapi/tool", json=body, headers=ADMIN)
    assert converted.status_code == 200, converted.text
    tool = converted.json()["tool"]
    name = f"{tool['group']}_{tool['name']}"

    # The backend does not exist yet: the draft is saved, publishing waits for the backend.
    saved = api.put(f"/api/catalog/tools/{name}", json=tool, headers=ADMIN)
    assert saved.status_code == 200, saved.text
    refused = api.post(f"/api/catalog/tools/{name}/publish", headers=ADMIN)
    assert refused.status_code == 422
    assert [problem["field"] for problem in refused.json()["detail"]] == ["backend"]

    backend = {
        "name": "orders",
        "base_url": "https://orders.example.com/api/v1",
        "scopes": ["api://orders/access_as_user"],
    }
    assert api.put("/api/catalog/backends/orders", json=backend, headers=ADMIN).status_code == 200
    assert api.post("/api/catalog/backends/orders/publish", headers=ADMIN).status_code == 200
    published = api.post(f"/api/catalog/tools/{name}/publish", headers=ADMIN)
    assert published.status_code == 200, published.text
