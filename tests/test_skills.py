"""Skills against a real PostgreSQL (the `api` fixture, see conftest.py).

Most tests sign in as the fake user (X-Test-GPN picks the GPN; config.test.yaml has the admins).
The two routes the agents call check real tokens, made by the `sign` fixture, because they
accept app-only tokens.
"""

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import URL, create_engine, text
from sqlalchemy.exc import IntegrityError

from app.schemas import RESERVED_SKILL_NAMES, PublishedSkills, SkillRevisionOut

EXAMPLE = Path(__file__).parent / "data" / "skills.example.json"

ADMIN = {"X-Test-GPN": "12345678"}  # in catalog.admin_users of config.test.yaml

CONTACTS = {
    "name": "contacts",
    "description": "Search contacts. Use when the user asks for someone's email or phone.",
    "instructions": "# Contacts\n\nCall `contacts_search` with the name the user gave.",
    "files": {"references/fields.md": "# Fields\n"},
    "tools": ["contacts_search"],
}


def put(api: TestClient, name: str, spec: dict[str, Any]):
    return api.put(f"/api/skills/{name}", json=spec, headers=ADMIN)


def save(api: TestClient, spec: dict[str, Any]) -> dict:
    """Saves the spec as the draft of the skill it names."""
    response = put(api, spec["name"], spec)
    assert response.status_code == 200, response.text
    return response.json()


def publish(api: TestClient, name: str):
    return api.post(f"/api/skills/{name}/publish", headers=ADMIN)


def published_ok(api: TestClient, name: str) -> dict:
    response = publish(api, name)
    assert response.status_code == 200, response.text
    return response.json()


def problems(response) -> list[tuple[str, str]]:
    """The (field, message) pairs of a 422 with our own problems."""
    assert response.status_code == 422, response.text
    return [(p["field"], p["message"]) for p in response.json()["detail"]]


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


# ---- Drafts ----------------------------------------------------------------------------------


def test_save_read_and_list_drafts(api):
    created = save(api, CONTACTS)
    assert created["state"] == "draft"
    assert created["draft"] == CONTACTS
    assert (created["published"], created["publishedRevision"]) == (None, None)
    assert (created["updatedBy"], created["updatedByName"]) == ("anna", "Anna")
    assert api.get("/api/skills/contacts").json() == created

    # Saving again replaces the draft.
    replaced = save(api, CONTACTS | {"files": {}})
    assert replaced["draft"]["files"] == {}
    assert replaced["updatedAt"] > created["updatedAt"]

    # A half-written skill can be saved: defaults fill in the rest.
    half = save(api, {"name": "kyc-checklist"})
    assert half["draft"] == {
        "name": "kyc-checklist",
        "description": "",
        "instructions": "",
        "files": {},
        "tools": [],
    }

    listed = api.get("/api/skills").json()["items"]
    assert [s["name"] for s in listed] == ["contacts", "kyc-checklist"]
    assert listed[0]["description"] == CONTACTS["description"]
    assert listed[0]["tools"] == ["contacts_search"]  # so the web app can show which skills use a tool
    # The list leaves out the instructions and files.
    assert "draft" not in listed[0]
    assert api.get("/api/skills/nothing").json() == {"detail": "Skill not found."}


def test_names_must_be_lowercase_words_with_hyphens(api):
    for name in ("Contacts", "contacts_search", "-contacts", "contacts-", "two--hyphens", "x" * 65):
        assert put(api, name, CONTACTS | {"name": name}).status_code == 422, name
    # Paths of this API cannot be skill names.
    for name in ("agents", "published", "deleted"):
        assert put(api, name, CONTACTS | {"name": name}).status_code == 422, name
    # The path and the spec must name the same skill.
    assert problems(put(api, "people", CONTACTS)) == [
        ("name", "The path names 'people', the spec 'contacts'.")
    ]


