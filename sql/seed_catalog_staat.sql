-- The STAAT tools that used to be Python code in staat-mcp (src/staat_mcp/features/contacts.py,
-- insights.py, assistant.py), as catalog records: three backends and four tools, published.
--
--     PGOPTIONS='-csearch_path=staat' psql "$DATABASE_URL" -f sql/seed_catalog_staat.sql      (after sql/schema.sql)
--     (the schema of database.schema_name: without it psql looks in "public" and finds no tables)
--
-- Safe to run again: it replaces the draft and the published spec of these seven records (an
-- edit made in the UI meanwhile is overwritten) and adds a revision only when a spec changed.
-- Other records are not touched.
--
-- BEFORE RUNNING outside local development: the backends below point at the local stand-in
-- (staat-mcp dev/mock_backend.py, http://localhost:9000, no sign-in). For the real services set,
-- in each backend's JSON:
--     "base_url": "https://<host>"                          no trailing /
--     "auth":     "obo"                                     the user's token, exchanged on-behalf-of
--     "scopes":   ["api://<that-api-client-id>/.default"]
-- or run the script as it is and change them in the UI (Backends, then Publish).
--
-- In staat-mcp the three code features must be off (features: in config.yaml) and
-- catalog.enabled true: a code tool keeps its name, so it would hide the record.
--
-- Each spec is stored as the API stores it: every field, defaults filled in.

BEGIN;

CREATE TEMP TABLE seed_catalog (kind text, name text, spec jsonb) ON COMMIT DROP;

INSERT INTO seed_catalog (kind, name, spec) VALUES
-- Backend contacts: contact search (today the STAAT Assist Lookup Service).
('backend', 'contacts', $seed$
{
  "name": "contacts",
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

-- Backend insights: insight documents (today also the Lookup Service). An insight
-- document takes two STAAT insights calls of up to 30s each, hence the 60s timeout.
('backend', 'insights', $seed$
{
  "name": "insights",
  "base_url": "http://localhost:9000",
  "auth": "none",
  "scopes": [],
  "api_key_ref": "",
  "api_key_header": "X-Api-Key",
  "headers": {},
  "timeout_seconds": 60.0,
  "stream_idle_timeout_seconds": 120.0,
  "stream_total_timeout_seconds": 300.0,
  "endpoints": {},
  "probe_path": "",
  "enabled": true
}
$seed$),

-- Backend assistant: the STAAT assistant, which streams its answer (SSE).
('backend', 'assistant', $seed$
{
  "name": "assistant",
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

-- Tool contacts_search. `select` reduces the service's contact to what tells clients apart:
-- full name, one line per address and phone, accounts.
('tool', 'contacts_search', $seed$
{
  "name": "search",
  "group": "contacts",
  "description": "Search the clients the user may see, by name, client id, phone number or free text.\n\nGive at least one of text, first_name, last_name, client_id or phone; every criterion given must match. When more than one client matches, list them for the user (name, date of birth, city, accounts) and ask which one they mean; then use that client's client_id with insights_get.",
  "use_when": "The user asks about a client by name, client id or phone number.\nYou need a client_id for insights_get.",
  "output": "Each client's id, name, date of birth, addresses, phones and accounts, best match first, and `total`, how many clients matched in all. When `total` is larger than the number of clients returned, narrow the search or get the next page with offset.",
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
        "description": "Free text across all client fields, e.g. 'james gavinski'; a trailing * matches by prefix",
        "examples": [
          "james gavinski"
        ]
      },
      "first_name": {
        "type": "string",
        "description": "First name, any case; a trailing * matches by prefix, e.g. JAM*",
        "examples": [
          "JAM*"
        ]
      },
      "last_name": {
        "type": "string",
        "description": "Last name, any case; a trailing * matches by prefix",
        "examples": [
          "gavinski"
        ]
      },
      "client_id": {
        "type": "string",
        "description": "Client id, e.g. 512937600; a trailing * matches by prefix",
        "examples": [
          "512937600"
        ]
      },
      "phone": {
        "type": "string",
        "description": "Phone number without the area code; spaces and dashes are ignored, e.g. 639-7810",
        "examples": [
          "639-7810"
        ]
      },
      "area_code": {
        "type": "string",
        "description": "Phone area code, e.g. 980; use with phone",
        "examples": [
          "980"
        ]
      },
      "limit": {
        "type": "integer",
        "minimum": 1,
        "maximum": 50,
        "description": "Maximum number of clients to return"
      },
      "offset": {
        "type": "integer",
        "minimum": 0,
        "description": "Clients to skip, for the next page when total is larger than returned"
      }
    }
  },
  "backend": "contacts",
  "method": "POST",
  "path": "/api/contact-lookup/search",
  "mode": "rest",
  "sse": null,
  "query": null,
  "body": {
    "text": "${args.text}",
    "attributes": {
      "clientId": "${args.client_id}",
      "firstName": "${args.first_name}",
      "lastName": "${args.last_name}",
      "phone": "${args.phone}",
      "areaCode": "${args.area_code}"
    },
    "top": "${args.limit}",
    "skip": "${args.offset}"
  },
  "headers": null,
  "select": "{clients: items[?clientId].{client_id: clientId, name: join(' ', [prefix, firstName, middleName, lastName, suffix][?@]), status: status, date_of_birth: dateOfBirth, employer: employer, addresses: ((addresses || `[]`)[].join(', ', [line, city, join(' ', [state, zip][?@]), countryCode][?@]))[?@], phones: ((phones || `[]`)[].join(' ', [countryCode && join('', ['+', countryCode]), areaCode && join('', ['(', areaCode, ')']), number, extension && join('', ['x', extension]), label && join('', ['(', label, ')'])][?@]))[?@], accounts: (accounts || `[]`)[].{split: split, account_number: accountNumber, status: status}}, total: total}",
  "errors": [
    {
      "status": 403,
      "contains": "split",
      "message": "This user is not set up for any client split, so there are no clients they may see. An administrator has to grant split access."
    }
  ]
}
$seed$),

-- Tool insights_get. The service takes the advisor's GPN from the user's token.
('tool', 'insights_get', $seed$
{
  "name": "get",
  "group": "insights",
  "description": "Get a client's insight document (retention pack): holdings, highlights and talking points. Show the document to the user as returned.",
  "use_when": "The user asks for a client's retention pack, holdings, highlights or talking points.",
  "prerequisites": "A client_id: one the user gave, or the one they picked from contacts_search.",
  "action_type": "READ",
  "annotations": {
    "readOnlyHint": true
  },
  "enabled": true,
  "input_schema": {
    "type": "object",
    "properties": {
      "client_id": {
        "type": "string",
        "minLength": 1,
        "description": "Client id from contacts_search, e.g. 512937600",
        "examples": [
          "512937600"
        ]
      },
      "format": {
        "type": "string",
        "enum": [
          "markdown",
          "text"
        ],
        "description": "markdown keeps headings and tables; text is shorter. Use markdown unless asked otherwise",
        "examples": [
          "markdown"
        ]
      }
    },
    "required": [
      "client_id",
      "format"
    ]
  },
  "backend": "insights",
  "method": "POST",
  "path": "/api/insight-documents-lookup",
  "mode": "rest",
  "sse": null,
  "query": null,
  "body": {
    "clientId": "${args.client_id}",
    "format": "${args.format}"
  },
  "headers": null,
  "select": "{format: format, content: content}",
  "errors": [
    {
      "status": 404,
      "contains": null,
      "message": "No insight document is available for client ${args.client_id}. Check the client id with contacts_search."
    },
    {
      "status": 400,
      "contains": "gpn",
      "message": "The signed-in user has no GPN (financial advisor number) on record, so insight documents cannot be looked up for them."
    }
  ]
}
$seed$),

-- Tool assistant_ask: the client gets the answer text and status as progress while it streams.
('tool', 'assistant_ask', $seed$
{
  "name": "ask",
  "group": "assistant",
  "description": "Ask the STAAT assistant a free-text question about markets, products or house views.\n\nThe answer streams while it is generated and can take a while; the full text is returned at the end.",
  "action_type": "READ",
  "annotations": {
    "readOnlyHint": true,
    "openWorldHint": true
  },
  "enabled": true,
  "input_schema": {
    "type": "object",
    "properties": {
      "question": {
        "type": "string",
        "minLength": 3,
        "description": "The user's question, in their own words",
        "examples": [
          "What is the house view on Swiss equities?"
        ]
      }
    },
    "required": [
      "question"
    ]
  },
  "backend": "assistant",
  "method": "POST",
  "path": "/chat",
  "mode": "sse",
  "sse": {
    "decoder": "typed",
    "text_field": null,
    "progress": "text"
  },
  "query": null,
  "body": {
    "question": "${args.question}"
  },
  "headers": null,
  "select": null,
  "errors": []
}
$seed$),

-- Tool assistant_chat: as assistant_ask, but the client gets the assistant's events unchanged.
('tool', 'assistant_chat', $seed$
{
  "name": "chat",
  "group": "assistant",
  "description": "Ask the STAAT assistant a free-text question and let the user follow its work live.\n\nSame answer as assistant_ask; while it works, the user's app receives the assistant's own status, text and follow-up events. The full answer is returned at the end.",
  "action_type": "READ",
  "annotations": {
    "readOnlyHint": true,
    "openWorldHint": true
  },
  "enabled": true,
  "input_schema": {
    "type": "object",
    "properties": {
      "question": {
        "type": "string",
        "minLength": 3,
        "description": "The user's question, in their own words",
        "examples": [
          "What is the house view on Swiss equities?"
        ]
      }
    },
    "required": [
      "question"
    ]
  },
  "backend": "assistant",
  "method": "POST",
  "path": "/chat",
  "mode": "sse",
  "sse": {
    "decoder": "typed",
    "text_field": null,
    "progress": "raw"
  },
  "query": null,
  "body": {
    "question": "${args.question}"
  },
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
