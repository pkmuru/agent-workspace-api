"""Import from OpenAPI: one endpoint of an OpenAPI 3 spec as a catalog tool (ToolSpec).

The web app's import page sends the spec to list its endpoints (`list_operations`), then once
for each endpoint the admin chooses (`to_tool`). Nothing is stored here: the web app saves the
tool as a draft with PUT /api/catalog/tools/{name}, and its backend need not exist until the
tool is published.

FastMCP's OpenAPI parser (what `FastMCP.from_openapi` uses,
https://gofastmcp.com/docs/integrations/openapi) does the schema work: it resolves $refs, turns
OpenAPI schemas into JSON Schema, and flattens the parameters and the JSON body's properties into
one argument schema (`flat_param_schema`), renaming clashes (`title__query`). Its `parameter_map`
says where each argument goes in the request; here that becomes the tool's templates
("${args.x}"). It keeps only the 2xx responses, so the error rules come from the document.
"""

import json
import re
from typing import Any
from urllib.parse import unquote, urlparse

import yaml
from fastmcp.utilities.openapi import HTTPRoute, parse_openapi_to_http_routes
from pydantic import ValidationError

from app.schemas import TOOL_NAME_MAX, OpenApiOperation, OpenApiOperationList, OpenApiTool, ToolSpec

MAX_SPEC_BYTES = 5 * 1024 * 1024
METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE")
# Sent by the backend's settings and the MCP server, so never a tool argument.
OWN_HEADERS = {"authorization", "accept", "content-type"}
# Documented answers that become the tool's error rules.
ERROR_STATUSES = ("400", "404", "409")
ANNOTATIONS: dict[str, dict[str, bool]] = {
    "GET": {"readOnlyHint": True},
    "PUT": {"idempotentHint": True},
    "DELETE": {"destructiveHint": True, "idempotentHint": True},
}
PLAIN_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


class OpenApiError(ValueError):
    """The spec cannot be read, or the endpoint cannot become a tool. The message says why."""


class _SafeLoader(yaml.SafeLoader):
    """Safe YAML without aliases (*name): a few nested ones can expand to gigabytes."""

    def fetch_alias(self) -> None:
        raise yaml.YAMLError("YAML aliases (*name) are not supported; expand them first")


# ---- The two calls -----------------------------------------------------------------------------


def list_operations(text: str) -> OpenApiOperationList:
    """Every endpoint of the spec, with the hints for whoever creates its backend."""
    document, routes = parse(text)
    info = document.get("info", {})
    title = str(info.get("title", ""))
    return OpenApiOperationList(
        title=title,
        version=str(info.get("version", "")),
        server=server_url(document),
        security=security_hints(document),
        suggested_backend=slug(title, 64) or "api",
        operations=[
            OpenApiOperation(
                id=endpoint_id(route),
                method=route.method,
                path=route.path,
                operation_id=route.operation_id,
                summary=route.summary,
                tags=route.tags,
                deprecated=bool(raw_operation(document, route).get("deprecated")),
                tool_name="_".join(tool_names(route)),
                unsupported=unsupported(route),
            )
            for route in routes
        ],
    )


