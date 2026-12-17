-- The sample MCP app, published: the app `hello` (agent-workspace-ui: apps/staat-mcp-apps/pages/hello)
-- and the tool `hello_greet` that opens it. The page needs only a name, so the tool has no backend:
-- it calls nothing, and its arguments are what the page shows ("Hello, Ada!").
--
--     PGOPTIONS='-csearch_path=staat' psql "$DATABASE_URL" -f sql/seed_catalog_hello_app.sql      (after sql/schema.sql)
--     (the schema of database.schema_name: without it psql looks in "public" and finds no tables)
--
-- Safe to run again: it replaces the draft and the published spec of these two records (an edit
-- made in the UI meanwhile is overwritten) and adds a revision only when a spec changed. Other
-- records are not touched. An earlier version of this script also published the backend `demo`
-- (staat-mcp's mock backend), which hello_greet called; a database that has it keeps it, and it can
-- be deleted in the Tool catalog once no tool uses it.
--
-- Local only, as it is: app hello is the built page, served by `pnpm nx preview staat-mcp-apps`
-- (after `pnpm nx build staat-mcp-apps`) on http://localhost:5174. Not `pnpm nx dev`: a page in the
-- dev server loads its scripts from paths that do not resolve inside a host's iframe.
-- With catalog.allowed_hosts set, publishing these again in the UI needs localhost in it.
--
-- Each spec is stored as the API stores it: every field, defaults filled in.

BEGIN;

CREATE TEMP TABLE seed_catalog (kind text, name text, spec jsonb) ON COMMIT DROP;

INSERT INTO seed_catalog (kind, name, spec) VALUES
-- The page the tool opens: ui://staat/hello on the MCP server.
('app', 'hello', $seed$
{
  "name": "hello",
  "title": "Hello",
  "description": "Greets someone by name: the name the hello_greet tool was given. The sample MCP app.",
  "html_url": "http://localhost:5174/hello/index.html",
  "enabled": true
}
$seed$),

-- No backend: the tool answers with its arguments, and the app shows them.
('tool', 'hello_greet', $seed$
{
  "name": "greet",
  "group": "hello",
  "description": "Greet someone by name: the hello app shows the greeting to the user. Tell the user it is there.",
  "output": "Only that the app is shown; the greeting is not returned to you.",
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
  "mode": "rest",
  "sse": null,
  "query": null,
  "body": null,
  "headers": null,
  "select": null,
  "errors": [],
  "app": "hello"
}
$seed$)
;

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
