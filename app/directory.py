"""Fake people directory, so the API runs without Microsoft Graph.

Replace `search_people` with a call to Graph (/users or /me/people); only the shape of a
person (app/schemas.py: Person) matters to the web app.
"""

from __future__ import annotations

from typing import Any

PEOPLE: list[dict[str, Any]] = [
    {
        "id": "p-001",
        "displayName": "Anna Keller",
        "email": "anna.keller@example.com",
        "jobTitle": "Finance Business Partner",
        "department": "Group Finance",
        "officeLocation": "Zurich",
        "phone": "+41 44 000 1001",
    },
    {
        "id": "p-002",
        "displayName": "Anna Morales",
        "email": "anna.morales@example.com",
        "jobTitle": "Product Owner",
        "department": "Digital Channels",
        "officeLocation": "London",
        "phone": "+44 20 0000 1002",
    },
    {
        "id": "p-003",
        "displayName": "Ben Okafor",
        "email": "ben.okafor@example.com",
        "jobTitle": "Engineering Manager",
        "department": "Platform Engineering",
        "officeLocation": "London",
        "phone": "+44 20 0000 1003",
    },
    {
        "id": "p-004",
        "displayName": "Chloe Dubois",
        "email": "chloe.dubois@example.com",
        "jobTitle": "Risk Analyst",
        "department": "Operational Risk",
        "officeLocation": "Geneva",
        "phone": "+41 22 000 1004",
    },
    {
        "id": "p-005",
        "displayName": "David Chen",
        "email": "david.chen@example.com",
        "jobTitle": "Data Scientist",
        "department": "AI Enablement",
        "officeLocation": "Singapore",
        "phone": "+65 6000 1005",
    },
    {
        "id": "p-006",
        "displayName": "Elena Rossi",
        "email": "elena.rossi@example.com",
        "jobTitle": "Head of Compliance",
        "department": "Compliance",
        "officeLocation": "Zurich",
        "phone": "+41 44 000 1006",
    },
    {
        "id": "p-007",
        "displayName": "Farah Haddad",
        "email": "farah.haddad@example.com",
        "jobTitle": "UX Designer",
        "department": "Digital Channels",
        "officeLocation": "New York",
        "phone": "+1 212 000 1007",
    },
    {
        "id": "p-008",
        "displayName": "George Miller",
        "email": "george.miller@example.com",
        "jobTitle": "Relationship Manager",
        "department": "Wealth Management",
        "officeLocation": "New York",
        "phone": "+1 212 000 1008",
    },
    {
        "id": "p-009",
        "displayName": "Hana Sato",
        "email": "hana.sato@example.com",
        "jobTitle": "Program Manager",
        "department": "Transformation Office",
        "officeLocation": "Tokyo",
        "phone": "+81 3 0000 1009",
    },
    {
        "id": "p-010",
        "displayName": "Ivan Petrov",
        "email": "ivan.petrov@example.com",
        "jobTitle": "Security Architect",
        "department": "Information Security",
        "officeLocation": "Zurich",
        "phone": "+41 44 000 1010",
    },
]


def search_people(query: str, limit: int = 8) -> list[dict[str, Any]]:
    """Case-insensitive match on name, email, title, department and office."""
    terms = query.lower().split()
    if not terms:
        return PEOPLE[:limit]

    def haystack(person: dict[str, Any]) -> str:
        fields = ("displayName", "email", "jobTitle", "department", "officeLocation")
        return " ".join(str(person[field]) for field in fields).lower()

    return [person for person in PEOPLE if all(term in haystack(person) for term in terms)][:limit]