def to_tool(text: str, endpoint: str, backend: str) -> OpenApiTool:
    """The endpoint ("GET /orders/{id}") as a tool that calls `backend`."""
    document, routes = parse(text)
    route = next((r for r in routes if endpoint_id(r) == endpoint), None)
    if route is None:
        raise OpenApiError(f"The spec has no endpoint {endpoint}.")
    if reason := unsupported(route):
        raise OpenApiError(f"{endpoint} cannot become a tool: {reason}.")
    warnings = [
        f"The spec has no {reference}: what uses it may be missing from the tool."
        for reference in missing_references(document, route)
    ]

    schema = route.flat_param_schema
    properties: dict[str, Any] = schema.get("properties", {})
    for flat, target in route.parameter_map.items():
        location, wire = target["location"], target["openapi_name"]
        if flat in properties and location == "cookie":
            del properties[flat]
            warnings.append(f"The cookie {wire} is left out: the MCP server sends no cookies.")
        elif flat in properties and location == "header" and wire.lower() in OWN_HEADERS:
            del properties[flat]
            warnings.append(f"The header {wire} is left out: the backend's settings send it.")

    # Templates name the argument; the request uses the spec's own name (`wire`).
    names = argument_names(list(properties))
    path = route.path
    query: dict[str, str] = {}
    headers: dict[str, str] = {}
    body_fields: dict[str, str] = {}
    whole_body = None
    body_properties = json_body_schema(route).get("properties", {})
    for flat, target in route.parameter_map.items():
        if flat not in names:  # left out above, or by FastMCP (a readOnly body field)
            continue
        location, wire = target["location"], target["openapi_name"]
        reference = f"${{args.{names[flat]}}}"
        if location == "path":
            path = path.replace(f"{{{wire}}}", f"{{{names[flat]}}}")
        elif location == "query":
            query[wire] = reference
            warnings += query_style_warnings(route, wire)
        elif location == "header":
            headers[wire] = reference
        elif wire in body_properties:
            body_fields[wire] = reference
        else:  # an array, a free-form object, …: the whole body is one argument
            whole_body = reference
    schema["properties"] = {names[flat]: value for flat, value in properties.items()}
    required = [names[flat] for flat in schema.pop("required", []) if flat in names]
    if required:
        schema["required"] = required

    streams = any(
        status.startswith("2") and "text/event-stream" in response.content_schema
        for status, response in route.responses.items()
    )
    if streams:
        warnings.append("The answer is an event stream: check the SSE decoder (text, typed or array).")
    if base_path := urlparse(server_url(document) or "").path.rstrip("/"):
        warnings.append(f"The spec's server URL ends in {base_path}: the backend's base_url must too.")
    if raw_operation(document, route).get("deprecated"):
        warnings.append("The spec marks this endpoint as deprecated.")

    group, name = tool_names(route)
    tool = {
        "name": name,
        "group": group,
        "description": "\n\n".join(t.strip() for t in (route.summary, route.description) if t and t.strip())
        or endpoint,
        "annotations": {**ANNOTATIONS.get(route.method, {}), "openWorldHint": False},
        # A GET only reads. What any other method does, the author has to say: publishing asks.
        "action_type": "READ" if route.method == "GET" else None,
        "input_schema": schema,
        "backend": backend,
        "method": route.method,
        "path": path,
        "mode": "sse" if streams else "rest",
        "sse": {"decoder": "text", "text_field": None, "progress": "text"} if streams else None,
        "query": query or None,
        "headers": headers or None,
        "body": body_fields or whole_body,
        "errors": error_rules(document, route),
    }
    try:
        spec = ToolSpec.model_validate(tool)
    except ValidationError as exc:
        raise OpenApiError(f"{endpoint} could not be converted: {first_error(exc)}.") from exc
    return OpenApiTool(tool=spec, warnings=warnings)


# ---- Reading the spec ------------------------------------------------------------------------


def parse(text: str) -> tuple[dict[str, Any], list[HTTPRoute]]:
    """The document and its endpoints."""
    document = read_document(text)
    try:
        routes = parse_openapi_to_http_routes(document)
    except ValueError as exc:  # FastMCP's "Invalid OpenAPI schema", from a pydantic ValidationError
        cause = exc.__cause__
        detail = first_error(cause) if isinstance(cause, ValidationError) else str(exc)
        raise OpenApiError(f"Not a valid OpenAPI document: {detail}.") from exc
    return document, routes