def test_every_fixed_path_under_skills_is_a_reserved_name(anonymous):
    """A new route such as /api/skills/import must also go into RESERVED_SKILL_NAMES; otherwise a
    skill called "import" could be saved and then never be opened."""
    fixed = set()
    for path in anonymous.get("/openapi.json").json()["paths"]:
        parts = path.split("/")  # "/api/skills/agents/{agent_id}" -> ["", "api", "skills", "agents", ...]
        if len(parts) > 3 and parts[2] == "skills" and not parts[3].startswith("{"):
            fixed.add(parts[3])
    assert fixed == set(RESERVED_SKILL_NAMES)


def test_file_paths_must_stay_inside_the_skill(api):
    for path in (
        "../secrets.md",
        "references/../../x.md",
        "/etc/passwd",
        "SKILL.md",
        "a//b.md",
        "a\\b.md",
        "",
    ):
        response = put(api, "contacts", CONTACTS | {"files": {path: "text"}})
        assert response.status_code == 422, path
    assert save(api, CONTACTS | {"files": {"templates/reply.md": "Dear ..."}})["state"] == "draft"


def test_linked_tools_are_tool_names_each_once(api):
    wrong = [
        ["contacts search"],  # a space
        ["contacts.search"],  # model APIs refuse a "." in a tool name
        ["x" * 65],
        [""],
        ["contacts_search", "contacts_search"],
        [f"tool_{n}" for n in range(21)],
    ]
    for tools in wrong:
        assert put(api, "contacts", CONTACTS | {"tools": tools}).status_code == 422, tools
    # Any well-formed name is fine: the tool may be one of the MCP server's own, not in the catalog.
    tools = ["contacts_search", "Insights-Get", *(f"tool_{n}" for n in range(18))]
    assert save(api, CONTACTS | {"tools": tools})["draft"]["tools"] == tools  # in the order given


def test_text_that_postgresql_cannot_store_is_refused_not_a_500(api):
    """Pasted text can hold a NUL character, or half of an emoji (a lone surrogate)."""

    def put_raw(spec: dict[str, Any]):
        # As raw JSON: the test client itself cannot encode a lone surrogate.
        headers = ADMIN | {"Content-Type": "application/json"}
        return api.put("/api/skills/contacts", content=json.dumps(spec), headers=headers)

    wrong = {
        "instructions": CONTACTS | {"instructions": "Step 1\u0000"},
        "description": CONTACTS | {"description": "Half an emoji \ud83d"},
        "files.references/a.md": CONTACTS | {"files": {"references/a.md": "a\u0000b"}},
        "files": CONTACTS | {"files": {"a\u0000.md": "text"}},  # in a path
    }
    for where, spec in wrong.items():
        response = put_raw(spec)
        assert response.status_code == 422, where
        assert response.json()["detail"][0]["msg"].startswith(f"Value error, {where}: has a character"), where
    # Whole emoji, other scripts and line breaks are fine.
    fine = "Grüezi 👋 你好\r\n\tdone"
    assert save(api, CONTACTS | {"instructions": fine})["draft"]["instructions"] == fine


def test_the_list_does_not_need_the_large_texts(api):
    """The list is built from small values that PostgreSQL picks out, at any size of skill."""
    big = "x" * 100_000
    large = CONTACTS | {"instructions": big, "files": {f"file-{n}.md": big for n in range(20)}}
    save(api, large)  # about 2 MB
    assert [(s["name"], s["state"]) for s in api.get("/api/skills").json()["items"]] == [
        ("contacts", "draft")
    ]
    published_ok(api, "contacts")
    assert api.get("/api/skills").json()["items"][0]["state"] == "published"
    save(api, large | {"instructions": big[:-1] + "y"})  # one character differs
    listed = api.get("/api/skills").json()["items"][0]
    assert (listed["state"], listed["tools"]) == ("changed", ["contacts_search"])
    assert len(api.get("/api/skills").content) < 2000
    # The detail agrees with the list, and has the texts.
    entry = api.get("/api/skills/contacts").json()
    assert (entry["state"], len(entry["draft"]["files"])) == ("changed", 20)


