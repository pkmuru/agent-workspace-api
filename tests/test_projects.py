"""Projects API against a real PostgreSQL (the `api` fixture; skipped without TEST_DATABASE_URL)."""

from __future__ import annotations

import uuid

from fastapi.testclient import TestClient


def create(api: TestClient, name: str, user: str = "anna") -> dict:
    response = api.post("/api/projects", json={"name": name}, headers={"X-Test-User": user})
    assert response.status_code == 201, response.text
    return response.json()


def move(api: TestClient, thread_id: str, project_id: str | None, user: str = "anna"):
    return api.put(
        f"/api/threads/{thread_id}/project", json={"projectId": project_id}, headers={"X-Test-User": user}
    )


def listed(api: TestClient, user: str = "anna") -> list[dict]:
    response = api.get("/api/projects", headers={"X-Test-User": user})
    assert response.status_code == 200, response.text
    return response.json()["items"]


def test_requires_a_token(anonymous):
    response = anonymous.get("/api/projects")
    assert response.status_code == 401
    assert response.json() == {"detail": "Missing bearer token"}


def test_without_a_database_projects_are_unavailable_and_the_rest_works(no_database):
    response = no_database.get("/api/projects")
    assert response.status_code == 503
    assert response.json() == {"detail": "The database is unavailable."}
    assert no_database.get("/api/people", params={"q": "anna"}).status_code == 200


def test_create_list_rename_and_delete(api):
    retail = create(api, "  Retail expansion  ")
    assert retail["name"] == "Retail expansion"
    assert retail["threadIds"] == []
    assert set(retail) == {"id", "name", "createdAt", "updatedAt", "threadIds"}
    create(api, "Q3 close")
    assert [p["name"] for p in listed(api)] == ["Q3 close", "Retail expansion"]

    renamed = api.patch(f"/api/projects/{retail['id']}", json={"name": "Retail EMEA"})
    assert renamed.status_code == 200
    assert renamed.json()["name"] == "Retail EMEA"
    assert renamed.json()["updatedAt"] > retail["updatedAt"]
    assert renamed.json()["createdAt"] == retail["createdAt"]

    deleted = api.delete(f"/api/projects/{retail['id']}")
    assert deleted.status_code == 204
    assert deleted.content == b""
    assert [p["name"] for p in listed(api)] == ["Q3 close"]
    assert api.delete(f"/api/projects/{retail['id']}").status_code == 404


def test_names_are_validated_and_unique_per_user_ignoring_case(api):
    assert api.post("/api/projects", json={"name": "   "}).status_code == 422
    assert api.post("/api/projects", json={"name": "x" * 81}).status_code == 422
    assert api.post("/api/projects", json={}).status_code == 422
    first = create(api, "Retail")
    duplicate = api.post("/api/projects", json={"name": "RETAIL"})
    assert duplicate.status_code == 409
    assert duplicate.json()["detail"] == "You already have a project with this name."
    other = create(api, "Other")
    assert api.patch(f"/api/projects/{other['id']}", json={"name": "retail"}).status_code == 409
    # Renaming a project to its own name in another case is not a duplicate.
    assert api.patch(f"/api/projects/{first['id']}", json={"name": "RETAIL"}).json()["name"] == "RETAIL"
    # Another user may use the same name.
    create(api, "Retail", user="ben")
    assert listed(api)[1]["id"] == first["id"]


def test_a_chat_is_in_one_project_at_a_time(api):
    retail = create(api, "Retail")
    close = create(api, "Close")
    moved = move(api, "thread-1", retail["id"])
    assert moved.status_code == 204
    assert moved.content == b""
    assert move(api, "thread-2", retail["id"]).status_code == 204
    assert move(api, "thread-1", close["id"]).status_code == 204
    by_name = {p["name"]: p["threadIds"] for p in listed(api)}
    assert by_name == {"Close": ["thread-1"], "Retail": ["thread-2"]}

    assert move(api, "thread-2", None).status_code == 204
    assert {p["name"]: p["threadIds"] for p in listed(api)} == {"Close": ["thread-1"], "Retail": []}
    assert move(api, "thread-1", str(uuid.uuid4())).status_code == 404
    # `projectId` must be sent, as an id or null.
    assert api.put("/api/threads/thread-1/project", json={}).status_code == 422
    assert move(api, "thread-1", "not-an-id").status_code == 422


def test_chats_are_listed_in_the_order_they_were_added(api):
    retail = create(api, "Retail")
    for thread_id in ("c", "a", "b"):
        move(api, thread_id, retail["id"])
    assert listed(api)[0]["threadIds"] == ["c", "a", "b"]
    # Moving a chat in again puts it last, and marks the project as changed.
    move(api, "c", retail["id"])
    after = listed(api)[0]
    assert after["threadIds"] == ["a", "b", "c"]
    assert after["updatedAt"] > retail["updatedAt"]


def test_deleting_a_project_sends_its_chats_back_to_recent(api):
    retail = create(api, "Retail")
    move(api, "thread-1", retail["id"])
    api.delete(f"/api/projects/{retail['id']}")
    close = create(api, "Close")
    # The old link is gone: the chat can be filed again and appears only once.
    move(api, "thread-1", close["id"])
    assert [(p["name"], p["threadIds"]) for p in listed(api)] == [("Close", ["thread-1"])]


def test_users_see_and_change_only_their_own_projects(api):
    retail = create(api, "Retail")
    move(api, "thread-1", retail["id"])
    ben = {"X-Test-User": "ben"}
    assert listed(api, user="ben") == []
    assert api.patch(f"/api/projects/{retail['id']}", json={"name": "Mine"}, headers=ben).status_code == 404
    assert api.delete(f"/api/projects/{retail['id']}", headers=ben).status_code == 404
    assert move(api, "thread-9", retail["id"], user="ben").status_code == 404
    # Ben clearing "his" link for the same thread id does not touch Anna's.
    assert move(api, "thread-1", None, user="ben").status_code == 204
    assert listed(api)[0]["threadIds"] == ["thread-1"]
    assert listed(api)[0]["name"] == "Retail"
