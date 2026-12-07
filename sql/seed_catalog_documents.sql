-- The catalog records of the documents the agent makes for the user: the backend workspace (this
-- API) and the tools documents_create_presentation and documents_create_workbook, published. This
-- API builds and keeps the files itself (POST /api/files/presentations and /workbooks,
-- app/api/routes/files.py), so these records only tell the MCP server where to send the agent's
-- arguments.
--
--     psql "$DATABASE_URL" -f sql/seed_catalog_documents.sql      (after sql/schema.sql)
--
-- Safe to run again: it replaces the draft and the published spec of these three records (an edit
-- made in the UI meanwhile is overwritten) and adds a revision only when a spec changed. Other
-- records are not touched, so it does not matter whether sql/seed_catalog_staat.sql ran first.
--
-- BEFORE RUNNING outside local development: the backend workspace points at this API on
-- http://localhost:8000. For a deployed API set, in the backend's JSON:
--     "base_url": "https://<this API's host>"                no trailing /
--     "scopes":   ["api://<this API's client id>/.default"]
-- or run the script as it is and change them in the UI (Backends, then Publish). The MCP server's
-- app registration also needs the delegated permission access_as_user on this API, with admin
-- consent.
--
-- Each spec is stored as the API stores it: every field, defaults filled in.

BEGIN;

CREATE TEMP TABLE seed_catalog (kind text, name text, spec jsonb) ON COMMIT DROP;

INSERT INTO seed_catalog (kind, name, spec) VALUES
-- Backend workspace: this API itself (agent-workspace-api), as the user (obo), so the files the
-- documents tools make are theirs. Not a stand-in: set base_url and the scope to this API's.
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