def test_sizes_are_limited(api):
    too_big = [
        CONTACTS | {"description": "x" * 1025},
        CONTACTS | {"instructions": "x" * 100_001},
        CONTACTS | {"files": {"big.md": "x" * 100_001}},
        CONTACTS | {"files": {f"file-{n}.md": "" for n in range(21)}},
        CONTACTS | {"license": "MIT"},  # unknown fields are refused, not lost
    ]
    for spec in too_big:
        assert put(api, "contacts", spec).status_code == 422
    at_the_limit = CONTACTS | {
        "description": "x" * 1024,
        "instructions": "x" * 100_000,
        "files": {f"file-{n}.md": "" for n in range(20)},
    }
    assert save(api, at_the_limit)["state"] == "draft"


# ---- Publish ---------------------------------------------------------------------------------


def test_publish_needs_a_description_and_instructions(api):
    save(api, {"name": "contacts", "description": " ", "instructions": ""})
    assert problems(publish(api, "contacts")) == [
        (
            "description",
            "A published skill needs a description: the agent reads it to decide when to use the skill.",
        ),
        ("instructions", "A published skill needs instructions."),
    ]
    assert api.get("/api/skills/contacts").json()["state"] == "draft"
    assert publish(api, "nothing").status_code == 404


def test_publish_adds_revisions_and_the_state_follows(api):
    save(api, CONTACTS)
    first = published_ok(api, "contacts")
    assert (first["state"], first["publishedRevision"]) == ("published", 1)
    assert first["published"] == first["draft"]
    assert (first["publishedBy"], first["publishedByName"]) == ("anna", "Anna")

    # A new draft does not change what is published until it is published itself.
    response = api.put(
        "/api/skills/contacts",
        json=CONTACTS | {"instructions": "Version two."},
        headers=ADMIN | {"X-Test-User": "ben"},
    )
    changed = response.json()
    assert changed["state"] == "changed"
    assert (changed["updatedByName"], changed["publishedByName"]) == ("Ben", "Anna")
    assert changed["published"]["instructions"] == CONTACTS["instructions"]

    second = published_ok(api, "contacts")
    assert (second["state"], second["publishedRevision"]) == ("published", 2)
    assert second["published"]["instructions"] == "Version two."

    revisions = api.get("/api/skills/contacts/revisions").json()["items"]
    assert [r["version"] for r in revisions] == [2, 1]
    assert set(revisions[0]) == {"version", "publishedBy", "publishedByName", "publishedAt"}


def test_unpublish_delete_and_restore(api, sign):
    save(api, CONTACTS)
    published_ok(api, "contacts")
    save(api, CONTACTS | {"instructions": "Version two."})
    published_ok(api, "contacts")

    unpublished = api.post("/api/skills/contacts/unpublish", headers=ADMIN).json()
    assert (unpublished["state"], unpublished["publishedRevision"], unpublished["published"]) == (
        "draft",
        None,
        None,
    )
    assert (unpublished["publishedBy"], unpublished["publishedAt"]) == (None, None)
    assert unpublished["draft"]["instructions"] == "Version two."
    assert api.post("/api/skills/nothing/unpublish", headers=ADMIN).status_code == 404

    # A conversation that pinned a revision can still fetch it.
    assert api.get("/api/skills/contacts/revisions/1", headers=bearer(sign())).status_code == 200

    # Delete keeps the revisions.
    assert api.delete("/api/skills/contacts", headers=ADMIN).status_code == 204
    assert api.get("/api/skills/contacts").status_code == 404
    assert api.delete("/api/skills/contacts", headers=ADMIN).status_code == 404
    assert [r["version"] for r in api.get("/api/skills/contacts/revisions").json()["items"]] == [2, 1]

    # Restore brings the skill back, as a draft.
    restored = api.post("/api/skills/contacts/revisions/1/restore", headers=ADMIN).json()
    assert (restored["state"], restored["draft"]["instructions"]) == ("draft", CONTACTS["instructions"])
    assert api.post("/api/skills/contacts/revisions/9/restore", headers=ADMIN).status_code == 404

    # Publishing it again continues the numbering: version 3 is not mistaken for the old 1.
    assert published_ok(api, "contacts")["publishedRevision"] == 3


