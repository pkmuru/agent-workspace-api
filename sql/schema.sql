-- The tables of agent-workspace-api (PostgreSQL 13 or newer).
--
-- The app never creates or changes tables. The tables go into the schema named by
-- database.schema_name in config.yaml (staat); this file names no schema, so whoever runs it
-- picks the schema with the search path. Once per database, as a user that may create tables:
--     psql "postgresql://<user>@<host>:5432/<database>?sslmode=require" \
--          -c 'CREATE SCHEMA IF NOT EXISTS staat'
--     PGOPTIONS='-csearch_path=staat' \
--     psql "postgresql://<user>@<host>:5432/<database>?sslmode=require" -f sql/schema.sql
-- Without the search path the tables would land in "public", where the app does not look.
-- Running it again changes nothing (IF NOT EXISTS). A later change to a table is a new,
-- reviewed SQL statement, run by hand or by the DBA; then update app/models.py to match.

-- A user's group of chats. `owner` is the user's Microsoft Entra object id (oid).
CREATE TABLE IF NOT EXISTS projects (
    id          uuid         NOT NULL DEFAULT gen_random_uuid(),
    owner       varchar(100) NOT NULL,
    name        varchar(80)  NOT NULL,
    created_at  timestamptz  NOT NULL DEFAULT now(),
    updated_at  timestamptz  NOT NULL DEFAULT now(),
    CONSTRAINT pk_projects PRIMARY KEY (id),
    CONSTRAINT ck_projects_name_not_empty CHECK (length(name) >= 1)
);

-- A user cannot have two projects with the same name, ignoring case.
CREATE UNIQUE INDEX IF NOT EXISTS uq_projects_owner_lower_name ON projects (owner, lower(name));

-- Which chat is in which project. The chat itself lives on the Agent Server; only its thread
-- id is kept here. The primary key makes a chat belong to at most one project, and deleting
-- a project removes its links (the chats themselves stay).
CREATE TABLE IF NOT EXISTS project_threads (
    owner       varchar(100) NOT NULL,
    thread_id   text         NOT NULL,
    project_id  uuid         NOT NULL,
    added_at    timestamptz  NOT NULL DEFAULT now(),
    CONSTRAINT pk_project_threads PRIMARY KEY (owner, thread_id),
    CONSTRAINT fk_project_threads_project_id_projects
        FOREIGN KEY (project_id) REFERENCES projects (id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS ix_project_threads_project_id ON project_threads (project_id);

-- The tool catalog: backends and tools that the MCP server (staat-mcp) fetches from
-- GET /api/catalog/published and serves to agents. One row per backend or tool. `draft` is what
-- the admins edit; `published` is what the MCP server gets (NULL: not published). Both hold the
-- whole spec as JSON (BackendSpec, ToolSpec in app/schemas.py), so a new spec field needs no
-- table change. `updated_by` and `published_by` are the admin's Entra object id (oid); the
-- `_name` columns next to them hold the admin's display name at that time (the token's `name`
-- claim; empty when the token has none), for showing.
CREATE TABLE IF NOT EXISTS catalog_backends (
    name               varchar(64)  NOT NULL,
    draft              jsonb        NOT NULL,
    published          jsonb,
    updated_by         varchar(100) NOT NULL,
    updated_by_name    varchar(256) NOT NULL,
    updated_at         timestamptz  NOT NULL DEFAULT now(),
    published_by       varchar(100),
    published_by_name  varchar(256),
    published_at       timestamptz,
    CONSTRAINT pk_catalog_backends PRIMARY KEY (name),
    CONSTRAINT ck_catalog_backends_name CHECK (name ~ '^[a-z][a-z0-9_]*$')
);

-- A tool's name is the one the agent sees, `<group>_<name>`, so it is unique.
CREATE TABLE IF NOT EXISTS catalog_tools (
    name               varchar(64)  NOT NULL,
    draft              jsonb        NOT NULL,
    published          jsonb,
    updated_by         varchar(100) NOT NULL,
    updated_by_name    varchar(256) NOT NULL,
    updated_at         timestamptz  NOT NULL DEFAULT now(),
    published_by       varchar(100),
    published_by_name  varchar(256),
    published_at       timestamptz,
    CONSTRAINT pk_catalog_tools PRIMARY KEY (name),
    CONSTRAINT ck_catalog_tools_name CHECK (name ~ '^[a-z][a-z0-9_]*$')
);

-- Every published spec, numbered 1, 2, ... per backend or tool. Kept when the backend or tool
-- is deleted, so the history stays and a new one of the same name continues the numbering.
CREATE TABLE IF NOT EXISTS catalog_revisions (
    kind               varchar(10)  NOT NULL,
    name               varchar(64)  NOT NULL,
    version            integer      NOT NULL,
    spec               jsonb        NOT NULL,
    published_by       varchar(100) NOT NULL,
    published_by_name  varchar(256) NOT NULL,
    published_at       timestamptz  NOT NULL DEFAULT now(),
    CONSTRAINT pk_catalog_revisions PRIMARY KEY (kind, name, version),
    CONSTRAINT ck_catalog_revisions_kind CHECK (kind IN ('backend', 'tool')),
    CONSTRAINT ck_catalog_revisions_version CHECK (version >= 1)
);
