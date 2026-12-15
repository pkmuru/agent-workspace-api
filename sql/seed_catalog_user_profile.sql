-- The tool user_profile, published: the signed-in user's name, sign-in name (UPN), email and GPN,
-- from GET /api/me of THIS API, and the backend `workspace` (this API) it calls.
--
--     PGOPTIONS='-csearch_path=staat' psql "$DATABASE_URL" -f sql/seed_catalog_user_profile.sql      (after sql/schema.sql)
--     (the schema of database.schema_name: without it psql looks in "public" and finds no tables)
--
-- Safe to run again: it replaces the draft and the published spec of these two records (an edit
-- made in the UI meanwhile is overwritten) and adds a revision only when a spec changed. Other
-- records are not touched.
--
-- The MCP server calls GET /api/me with the user's token exchanged on-behalf-of (auth obo), so the
-- answer is always the agent's own user, and the agent passes nothing. Before it works:
--   - backend workspace: "base_url" is this API (http://localhost:8000 when run locally), and
--     "scopes" is ["api://<this API's client id>/.default"]: replace CHANGE-ME, here or in the UI;
--   - the MCP server's app registration has the delegated permission access_as_user on this API,
--     with admin consent;
--   - the GPN comes from the claim user_claims.gpn names, and the email from the `email` optional
--     claim, both on THIS API's app registration (Token configuration);
--   - the MCP server runs with auth on: without a user's token there is nothing to exchange, and
--     this API answers 401.
-- With catalog.allowed_hosts set, publishing these again in the UI needs the API's host in it.
--
-- Each spec is stored as the API stores it: every field, defaults filled in.

BEGIN;

CREATE TEMP TABLE seed_catalog (kind text, name text, spec jsonb) ON COMMIT DROP;

INSERT INTO seed_catalog (kind, name, spec) VALUES
('backend', 'workspace', $seed$
{
  "name": "workspace",
  "base_url": "http://localhost:8000",
  "auth": "obo",
  "scopes": [
    "api://CHANGE-ME-agent-workspace-api-client-id/.default"
  ],
  "api_key_ref": "",
  "api_key_header": "X-Api-Key",
  "headers": {},
  "timeout_seconds": 30.0,
  "stream_idle_timeout_seconds": 120.0,
  "stream_total_timeout_seconds": 300.0,
  "endpoints": {},
  "probe_path": "/healthz",
  "enabled": true
}
$seed$),

-- No arguments: who the user is comes from their token, never from the agent.
('tool', 'user_profile', $seed$
{
  "name": "profile",
  "group": "user",
  "description": "Show the signed-in user's own profile: name, sign-in name (UPN), email and GPN. This is the person using this assistant, not a client.",
  "use_when": "The user asks who they are, or which email or GPN is on record for them.",
  "not_for": "Passing the user's own email or GPN to other tools: they already act as the signed-in user.",
  "output": "The user's name, upn, email, gpn and Entra object id (oid). A value is null when the user's sign-in does not carry it.",
  "action_type": "READ",
  "annotations": {
    "readOnlyHint": true
  },
  "enabled": true,
  "input_schema": {
    "type": "object",
    "properties": {}
  },
  "backend": "workspace",
  "method": "GET",
  "path": "/api/me",
  "mode": "rest",
  "sse": null,
  "query": null,
  "body": null,
  "headers": null,
  "select": null,
  "errors": []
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