def test_restore_into_a_published_skill_changes_only_the_draft(api):
    save(api, CONTACTS)
    published_ok(api, "contacts")
    save(api, CONTACTS | {"instructions": "Version two."})
    published_ok(api, "contacts")
    restored = api.post("/api/skills/contacts/revisions/1/restore", headers=ADMIN).json()
    assert restored["state"] == "changed"
    assert restored["draft"]["instructions"] == CONTACTS["instructions"]
    assert (restored["publishedRevision"], restored["published"]["instructions"]) == (2, "Version two.")


def test_deleted_skills_are_listed_until_restored(api):
    save(api, CONTACTS)
    published_ok(api, "contacts")
    save(api, CONTACTS | {"description": "Search contacts, v2."})
    published_ok(api, "contacts")
    save(api, CONTACTS | {"name": "kyc-checklist"})  # never published
    save(api, CONTACTS | {"name": "client-insights"})
    published_ok(api, "client-insights")  # published, not deleted
    assert api.get("/api/skills/deleted").json() == {"items": []}

    api.delete("/api/skills/contacts", headers=ADMIN)
    api.delete("/api/skills/kyc-checklist", headers=ADMIN)
    deleted = api.get("/api/skills/deleted").json()["items"]
    # Only the one that was published leaves something to restore; its newest revision shows.
    assert [(d["name"], d["lastRevision"], d["description"]) for d in deleted] == [
        ("contacts", 2, "Search contacts, v2.")
    ]
    assert set(deleted[0]) == {"name", "description", "lastRevision", "publishedByName", "publishedAt"}

    api.post("/api/skills/contacts/revisions/2/restore", headers=ADMIN)
    assert api.get("/api/skills/deleted").json() == {"items": []}


def test_the_database_refuses_a_pointer_to_a_missing_revision(api, schema_url: URL):
    """The foreign key on skills.published_revision: a hand-made change in the database cannot
    point a skill at a revision that does not exist."""
    save(api, CONTACTS)
    published_ok(api, "contacts")
    engine = create_engine(schema_url)
    try:
        with pytest.raises(IntegrityError), engine.begin() as connection:
            connection.execute(text("UPDATE skills SET published_revision = 9 WHERE name = 'contacts'"))
    finally:
        engine.dispose()
    assert api.get("/api/skills/contacts").json()["publishedRevision"] == 1


# ---- Who may do what -------------------------------------------------------------------------


def test_changes_need_a_catalog_admin_and_reading_needs_only_a_sign_in(api):
    save(api, CONTACTS)
    published_ok(api, "contacts")
    changes = [
        ("PUT", "/api/skills/contacts", CONTACTS),
        ("DELETE", "/api/skills/contacts", None),
        ("POST", "/api/skills/contacts/publish", None),
        ("POST", "/api/skills/contacts/unpublish", None),
        ("POST", "/api/skills/contacts/revisions/1/restore", None),
        ("PUT", "/api/skills/agents/workspace", {"skills": ["contacts"]}),
        ("DELETE", "/api/skills/agents/workspace", None),
    ]
    refused = {"": "Your token has no user_gpn claim.", "99999999": "You are not in catalog.admin_users."}
    for gpn, detail in refused.items():
        for method, url, body in changes:
            response = api.request(method, url, json=body, headers={"X-Test-GPN": gpn})
            assert response.status_code == 403, (gpn, method, url)
            assert response.json() == {"detail": detail}

    for url in (
        "/api/skills",
        "/api/skills/contacts",
        "/api/skills/contacts/revisions",
        "/api/skills/agents",
    ):
        assert api.get(url).status_code == 200, url
    assert api.get("/api/skills/contacts").json()["state"] == "published"  # nothing changed


# ---- Agent defaults --------------------------------------------------------------------------