def read_document(text: str) -> dict[str, Any]:
    """The JSON or YAML text as JSON values: YAML's dates and number keys (`200:`) become text."""
    if len(text.encode()) > MAX_SPEC_BYTES:
        raise OpenApiError("The spec is larger than 5 MB.")
    if text.lstrip().startswith("{"):
        try:
            document = json.loads(text)
        except json.JSONDecodeError as exc:
            raise OpenApiError(f"Not valid JSON: {exc}.") from exc
    else:
        try:
            loaded = yaml.load(text, Loader=_SafeLoader)  # noqa: S506 (_SafeLoader is a SafeLoader)
        except yaml.YAMLError as exc:
            raise OpenApiError(f"Not valid YAML: {exc}") from exc
        document = json.loads(json.dumps(loaded, default=str))
    if not isinstance(document, dict):
        raise OpenApiError("Not an OpenAPI document: expected an object with openapi, info and paths.")
    if "swagger" in document:
        raise OpenApiError("This is Swagger 2.0: convert it to OpenAPI 3 first, e.g. with swagger2openapi.")
    # In YAML, `openapi: 3.1` and `version: 1.0` are numbers.
    document["openapi"] = version = str(document.get("openapi", ""))
    if not version.startswith("3."):
        raise OpenApiError("Not an OpenAPI 3 document: it has no openapi: 3.x field.")
    if isinstance(info := document.get("info"), dict) and "version" in info:
        info["version"] = str(info["version"])
    return document


def resolve(document: dict[str, Any], reference: str) -> Any:
    """What a local $ref ("#/components/schemas/Order") points at; None when nothing is there."""
    node: Any = document
    for part in reference.removeprefix("#/").split("/"):
        part = unquote(part).replace("~1", "/").replace("~0", "~")  # "%7B" is "{", "~1" is "/"
        if not isinstance(node, dict) or part not in node:
            return None
        node = node[part]
    return node


def first_error(exc: ValidationError) -> str:
    error = exc.errors()[0]
    return f"{'.'.join(map(str, error['loc'])) or '-'}: {error['msg']}"


# ---- Parts of the answer -----------------------------------------------------------------------


def endpoint_id(route: HTTPRoute) -> str:
    return f"{route.method} {route.path}"


def raw_operation(document: dict[str, Any], route: HTTPRoute) -> dict[str, Any]:
    """The operation as written in the spec, for what FastMCP does not keep."""
    path_item = document.get("paths", {}).get(route.path, {})
    return path_item.get(route.method.lower(), {}) if isinstance(path_item, dict) else {}


def slug(text: str, limit: int) -> str:
    """A catalog name: "getOrderById" -> "get_order_by_id", "Orders API" -> "orders_api"; "" when
    nothing is left or it would not start with a letter."""
    words = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", text)
    name = re.sub(r"[^a-z0-9]+", "_", words.lower()).strip("_")[:limit].rstrip("_")
    return name if name[:1].isalpha() else ""


def tool_names(route: HTTPRoute) -> tuple[str, str]:
    """(group, name): the group from the first tag, the name from the operationId, else from the
    method and path. As in FastMCP, the operationId is cut at "__" (FastAPI's ids end in the path
    and method after it: read_item_items__item_id__get)."""
    group = (slug(route.tags[0], 30) if route.tags else "") or "api"
    name = slug((route.operation_id or "").split("__")[0], 64) or slug(endpoint_id(route), 64)
    # "orders_get" in the group "orders" is "get"; "orders_2fa" stays: a name starts with a letter.
    if name.removeprefix(f"{group}_")[:1].isalpha():
        name = name.removeprefix(f"{group}_")
    return group, name[: TOOL_NAME_MAX - len(group) - 1].rstrip("_")


def unsupported(route: HTTPRoute) -> str | None:
    """Why the endpoint cannot become a tool; None when it can."""
    if route.method not in METHODS:
        return f"the catalog has no {route.method} tools"
    media_types = list(route.request_body.content_schema) if route.request_body else []
    # FastMCP reads the body's first media type, so that one decides.
    if media_types and not is_json(media_types[0]):
        return f"its body is {media_types[0]}, and the MCP server sends JSON only"
    return None


def is_json(media_type: str) -> bool:
    media_type = media_type.split(";")[0].strip().lower()
    return media_type == "application/json" or media_type.endswith("+json")


def json_body_schema(route: HTTPRoute) -> dict[str, Any]:
    if not route.request_body:
        return {}
    return next(iter(route.request_body.content_schema.values()), {})


