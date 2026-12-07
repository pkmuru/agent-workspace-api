"""Files made for a user (/api/files), against a real PostgreSQL (the `api` fixture, see conftest.py).

What a deck looks like inside is tests/test_presentation.py; this is making, keeping and
downloading it. The bytes go to `blobs`, the in-memory stand-in for the Azure blob container.
"""

import json
from io import BytesIO
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pytest
from azure.core.exceptions import AzureError, ClientAuthenticationError, ServiceRequestError
from fastapi.testclient import TestClient
from pptx import Presentation
from sqlalchemy import URL, create_engine, text

from app.api.deps import get_file_store
from app.api.routes.files import clean_name
from app.core import storage
from app.main import app
from tests.conftest import MemoryContainer

PPTX = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
EXAMPLE = Path(__file__).parent / "data" / "presentation.example.json"
EXAMPLE_WORKBOOK = Path(__file__).parent / "data" / "workbook.example.json"


def spec(**changes: Any) -> dict[str, Any]:
    return json.loads(EXAMPLE.read_text()) | changes


def create(api: TestClient, user: str = "anna", **changes: Any):
    return api.post("/api/files/presentations", json=spec(**changes), headers={"X-Test-User": user})


def run_sql(schema_url: URL, statement: str, **params: str) -> int:
    engine = create_engine(schema_url)
    try:
        with engine.begin() as connection:
            return connection.execute(text(statement), params).rowcount
    finally:
        engine.dispose()


def test_requires_a_token(anonymous):
    assert anonymous.get("/api/files/0b6f2c1e-8d4a-4f7e-9c3b-2a1d5e6f7a8b").status_code == 401
    assert anonymous.post("/api/files/presentations", json=spec()).status_code == 401


def test_create_then_download(api, blobs: MemoryContainer):
    response = create(api)
    assert response.status_code == 201, response.text
    created = response.json()
    file_id, size = created["ui"]["id"], created["ui"]["size"]
    assert created == {
        "file": {"name": "Q3 review.pptx", "size": size, "summary": "7 slides"},
        "warnings": [],
        "ui": {
            "type": "file",
            "id": file_id,
            "name": "Q3 review.pptx",
            "mime": PPTX,
            "size": size,
            "summary": "7 slides",
        },
    }

    # The bytes are a blob named after the file's id; the database has the rest.
    assert list(blobs.blobs) == [file_id]
    content, content_type = blobs.blobs[file_id]
    assert (len(content), content_type) == (size, PPTX)

    download = api.get(f"/api/files/{file_id}")
    assert download.status_code == 200
    assert download.content == content
    deck = Presentation(BytesIO(download.content))
    assert (len(deck.slides), deck.core_properties.author) == (7, "Anna")  # the caller's name
    assert download.headers["content-type"] == PPTX
    assert download.headers["content-disposition"] == (
        "attachment; filename=\"Q3 review.pptx\"; filename*=UTF-8''Q3%20review.pptx"
    )
    assert download.headers["x-content-type-options"] == "nosniff"
    assert download.headers["cache-control"] == "private, no-store"


def test_create_a_workbook_then_download(api, blobs: MemoryContainer):
    workbook = json.loads(EXAMPLE_WORKBOOK.read_text())
    response = api.post("/api/files/workbooks", json=workbook, headers={"X-Test-User": "anna"})
    assert response.status_code == 201, response.text
    created = response.json()
    assert created["file"] | {"size": 0} == {"name": "Q3 NNM.xlsx", "size": 0, "summary": "2 sheets, 5 rows"}
    assert (created["ui"]["mime"], created["warnings"]) == (XLSX, [])

    download = api.get(f"/api/files/{created['ui']['id']}")
    assert download.status_code == 200
    assert download.content == blobs.blobs[created["ui"]["id"]][0]
    assert download.content.startswith(b"PK")  # a zip, as every Office file
    assert download.headers["content-type"] == XLSX

    workbook["sheets"][0]["rows"][0][2] = "1,250"
    response = api.post("/api/files/workbooks", json=workbook)
    assert response.status_code == 422
    assert "is not a number" in response.json()["detail"][0]["msg"]