def test_set_replace_and_delete_an_agents_defaults(api):
    save(api, CONTACTS)
    save(api, CONTACTS | {"name": "client-insights"})
    url = "/api/skills/agents/workspace"

    saved = api.put(url, json={"skills": ["contacts", "client-insights", "contacts"]}, headers=ADMIN).json()
    assert saved["agentId"] == "workspace"
    assert saved["skills"] == ["contacts", "client-insights"]  # in order, each once
    assert (saved["updatedBy"], saved["updatedByName"]) == ("anna", "Anna")

    replaced = api.put(url, json={"skills": ["client-insights"]}, headers=ADMIN).json()
    assert replaced["skills"] == ["client-insights"]
    api.put("/api/skills/agents/helpdesk", json={"skills": []}, headers=ADMIN)
    listed = api.get("/api/skills/agents").json()["items"]
    assert [(a["agentId"], a["skills"]) for a in listed] == [
        ("helpdesk", []),
        ("workspace", ["client-insights"]),
    ]

    assert api.delete(url, headers=ADMIN).status_code == 204
    assert api.delete(url, headers=ADMIN).status_code == 404
    assert [a["agentId"] for a in api.get("/api/skills/agents").json()["items"]] == ["helpdesk"]


def test_an_agent_id_has_plain_characters_only(api, sign):
    save(api, CONTACTS)
    for agent_id in ("workspace", "Helpdesk.v2", "team:agent_1", "0b9c2f4e-7a1d-4c7e-9f52-3a6d8e1b2c4d"):
        response = api.put(f"/api/skills/agents/{agent_id}", json={"skills": ["contacts"]}, headers=ADMIN)
        assert response.status_code == 200, agent_id
    for agent_id in ("a%00b", "a%20b", "-agent", "x" * 129):
        response = api.put(f"/api/skills/agents/{agent_id}", json={"skills": ["contacts"]}, headers=ADMIN)
        assert response.status_code == 422, agent_id
        feed = api.get(f"/api/skills/published?agentId={agent_id}", headers=bearer(sign()))
        assert feed.status_code == 422, agent_id


def test_defaults_must_name_existing_skills(api):
    save(api, CONTACTS)
    response = api.put(
        "/api/skills/agents/workspace", json={"skills": ["contacts", "nothing", "gone"]}, headers=ADMIN
    )
    assert problems(response) == [
        ("skills", "There is no skill nothing."),
        ("skills", "There is no skill gone."),
    ]
    assert api.get("/api/skills/agents").json() == {"items": []}
    # Not a skill name at all, and too many names.
    assert (
        api.put("/api/skills/agents/workspace", json={"skills": ["Not A Name"]}, headers=ADMIN).status_code
        == 422
    )
    too_many = {"skills": ["contacts"] * 51}
    assert api.put("/api/skills/agents/workspace", json=too_many, headers=ADMIN).status_code == 422


# ---- What the agent gets ---------------------------------------------------------------------


def test_the_feed_has_the_published_skills_and_the_agents_defaults(api, sign):
    save(api, CONTACTS)
    published_ok(api, "contacts")
    save(api, CONTACTS | {"name": "client-insights", "description": "Find a client."})
    published_ok(api, "client-insights")
    save(api, CONTACTS | {"name": "kyc-checklist"})  # a draft only
    # A newer draft is not served before it is published.
    save(api, CONTACTS | {"description": "Not yet."})
    api.put(
        "/api/skills/agents/workspace",
        json={"skills": ["kyc-checklist", "contacts", "client-insights"]},
        headers=ADMIN,
    )

    headers = bearer(sign())  # an agent's app-only token
    feed = api.get("/api/skills/published?agentId=workspace", headers=headers).json()
    assert feed["items"] == [
        {"name": "client-insights", "description": "Find a client.", "revision": 1},
        {"name": "contacts", "description": CONTACTS["description"], "revision": 1},
    ]
    # In the stored order, without the skill that is not published.
    assert feed["defaultSkills"] == ["contacts", "client-insights"]

    # Unpublishing a default takes it out of the defaults too.
    api.post("/api/skills/contacts/unpublish", headers=ADMIN)
    feed = api.get("/api/skills/published?agentId=workspace", headers=headers).json()
    assert [s["name"] for s in feed["items"]] == ["client-insights"]
    assert feed["defaultSkills"] == ["client-insights"]

    # Without an agent id, or for an agent without defaults: no defaults.
    assert api.get("/api/skills/published", headers=headers).json()["defaultSkills"] == []
    assert api.get("/api/skills/published?agentId=helpdesk", headers=headers).json()["defaultSkills"] == []


