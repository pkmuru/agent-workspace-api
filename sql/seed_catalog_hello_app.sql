-- The sample MCP app, published: the app `hello` (agent-workspace-ui: apps/staat-mcp-apps/pages/hello),
-- the tool `hello_greet` that is shown in it, and the backend `demo` that tool calls.
--
--     PGOPTIONS='-csearch_path=staat' psql "$DATABASE_URL" -f sql/seed_catalog_hello_app.sql      (after sql/schema.sql)
--     (the schema of database.schema_name: without it psql looks in "public" and finds no tables)
--
-- Safe to run again: it replaces the draft and the published spec of these three records (an edit
-- made in the UI meanwhile is overwritten) and adds a revision only when a spec changed. Other
-- records are not touched.
--
-- Local only, as it is:
--   - backend demo is staat-mcp's dev/mock_backend.py (http://localhost:9000, no sign-in), which
--     answers GET /hello?name=Ada with {"greeting": "Hello, Ada!", "servedAt": "<time>"};
--   - app hello is the built page, served by `pnpm nx preview staat-mcp-apps` (after
--     `pnpm nx build staat-mcp-apps`) on http://localhost:5174. Not `pnpm nx dev`: a page in the dev
--     server loads its scripts from paths that do not resolve inside a host's iframe.
-- With catalog.allowed_hosts set, publishing these again in the UI needs localhost in it.
--
-- Each spec is stored as the API stores it: every field, defaults filled in.

BEGIN;

CREATE TEMP TABLE seed_catalog (kind text, name text, spec jsonb) ON COMMIT DROP;

INSERT INTO seed_catalog (kind, name, spec) VALUES
('backend', 'demo', $seed$
{
  "name": "demo",
  "base_url": "http://localhost:9000",
  "auth": "none",
  "scopes": [],
  "api_key_ref": "",
  "api_key_header": "X-Api-Key",
  "headers": {},
  "timeout_seconds": 30.0,
  "stream_idle_timeout_seconds": 120.0,
  "stream_total_timeout_seconds": 300.0,
  "endpoints": {},
  "probe_path": "",
  "enabled": true
}
$seed$),

-- The page the tool's result is shown in: ui://staat/hello on the MCP server.
('app', 'hello', $seed$
{
  "name": "hello",
  "title": "Hello",
  "description": "Shows the greeting of the hello_greet tool. The sample MCP app.",
  "html_url": "http://localhost:5174/hello/index.html",
  "enabled": true
}
$seed$),

-- The page's "Say hello again" button calls this tool too, through the host.
('tool', 'hello_greet', $seed$
{
  "name": "greet",
  "group": "hello",
  "description": "Greet someone by name. The host shows the greeting in the hello app; tell the user it is there.",
  "output": "The greeting and the time the server made it.",
  "action_type": "READ",
  "annotations": {
    "readOnlyHint": true
  },
  "enabled": true,
  "input_schema": {
    "type": "object",
    "properties": {
      "name": {
        "type": "string",
        "minLength": 1,
        "description": "Who to greet, e.g. Ada"
      }
    },
    "required": [
      "name"
    ]
  },
  "backend": "demo",
  "method": "GET",
  "path": "/hello",
  "mode": "rest",
  "sse": null,
  "query": {
    "name": "${args.name}"
  },
  "body": null,
  "headers": null,
  "select": null,
  "errors": [],
  "app": "hello"
}
$seed$)
;

INSERT INTO catalog_backends
    (name, draft, published, updated_by, updated_by_name, published_by, published_by_name, published_at)
SELECT name, spec, spec, 'seed', 'Seed script', 'seed', 'Seed script', now()
FROM seed_catalog
WHERE kind = 'backend'
ON CONFLICT (name) DO UPDATE SET
    draft = EXCLUDED.draft,
    published = EXCLUDED.published,
    updated_by = EXCLUDED.updated_by,
    updated_by_name = EXCLUDED.updated_by_name,
    updated_at = now(),
    published_by = EXCLUDED.published_by,
    published_by_name = EXCLUDED.published_by_name,
    published_at = EXCLUDED.published_at;

INSERT INTO catalog_apps
    (name, draft, published, updated_by, updated_by_name, published_by, published_by_name, published_at)
SELECT name, spec, spec, 'seed', 'Seed script', 'seed', 'Seed script', now()
FROM seed_catalog
WHERE kind = 'app'
ON CONFLICT (name) DO UPDATE SET
    draft = EXCLUDED.draft,
    published = EXCLUDED.published,
    updated_by = EXCLUDED.updated_by,
    updated_by_name = EXCLUDED.updated_by_name,
    updated_at = now(),
    published_by = EXCLUDED.published_by,
    published_by_name = EXCLUDED.published_by_name,
    published_at = EXCLUDED.published_at;

INSERT INTO catalog_tools
    (name, draft, published, updated_by, updated_by_name, published_by, published_by_name, published_at)
SELECT name, spec, spec, 'seed', 'Seed script', 'seed', 'Seed script', now()
FROM seed_catalog
WHERE kind = 'tool'
ON CONFLICT (name) DO UPDATE SET
    draft = EXCLUDED.draft,
    published = EXCLUDED.published,
    updated_by = EXCLUDED.updated_by,
    updated_by_name = EXCLUDED.updated_by_name,
    updated_at = now(),
    published_by = EXCLUDED.published_by,
    published_by_name = EXCLUDED.published_by_name,
    published_at = EXCLUDED.published_at;

-- The history the UI shows: the next version per record, unless its latest revision is this spec.
INSERT INTO catalog_revisions (kind, name, version, spec, published_by, published_by_name, published_at)
SELECT seed.kind, seed.name, coalesce(latest.version, 0) + 1, seed.spec, 'seed', 'Seed script', now()
FROM seed_catalog AS seed
LEFT JOIN LATERAL (
    SELECT version, spec
    FROM catalog_revisions
    WHERE kind = seed.kind AND name = seed.name
    ORDER BY version DESC
    LIMIT 1
) AS latest ON true
WHERE latest.spec IS DISTINCT FROM seed.spec;

COMMIT;