-- Tool documents_create_presentation: the deck spec the agent writes, as the body of
-- POST /api/files/presentations (app/presentation.py), which builds the .pptx and keeps it for
-- the user. The schema suits OpenAI's strict function calling: every field required, the
-- optional ones null, no string length limits (the API has those).
('tool', 'documents_create_presentation', $seed$
{
  "name": "create_presentation",
  "group": "documents",
  "description": "Make a PowerPoint deck (.pptx) that the user downloads from the chat.\n\nYou write what the slides say; the tool lays them out on the corporate template, so fonts, colours and positions are not yours to set. The title slide is made from title and subtitle; slides are the slides after it.",
  "annotations": {
    "destructiveHint": false
  },
  "enabled": true,
  "input_schema": {
    "type": "object",
    "properties": {
      "title": {
        "type": "string",
        "description": "The deck's title, on its title slide."
      },
      "subtitle": {
        "anyOf": [
          {
            "type": "string"
          },
          {
            "type": "null"
          }
        ],
        "description": "A line under the title (topic, date, audience); null for none."
      },
      "file_name": {
        "anyOf": [
          {
            "type": "string"
          },
          {
            "type": "null"
          }
        ],
        "description": "The file's name without extension; null to name it after the title."
      },
      "slides": {
        "type": "array",
        "items": {
          "type": "object",
          "properties": {
            "layout": {
              "type": "string",
              "enum": [
                "section",
                "bullets",
                "two_column",
                "table",
                "chart",
                "closing"
              ],
              "description": "section: a divider between parts. bullets: points that make one message. two_column: a comparison (left, right). table: rows of data. chart: numbers to compare, a trend or shares. closing: the summary or next steps, as the last slide."
            },
            "title": {
              "type": "string",
              "description": "The slide's message as a short sentence, at most about 60 characters."
            },
            "bullets": {
              "anyOf": [
                {
                  "type": "array",
                  "items": {
                    "type": "object",
                    "properties": {
                      "text": {
                        "type": "string",
                        "description": "One point, at most about 12 words."
                      },
                      "level": {
                        "type": "integer",
                        "enum": [
                          0,
                          1
                        ],
                        "description": "0 for a point; 1 for a sub-point of the point before it."
                      }
                    },
                    "required": [
                      "text",
                      "level"
                    ],
                    "additionalProperties": false
                  },
                  "minItems": 1,
                  "maxItems": 30
                },
                {
                  "type": "null"
                }
              ],
              "description": "For bullets and closing: at most 6 per slide, of about 12 words each (more continue on another slide). Else null."
            },
            "left": {
              "anyOf": [
                {
                  "type": "object",
                  "properties": {
                    "heading": {
                      "anyOf": [
                        {
                          "type": "string"
                        },
                        {
                          "type": "null"
                        }
                      ],
                      "description": "The column's heading, e.g. 'Before' or 'Option A'; null for none."
                    },
                    "bullets": {
                      "type": "array",
                      "items": {
                        "type": "object",
                        "properties": {
                          "text": {
                            "type": "string",
                            "description": "One point, at most about 12 words."
                          },
                          "level": {
                            "type": "integer",
                            "enum": [
                              0,
                              1
                            ],
                            "description": "0 for a point; 1 for a sub-point of the point before it."
                          }
                        },
                        "required": [
                          "text",
                          "level"
                        ],
                        "additionalProperties": false
                      },
                      "minItems": 1,
                      "maxItems": 6
                    }
                  },
                  "required": [
                    "heading",
                    "bullets"
                  ],
                  "additionalProperties": false
                },
                {
                  "type": "null"
                }
              ],
              "description": "For two_column: the left side. Else null."
            },
            "right": {
              "anyOf": [
                {
                  "type": "object",
                  "properties": {
                    "heading": {
                      "anyOf": [
                        {
                          "type": "string"
                        },
                        {
                          "type": "null"
                        }
                      ],
                      "description": "The column's heading, e.g. 'Before' or 'Option A'; null for none."
                    },
                    "bullets": {
                      "type": "array",
                      "items": {
                        "type": "object",
                        "properties": {
                          "text": {
                            "type": "string",
                            "description": "One point, at most about 12 words."
                          },
                          "level": {
                            "type": "integer",
                            "enum": [
                              0,
                              1
                            ],
                            "description": "0 for a point; 1 for a sub-point of the point before it."
                          }
                        },
                        "required": [
                          "text",
                          "level"
                        ],
                        "additionalProperties": false
                      },
                      "minItems": 1,
                      "maxItems": 6
                    }
                  },
                  "required": [
                    "heading",
                    "bullets"
                  ],
                  "additionalProperties": false
                },
                {
                  "type": "null"
                }
              ],
              "description": "For two_column: the right side. Else null."
            },
            "table": {
              "anyOf": [
                {
                  "type": "object",
                  "properties": {
                    "columns": {
                      "type": "array",
                      "items": {
                        "type": "string"
                      },
                      "minItems": 1,
                      "maxItems": 8,
                      "description": "The column headings. Put a unit in the heading ('Amount (CHF)'), not in every cell."
                    },
                    "rows": {
                      "type": "array",
                      "items": {
                        "type": "array",
                        "items": {
                          "anyOf": [
                            {
                              "type": "string"
                            },
                            {
                              "type": "number"
                            }
                          ]
                        }
                      },
                      "minItems": 1,
                      "maxItems": 60,
                      "description": "One list per row, one value per column, in the order of columns. Numbers as JSON numbers, not text."
                    }
                  },
                  "required": [
                    "columns",
                    "rows"
                  ],
                  "additionalProperties": false
                },
                {
                  "type": "null"
                }
              ],
              "description": "For table: at most 12 rows per slide (more continue on another slide). Else null."
            },
            "chart": {
              "anyOf": [
                {
                  "type": "object",
                  "properties": {
                    "kind": {
                      "type": "string",
                      "enum": [
                        "bar",
                        "line",
                        "pie"
                      ],
                      "description": "bar: compare categories; line: a change over time; pie: shares of a whole (first series only, no negative values)."
                    },
                    "categories": {
                      "type": "array",
                      "items": {
                        "type": "string"
                      },
                      "minItems": 1,
                      "maxItems": 24,
                      "description": "The x axis (or the pie's slices), e.g. quarters or regions."
                    },
                    "series": {
                      "type": "array",
                      "items": {
                        "type": "object",
                        "properties": {
                          "name": {
                            "type": "string",
                            "description": "What the values are, shown in the legend."
                          },
                          "values": {
                            "type": "array",
                            "items": {
                              "type": "number"
                            },
                            "minItems": 1,
                            "maxItems": 24,
                            "description": "One number per category, in the order of categories."
                          }
                        },
                        "required": [
                          "name",
                          "values"
                        ],
                        "additionalProperties": false
                      },
                      "minItems": 1,
                      "maxItems": 8
                    }
                  },
                  "required": [
                    "kind",
                    "categories",
                    "series"
                  ],
                  "additionalProperties": false
                },
                {
                  "type": "null"
                }
              ],
              "description": "For chart. Else null."
            },
            "notes": {
              "anyOf": [
                {
                  "type": "string"
                },
                {
                  "type": "null"
                }
              ],
              "description": "Speaker notes: detail, sources, explanations. Null for none."
            }
          },
          "required": [
            "layout",
            "title",
            "bullets",
            "left",
            "right",
            "table",
            "chart",
            "notes"
          ],
          "additionalProperties": false
        },
        "minItems": 1,
        "maxItems": 30,
        "description": "The slides after the title slide."
      }
    },
    "required": [
      "title",
      "subtitle",
      "file_name",
      "slides"
    ],
    "additionalProperties": false
  },
  "backend": "workspace",
  "method": "POST",
  "path": "/api/files/presentations",
  "mode": "rest",
  "sse": null,
  "query": null,
  "body": {
    "title": "${args.title}",
    "subtitle": "${args.subtitle}",
    "fileName": "${args.file_name}",
    "slides": "${args.slides}"
  },
  "headers": null,
  "select": null,
  "errors": [],
  "use_when": "The user asks for slides, a deck, a presentation or a PowerPoint, e.g. of this conversation.",
  "not_for": "Excel or Word files: this tool makes PowerPoint decks only.",
  "prerequisites": "What the slides say: from the conversation and tool results only, never made up.",
  "output": "file: the file's name, size and what it holds (e.g. 7 slides). warnings: what was changed to make the slides fit, e.g. a slide continued on another; tell the user. ui: the card the chat shows the file with, from which the user downloads it; do not repeat it or link to it. Answer in one sentence.",
  "action_type": "PREPARE"
}
$seed$),

