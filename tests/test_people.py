"""People search (no database involved)."""

from __future__ import annotations


def test_finds_people_by_any_of_their_fields(no_database):
    response = no_database.get("/api/people", params={"q": "anna"})
    assert response.status_code == 200
    people = response.json()["items"]
    assert [p["displayName"] for p in people] == ["Anna Keller", "Anna Morales"]
    assert people[0] == {
        "id": "p-001",
        "displayName": "Anna Keller",
        "email": "anna.keller@example.com",
        "jobTitle": "Finance Business Partner",
        "department": "Group Finance",
        "officeLocation": "Zurich",
        "phone": "+41 44 000 1001",
    }
    # Every word must match, in any field.
    both = no_database.get("/api/people", params={"q": "zurich compliance"}).json()["items"]
    assert [p["displayName"] for p in both] == ["Elena Rossi"]
    assert no_database.get("/api/people", params={"q": "nobody"}).json() == {"items": []}


def test_limits_the_result(no_database):
    assert len(no_database.get("/api/people").json()["items"]) == 8
    assert len(no_database.get("/api/people", params={"limit": 3}).json()["items"]) == 3
    assert no_database.get("/api/people", params={"limit": 26}).status_code == 422
    assert no_database.get("/api/people", params={"q": "x" * 101}).status_code == 422


def test_requires_a_token(anonymous):
    assert anonymous.get("/api/people").status_code == 401
