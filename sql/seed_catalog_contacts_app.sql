-- The sample of an MCP app that opens in the chat's side panel: the app `contacts`
-- (agent-workspace-ui: apps/staat-mcp-apps/pages/contacts, `display: drawer`), published, and the
-- tool `contacts_search` linked to it, so hosts show the clients it finds in the app.
--
--     PGOPTIONS='-csearch_path=staat' psql "$DATABASE_URL" -f sql/seed_catalog_contacts_app.sql
--     (after sql/seed_catalog_staat.sql; the schema of database.schema_name: without it psql looks
--     in "public" and finds no tables)
--
-- The tool stays as it is: its published spec and its draft only gain `"app": "contacts"`, so edits
-- made in the UI are kept. A contacts_search that is not published is left alone. Safe to run
-- again: the app's record is replaced, and a revision is added only when a spec changed.
--
-- Local only, as it is: the app is the built page, served by `pnpm nx preview staat-mcp-apps` on
-- http://localhost:5174 (see seed_catalog_hello_app.sql). Deployed, set its page URL in the App
-- catalog.
--
-- Each spec is stored as the API stores it: every field, defaults filled in.

BEGIN;

CREATE TEMP TABLE seed_catalog (kind text, name text, spec jsonb) ON COMMIT DROP;

-- The page the tool's result is shown in: ui://staat/contacts on the MCP server. `display: drawer`:
-- the chat opens it in its side panel, where a client's details have room beside the list.
INSERT INTO seed_catalog (kind, name, spec) VALUES
('app', 'contacts', $seed$
{
  "name": "contacts",
  "title": "Contacts",
  "description": "Shows the clients the contacts_search tool found: a list, and one client's addresses, phones and accounts. The sample of an app that opens in the chat's side panel.",
  "html_url": "http://localhost:5174/contacts/index.html",
  "enabled": true,
  "display": "drawer"
}
$seed$);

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

-- The link: contacts_search shows its result in the app (published first, above, as the API wants).
UPDATE catalog_tools
SET draft = draft || '{"app": "contacts"}'::jsonb,
    published = published || '{"app": "contacts"}'::jsonb,
    updated_by = 'seed',
    updated_by_name = 'Seed script',
    updated_at = now(),
    published_by = 'seed',
    published_by_name = 'Seed script',
    published_at = now()
WHERE name = 'contacts_search'
  AND published IS NOT NULL
  AND published->>'app' IS DISTINCT FROM 'contacts';

INSERT INTO seed_catalog (kind, name, spec)
SELECT 'tool', name, published FROM catalog_tools WHERE name = 'contacts_search' AND published IS NOT NULL;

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
