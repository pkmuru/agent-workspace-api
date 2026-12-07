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

-- Skills: instructions an agent loads on demand (app/api/routes/skills.py).
--
-- Every published skill, numbered 1, 2, ... per name. A revision never changes: a conversation
-- pins the revision of each skill it uses, and the agent fetches that revision by its number.
-- So the app only ever reads and inserts rows here (see "Database tables" in README.md for the
-- grants). No foreign key to skills: the revisions stay when a skill is deleted, so pinned
-- conversations keep working, a restore can bring the skill back, and a new skill of the same
-- name continues the numbering. `description` is a copy of the bundle's, so the feed that
-- agents poll reads it without loading the whole bundle.
CREATE TABLE IF NOT EXISTS skill_revisions (
    name               varchar(64)   NOT NULL,
    version            integer       NOT NULL,
    bundle             jsonb         NOT NULL,
    description        varchar(1024) NOT NULL,
    published_by       varchar(100)  NOT NULL,
    published_by_name  varchar(256)  NOT NULL,
    published_at       timestamptz   NOT NULL DEFAULT now(),
    CONSTRAINT pk_skill_revisions PRIMARY KEY (name, version),
    CONSTRAINT ck_skill_revisions_version CHECK (version >= 1)
);

-- One row per skill. `draft` is what the admins edit: the whole SkillSpec (app/schemas.py) as
-- JSON, so a new spec field needs no table change. `published_revision` is the version, in
-- skill_revisions, that agents get (NULL: not published); the foreign key makes sure that
-- revision exists. The `_by` and `_name` columns are as in the catalog tables above.
CREATE TABLE IF NOT EXISTS skills (
    name                varchar(64)  NOT NULL,
    draft               jsonb        NOT NULL,
    published_revision  integer,
    updated_by          varchar(100) NOT NULL,
    updated_by_name     varchar(256) NOT NULL,
    updated_at          timestamptz  NOT NULL DEFAULT now(),
    published_by        varchar(100),
    published_by_name   varchar(256),
    published_at        timestamptz,
    CONSTRAINT pk_skills PRIMARY KEY (name),
    CONSTRAINT ck_skills_name CHECK (name ~ '^[a-z0-9]+(-[a-z0-9]+)*$'),
    CONSTRAINT ck_skills_published_revision CHECK (published_revision IS NULL OR published_revision >= 1),
    CONSTRAINT fk_skills_published_revision_skill_revisions
        FOREIGN KEY (name, published_revision) REFERENCES skill_revisions (name, version)
);

-- The skills an agent uses when the user picks none: `defaultSkills` of GET /api/skills/published.
-- `agent_id` is the id the agent sends as ?agentId=. `skills` is a JSON array of skill names, in
-- order. A name that is not published (anymore) is left out when served, so no foreign key.
CREATE TABLE IF NOT EXISTS agent_skill_defaults (
    agent_id         varchar(128) NOT NULL,
    skills           jsonb        NOT NULL,
    updated_by       varchar(100) NOT NULL,
    updated_by_name  varchar(256) NOT NULL,
    updated_at       timestamptz  NOT NULL DEFAULT now(),
    CONSTRAINT pk_agent_skill_defaults PRIMARY KEY (agent_id),
    CONSTRAINT ck_agent_skill_defaults_skills CHECK (jsonb_typeof(skills) = 'array')
);

-- The agents' prompt (app/api/routes/prompts.py): the template from which the API writes the
-- part of an agent's system prompt that is about its tools and skills. One row per agent;
-- `name` is the id the agent sends as ?agentId=, or 'default' for the agents without a row of
-- their own. `draft` and `published` hold a PromptSpec (app/schemas.py) as JSON, as in the
-- catalog tables above; so do the `_by` and `_name` columns.
CREATE TABLE IF NOT EXISTS agent_prompts (
    name               varchar(128) NOT NULL,
    draft              jsonb        NOT NULL,
    published          jsonb,
    updated_by         varchar(100) NOT NULL,
    updated_by_name    varchar(256) NOT NULL,
    updated_at         timestamptz  NOT NULL DEFAULT now(),
    published_by       varchar(100),
    published_by_name  varchar(256),
    published_at       timestamptz,
    CONSTRAINT pk_agent_prompts PRIMARY KEY (name)
);

-- Every published prompt template, numbered 1, 2, ... per agent. Kept when the agent's row is
-- deleted, so the history stays and a new row of the same name continues the numbering.
CREATE TABLE IF NOT EXISTS agent_prompt_revisions (
    name               varchar(128) NOT NULL,
    version            integer      NOT NULL,
    spec               jsonb        NOT NULL,
    published_by       varchar(100) NOT NULL,
    published_by_name  varchar(256) NOT NULL,
    published_at       timestamptz  NOT NULL DEFAULT now(),
    CONSTRAINT pk_agent_prompt_revisions PRIMARY KEY (name, version),
    CONSTRAINT ck_agent_prompt_revisions_version CHECK (version >= 1)
);

-- Files made for a user, such as a PowerPoint deck an agent asked for (app/api/routes/files.py).
-- The tool that asks calls this API as the user (on-behalf-of), so `owner` is that user's Entra
-- object id, and only that user can download them. A file is kept until `expires_at`
-- (files.retention_days in config.yaml); a user's expired files are deleted when the next one is
-- made for that user. The bytes are not here: Azure Blob Storage keeps them, under the file's id
-- (app/core/storage.py).
CREATE TABLE IF NOT EXISTS generated_files (
    id          uuid          NOT NULL DEFAULT gen_random_uuid(),
    owner       varchar(100)  NOT NULL,
    name        varchar(200)  NOT NULL,
    mime        varchar(100)  NOT NULL,
    size        integer       NOT NULL,
    created_at  timestamptz   NOT NULL DEFAULT now(),
    expires_at  timestamptz   NOT NULL,
    CONSTRAINT pk_generated_files PRIMARY KEY (id),
    CONSTRAINT ck_generated_files_name_not_empty CHECK (length(name) >= 1),
    CONSTRAINT ck_generated_files_size CHECK (size >= 0)
);

CREATE INDEX IF NOT EXISTS ix_generated_files_owner_expires_at ON generated_files (owner, expires_at);