def test_the_feed_has_an_etag_and_a_version_that_follows_publishing(api, sign):
    url = "/api/skills/published?agentId=workspace"
    headers = bearer(sign())
    empty = api.get(url, headers=headers)
    assert empty.json() == {"version": empty.json()["version"], "items": [], "defaultSkills": []}
    assert empty.headers["ETag"] == f'"{empty.json()["version"]}"'

    save(api, CONTACTS)
    published_ok(api, "contacts")
    first = api.get(url, headers=headers)
    assert first.json()["version"] != empty.json()["version"]
    unchanged = api.get(url, headers=headers | {"If-None-Match": first.headers["ETag"]})
    assert unchanged.status_code == 304
    assert unchanged.content == b""

    # Saving a draft changes nothing; publishing it does; so does a change of the defaults.
    save(api, CONTACTS | {"instructions": "Version two."})
    assert api.get(url, headers=headers).json()["version"] == first.json()["version"]
    published_ok(api, "contacts")
    second = api.get(url, headers=headers | {"If-None-Match": first.headers["ETag"]})
    assert second.status_code == 200
    assert second.json()["items"][0]["revision"] == 2
    api.put("/api/skills/agents/workspace", json={"skills": ["contacts"]}, headers=ADMIN)
    third = api.get(url, headers=headers).json()
    assert third["defaultSkills"] == ["contacts"]
    assert third["version"] not in {first.json()["version"], second.json()["version"]}


def test_the_agent_fetches_a_revision_by_name_and_version(api, sign):
    save(api, CONTACTS)
    published_ok(api, "contacts")
    save(api, CONTACTS | {"instructions": "Version two."})
    published_ok(api, "contacts")

    headers = bearer(sign())
    first = api.get("/api/skills/contacts/revisions/1", headers=headers).json()
    assert (first["name"], first["version"], first["bundle"]) == ("contacts", 1, CONTACTS)
    assert (first["publishedBy"], first["publishedByName"]) == ("anna", "Anna")
    assert api.get("/api/skills/contacts/revisions/2", headers=headers).json()["bundle"]["instructions"] == (
        "Version two."
    )
    assert api.get("/api/skills/contacts/revisions/3", headers=headers).json() == {
        "detail": "Revision not found."
    }
    assert api.get("/api/skills/nothing/revisions/1", headers=headers).status_code == 404


def test_the_agents_routes_accept_any_valid_token_for_this_api(api, sign):
    save(api, CONTACTS)
    published_ok(api, "contacts")
    for url in ("/api/skills/published", "/api/skills/contacts/revisions/1"):
        assert api.get(url, headers=bearer(sign())).status_code == 200, url  # an agent, app-only
        assert api.get(url, headers=bearer(sign(scp="access_as_user"))).status_code == 200, url  # a user
        assert api.get(url, headers=bearer(sign(scp="other_scope"))).status_code == 403, url
        assert api.get(url).status_code == 401, url


# ---- The contract with the agent -------------------------------------------------------------


def test_the_example_answers_fit_the_response_models():
    """tests/data/skills.example.json shows the two answers the agent reads; the agent's tests
    can read the same file."""
    example = json.loads(EXAMPLE.read_text())
    feed = PublishedSkills.model_validate(example["published"])
    assert feed.model_dump(mode="json", by_alias=True) == example["published"]
    revision = SkillRevisionOut.model_validate(example["revision"])
    assert revision.model_dump(mode="json", by_alias=True) == example["revision"]


def test_publishing_the_example_skill_serves_the_same_bundle(api, sign):
    bundle = json.loads(EXAMPLE.read_text())["revision"]["bundle"]
    save(api, bundle)
    published_ok(api, bundle["name"])
    served = api.get(f"/api/skills/{bundle['name']}/revisions/1", headers=bearer(sign())).json()
    assert served["bundle"] == bundle