def argument_names(flat_names: list[str]) -> dict[str, str]:
    """FastMCP's argument names as plain names, as templates need them: "order-id" -> "order_id",
    "title__query" -> "title_query". A plain name stays as it is."""
    names: dict[str, str] = {}
    used = set(flat_names)
    for flat in flat_names:
        name = flat
        if not PLAIN_NAME.fullmatch(flat) or "__" in flat:
            name = re.sub(r"[^a-z0-9]+", "_", flat.lower()).strip("_") or "argument"
            name = f"arg_{name}" if name[0].isdigit() else name
            while name in used:  # rare: that name is taken already
                name += "_"
        used.add(name)
        names[flat] = name
    return names


def missing_references(document: dict[str, Any], route: HTTPRoute) -> list[str]:
    """The $refs of the endpoint's parameters and body, also through other $refs, that point
    nowhere. FastMCP leaves out what uses them and only logs it."""
    path_item = document.get("paths", {}).get(route.path, {})
    operation = raw_operation(document, route)
    # What is left to look at: lists, objects, and where each $ref points.
    todo = [path_item.get("parameters"), operation.get("parameters"), operation.get("requestBody")]
    missing, seen = [], set()
    while todo:
        node = todo.pop()
        if isinstance(node, list):
            todo += node
        elif isinstance(node, dict):
            reference = node.get("$ref")
            if isinstance(reference, str) and reference not in seen:
                seen.add(reference)
                target = resolve(document, reference)
                if target is None:
                    missing.append(reference)
                else:
                    todo.append(target)
            todo += node.values()
    return sorted(missing)


def query_style_warnings(route: HTTPRoute, wire: str) -> list[str]:
    """The MCP server sends name=value, and a list as name=a&name=b: OpenAPI's default (form,
    explode). Other styles need a look."""
    parameter = next((p for p in route.parameters if p.location == "query" and p.name == wire), None)
    if parameter is None or ((parameter.style or "form") == "form" and parameter.explode is not False):
        return []
    style = f"style {parameter.style or 'form'}" + (", explode false" if parameter.explode is False else "")
    return [f"The query parameter {wire} has {style}: the MCP server sends {wire}=value; check the query."]


def error_rules(document: dict[str, Any], route: HTTPRoute) -> list[dict[str, Any]]:
    """The documented 400, 404 and 409 answers that have a description (first line)."""
    responses = raw_operation(document, route).get("responses", {})
    rules = []
    for status in ERROR_STATUSES:
        response = responses.get(status)
        description = str(response.get("description", "")).strip() if isinstance(response, dict) else ""
        message = description.split("\n")[0].strip()
        if message and "${" not in message:  # "${" would be read as a template
            rules.append({"status": int(status), "contains": None, "message": message})
    return rules


def server_url(document: dict[str, Any]) -> str | None:
    """The first server's URL, its variables filled in with their defaults."""
    servers = document.get("servers") or [{}]
    url = str(servers[0].get("url", ""))
    for name, variable in servers[0].get("variables", {}).items():
        url = url.replace(f"{{{name}}}", str(variable.get("default", "")))
    return url or None


def security_hints(document: dict[str, Any]) -> list[str]:
    """How the backend could sign in, one hint per security scheme of the spec."""
    hints = []
    for name, scheme in document.get("components", {}).get("securitySchemes", {}).items():
        if "$ref" in scheme:
            scheme = resolve(document, scheme["$ref"]) or {}
        kind = scheme.get("type")
        if kind in ("oauth2", "openIdConnect") or (
            kind == "http" and scheme.get("scheme", "").lower() == "bearer"
        ):
            scopes = [
                scope
                for flow in scheme.get("flows", {}).values()
                for scope in flow.get("scopes", {})
                if scope.startswith("api://")
            ]
            scope = ", ".join(scopes) or "the backend's api://… scope"
            hints.append(f"{name} ({kind}): use obo, with {scope}")
        elif kind == "apiKey" and scheme.get("in") == "header":
            header = scheme.get("name")
            hints.append(
                f"{name} (API key in the {header} header): use api_key, with api_key_header {header}"
            )
        else:
            where = f" in {scheme['in']}" if "in" in scheme else ""
            hints.append(f"{name} ({kind}{where}): not supported by the MCP server")
    return hints or ["none in the spec: use none, unless the backend needs a sign-in anyway"]
