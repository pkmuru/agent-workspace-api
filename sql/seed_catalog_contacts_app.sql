-- The sample of an MCP app that gets its own data and opens in the chat's side panel: the app
-- `contacts` (agent-workspace-ui: apps/staat-mcp-apps/pages/contacts, `display: drawer`) and the
-- tool `show_contacts` that opens it, both published.
--
--     PGOPTIONS='-csearch_path=staat' psql "$DATABASE_URL" -f sql/seed_catalog_contacts_app.sql
--     (after sql/seed_catalog_staat.sql; the schema of database.schema_name: without it psql looks
--     in "public" and finds no tables)
--
-- Data and UI stay apart, so the agent composes them:
--   - contacts_search (seed_catalog_staat.sql) stays a data tool: the agent calls it when it needs
--     a client's data for its own answer, and no app opens;
--   - show_contacts has no backend: the agent calls it when the user should see the clients. It
--     answers with its arguments, and the app opens with them;
--   - the app's page then finds the clients itself, by calling contacts_search through the chat
--     (the app's `tools`: the tools its page may call).
-- Safe to run again: the app's and show_contacts' records are replaced, and a revision is added
-- only when a spec changed. Publishing the app needs contacts_search published, so run
-- seed_catalog_staat.sql first.
--
-- Local only, as it is: the app is the built page, served by `pnpm nx preview staat-mcp-apps` on
-- http://localhost:5174 (see seed_catalog_hello_app.sql). Deployed, set its page URL in the App
-- catalog.
--
-- Each spec is stored as the API stores it: every field, defaults filled in.

BEGIN;

CREATE TEMP TABLE seed_catalog (kind text, name text, spec jsonb) ON COMMIT DROP;

INSERT INTO seed_catalog (kind, name, spec) VALUES
-- The page: ui://staat/contacts on the MCP server. `display: drawer`: the chat opens it in its side
-- panel, where a client's details have room beside the list. `tools`: what the page may call.
('app', 'contacts', $seed$
{
  "name": "contacts",
  "title": "Contacts",
  "description": "A contacts browser: search clients by name or client id, and see one client's addresses, phones and accounts. The page finds the clients itself, with contacts_search. The sample of an app that opens in the chat's side panel and gets its own data.",
  "html_url": "http://localhost:5174/contacts/index.html",
  "enabled": true,
  "display": "drawer",
  "tools": [
    "contacts_search"
  ]
}
$seed$),

-- No backend: the tool answers with its arguments, and the app searches with them.
('tool', 'show_contacts', $seed$
{
  "name": "contacts",
  "group": "show",
  "description": "Show the user a contacts browser: it searches clients by name or client id and shows their details, addresses, phones and accounts. Example: text \"gavinski\".",
  "use_when": "The user wants to see, browse or look through clients.",
  "not_for": "Getting a client's data for your own answer: use contacts_search, which returns it to you.",
  "output": "Only that the app is shown; the clients it lists are not returned to you.",
  "action_type": "READ",
  "annotations": {
    "readOnlyHint": true
  },
  "enabled": true,
  "input_schema": {
    "type": "object",
    "properties": {
      "text": {
        "type": "string",
        "description": "A name or a client id, e.g. gavinski",
        "examples": [
          "gavinski"
        ]
      }
    }
  },
  "mode": "rest",
  "sse": null,
  "query": null,
  "body": null,
  "headers": null,
  "select": null,
  "errors": [],
  "app": "contacts"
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