def test_only_the_owner_downloads(api):
    file_id = create(api, user="anna").json()["ui"]["id"]
    assert api.get(f"/api/files/{file_id}", headers={"X-Test-User": "ben"}).status_code == 404
    assert api.get("/api/files/0b6f2c1e-8d4a-4f7e-9c3b-2a1d5e6f7a8b").status_code == 404
    assert api.get("/api/files/not-a-file-id").status_code == 422


def test_an_expired_file_is_gone_and_removed_with_the_next_one(api, schema_url: URL, blobs: MemoryContainer):
    old = create(api).json()["ui"]["id"]
    create(api, user="ben")
    run_sql(
        schema_url,
        "UPDATE generated_files SET expires_at = now() - interval '1 minute' WHERE id = :id",
        id=old,
    )
    assert api.get(f"/api/files/{old}").status_code == 404

    newer = create(api).json()["ui"]["id"]  # anna's next file clears her expired one, nobody else's
    assert old not in blobs.blobs
    assert newer in blobs.blobs
    assert len(blobs.blobs) == 2  # anna's newer one and ben's
    assert run_sql(schema_url, "DELETE FROM generated_files WHERE owner = 'anna'") == 1
    assert run_sql(schema_url, "DELETE FROM generated_files WHERE owner = 'ben'") == 1


def test_a_spec_that_does_not_fit_says_what_to_change(api, schema_url: URL, blobs: MemoryContainer):
    response = create(api, slides=[{"layout": "bullets", "title": "No points"}])
    assert response.status_code == 422
    [problem] = response.json()["detail"]
    assert problem["loc"] == ["body", "slides", 0]
    assert "a bullets slide needs bullets" in problem["msg"]
    assert run_sql(schema_url, "DELETE FROM generated_files") == 0
    assert blobs.blobs == {}


@pytest.mark.parametrize(
    "failure",
    [
        ServiceRequestError("Cannot connect to host"),
        ClientAuthenticationError("Server failed to authenticate"),
    ],
)
def test_storage_errors_are_503_and_keep_nothing(
    api, schema_url: URL, blobs: MemoryContainer, failure: AzureError
):
    file_id = create(api).json()["ui"]["id"]
    blobs.failure = failure

    response = create(api)
    assert response.status_code == 503
    assert response.json() == {"detail": "The file store is not available. Try again later."}
    assert run_sql(schema_url, "SELECT 1 FROM generated_files") == 1  # the row went with the blob

    assert api.get(f"/api/files/{file_id}").status_code == 503


def test_a_file_whose_blob_is_gone_is_not_found(api, blobs: MemoryContainer):
    file_id = create(api).json()["ui"]["id"]
    blobs.blobs.clear()
    assert api.get(f"/api/files/{file_id}").status_code == 404


def test_without_a_storage_account_the_file_routes_answer_503(api, monkeypatch):
    del app.dependency_overrides[get_file_store]
    monkeypatch.setattr(storage, "file_store", None)
    for response in (create(api), api.get("/api/files/0b6f2c1e-8d4a-4f7e-9c3b-2a1d5e6f7a8b")):
        assert response.status_code == 503
        assert response.json() == {"detail": "File storage is not configured on this server."}


def test_names_are_cleaned_and_get_their_extension(api):
    assert create(api, file_name="../reports\\Q3: plan?.pptx").json()["ui"]["name"] == "Q3_ plan_.pptx"
    assert create(api, file_name=None, title="Budget 2027").json()["ui"]["name"] == "Budget 2027.pptx"

    file_id = create(api, file_name="Prüfung 2026").json()["ui"]["id"]
    download = api.get(f"/api/files/{file_id}")
    assert download.headers["content-disposition"] == (
        f"attachment; filename=\"Pr_fung 2026.pptx\"; filename*=UTF-8''{quote('Prüfung 2026.pptx', safe='')}"
    )


def test_clean_name():
    assert clean_name("deck.PPTX", ".pptx") == "deck.pptx"
    assert clean_name("  ...  ", ".pptx") == "presentation.pptx"
    assert clean_name("line\nbreak\ttab", ".docx") == "line_break_tab.docx"
    assert clean_name("a" * 300, ".xlsx") == "a" * 195 + ".xlsx"