-- Tool documents_create_workbook: the workbook spec the agent writes, as the body of
-- POST /api/files/workbooks (app/workbook.py), which builds the .xlsx and keeps it for the user.
-- Strict function calling, as above.
('tool', 'documents_create_workbook', $seed$
{
  "name": "create_workbook",
  "group": "documents",
  "description": "Make an Excel workbook (.xlsx) that the user downloads from the chat.\n\nYou give the data and what each column holds; the tool formats it. Each sheet is an Excel table with filter buttons and its header row kept in view; numbers, percentages and dates get their formats; a totals row can sum the number columns. Write values only, never formulas: text that starts with = stays text.",
  "annotations": {
    "destructiveHint": false
  },
  "enabled": true,
  "input_schema": {
    "type": "object",
    "properties": {
      "title": {
        "type": "string",
        "description": "What the workbook holds, e.g. 'Q3 net new money by region'."
      },
      "file_name": {
        "anyOf": [
          {
            "type": "string"
          },
          {
            "type": "null"
          }
        ],
        "description": "The file's name without extension; null to name it after the title."
      },
      "sheets": {
        "type": "array",
        "items": {
          "type": "object",
          "properties": {
            "name": {
              "type": "string",
              "description": "The sheet's tab: at most 31 characters."
            },
            "columns": {
              "type": "array",
              "items": {
                "type": "object",
                "properties": {
                  "name": {
                    "type": "string",
                    "description": "The column's heading. Put a unit or currency in it: 'Amount (CHF)'."
                  },
                  "type": {
                    "type": "string",
                    "enum": [
                      "text",
                      "integer",
                      "number",
                      "percent",
                      "date"
                    ],
                    "description": "text; integer; number (2 decimals); percent (as a fraction: 0.125 for 12.5%); date (as YYYY-MM-DD)."
                  }
                },
                "required": [
                  "name",
                  "type"
                ],
                "additionalProperties": false
              },
              "minItems": 1,
              "maxItems": 30
            },
            "rows": {
              "type": "array",
              "description": "One list per row, one value per column, in the order of columns. Numbers as numbers, dates as YYYY-MM-DD, null for an empty cell.",
              "items": {
                "type": "array",
                "items": {
                  "anyOf": [
                    {
                      "type": "string"
                    },
                    {
                      "type": "number"
                    },
                    {
                      "type": "null"
                    }
                  ]
                }
              },
              "minItems": 1,
              "maxItems": 500
            },
            "totals": {
              "type": "boolean",
              "description": "true for a totals row that sums the integer and number columns."
            }
          },
          "required": [
            "name",
            "columns",
            "rows",
            "totals"
          ],
          "additionalProperties": false
        },
        "minItems": 1,
        "maxItems": 10
      }
    },
    "required": [
      "title",
      "file_name",
      "sheets"
    ],
    "additionalProperties": false
  },
  "backend": "workspace",
  "method": "POST",
  "path": "/api/files/workbooks",
  "mode": "rest",
  "sse": null,
  "query": null,
  "body": {
    "title": "${args.title}",
    "fileName": "${args.file_name}",
    "sheets": "${args.sheets}"
  },
  "headers": null,
  "select": null,
  "errors": [],
  "use_when": "The user asks for an Excel file, a spreadsheet or a workbook, e.g. of a table in this conversation.",
  "not_for": "Slides: use documents_create_presentation. Word documents: not available.",
  "prerequisites": "The data: from the conversation and tool results only, never made up. Copy every row the user wants; at most 500 a sheet.",
  "output": "file: the file's name, size and what it holds. warnings: what was changed, e.g. a sheet's name Excel refuses; tell the user. ui: the card the chat shows the file with, from which the user downloads it; do not repeat it or link to it. Answer in one sentence.",
  "action_type": "PREPARE"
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
