"""Files made for a user: PowerPoint decks and Excel workbooks an agent asked for.

The catalog tools documents_create_presentation and documents_create_workbook (served by the MCP
server) call these routes as the user, with an on-behalf-of token for this API, so the file is
that user's. Its answer carries the file card the web app shows; the web app downloads the
file with the user's own token, and nobody else can.

The database keeps each file's owner, name and expiry; Azure Blob Storage keeps its bytes
(app/core/storage.py). A storage error is a 503 that says to try again; the details are logged.

- POST /api/files/presentations  a deck spec (app/presentation.py): makes the .pptx and keeps it.
- POST /api/files/workbooks      a workbook spec (app/workbook.py): makes the .xlsx and keeps it.
- GET  /api/files/{id}           the file, as a download.
"""

import logging
import re
import unicodedata
from datetime import timedelta
from urllib.parse import quote
from uuid import UUID

from azure.core.exceptions import AzureError
from fastapi import APIRouter, HTTPException, Response, status
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import Row, delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUserDep, FileStoreDep, SessionDep
from app.api.helpers import invalid, problem
from app.core.config import settings
from app.core.security import CurrentUser
from app.core.storage import FileStore
from app.models import GeneratedFile
from app.presentation import PPTX, Deck, TemplateError, build_presentation
from app.schemas import CreatedFile, FileCard, FileFacts
from app.workbook import XLSX, Workbook, build_workbook

logger = logging.getLogger(__name__)

router = APIRouter(tags=["files"])

# The Office files the API makes, with the extension each downloads under.
OFFICE_TYPES = {PPTX: ".pptx", XLSX: ".xlsx"}
DEFAULT_NAMES = {".pptx": "presentation", ".xlsx": "workbook"}

MAX_NAME = 200
# Not allowed in a Windows file name; a path separator would also let a name name a folder.
UNSAFE = re.compile(r'[<>:"/\\|?*]')


def clean_name(name: str, extension: str) -> str:
    """A name that is safe to download under: no folder, no characters that Windows refuses,
    no control characters, and the type's extension."""
    name = re.split(r"[/\\]", name)[-1]
    name = "".join("_" if unicodedata.category(c).startswith("C") else c for c in name)
    name = UNSAFE.sub("_", name).strip(" .")
    if name.lower().endswith(extension):
        name = name[: -len(extension)].rstrip(" .")
    name = (name or DEFAULT_NAMES[extension])[: MAX_NAME - len(extension)].rstrip(" .")
    return f"{name}{extension}"


def content_disposition(name: str) -> str:
    """`attachment` with the name twice: in plain ASCII for old clients, and in UTF-8 (RFC 6266)."""
    ascii_name = "".join(c if c.isascii() and c.isprintable() and c not in '"\\' else "_" for c in name)
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(name, safe='')}"


def storage_unavailable(action: str, exc: AzureError) -> HTTPException:
    """503 for a storage error (the account cannot be reached, a missing container, no access),
    logged with Azure's details, which the caller does not get."""
    logger.error("Could not %s a file in Azure Blob Storage: %s", action, exc)
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="The file store is not available. Try again later.",
    )


def _count(number: int, thing: str) -> str:
    return f"{number} {thing}" if number == 1 else f"{number} {thing}s"


async def _keep(
    session: AsyncSession, store: FileStore, user: CurrentUser, name: str, mime: str, content: bytes
) -> Row:
    """Keeps a file for the user for files.retention_days: its row (id, name, mime, size)."""
    # The user's expired files go first, in the same transaction.
    expired = await session.scalars(
        delete(GeneratedFile)
        .where(GeneratedFile.owner == user.id, GeneratedFile.expires_at <= func.now())
        .returning(GeneratedFile.id)
    )
    expired_ids = list(expired)
    stored = await session.execute(
        insert(GeneratedFile)
        .values(
            owner=user.id,
            name=clean_name(name, OFFICE_TYPES[mime]),
            mime=mime,
            size=len(content),
            expires_at=func.now() + timedelta(days=settings.files.retention_days),
        )
        .returning(GeneratedFile.id, GeneratedFile.name, GeneratedFile.mime, GeneratedFile.size)
    )
    row = stored.one()
    # The bytes before the commit: when they cannot be stored, the row is rolled back too.
    try:
        await store.put(str(row.id), content, mime)
    except AzureError as exc:
        raise storage_unavailable("store", exc) from exc
    await session.commit()

    # The expired files' bytes last: a failure leaves only bytes nobody can reach (see README).
    for file_id in expired_ids:
        try:
            await store.delete(str(file_id))
        except AzureError:
            logger.warning("Could not delete the blob of expired file %s", file_id, exc_info=True)
    return row


def _created(row: Row, summary: str, warnings: list[str]) -> CreatedFile:
    return CreatedFile(
        file=FileFacts(name=row.name, size=row.size, summary=summary),
        warnings=warnings,
        ui=FileCard(id=row.id, name=row.name, mime=row.mime, size=row.size, summary=summary),
    )


@router.post("/files/presentations", status_code=status.HTTP_201_CREATED)
async def create_presentation(
    deck: Deck, user: CurrentUserDep, session: SessionDep, store: FileStoreDep
) -> CreatedFile:
    """Makes a PowerPoint deck from a deck spec and keeps it for the caller for
    files.retention_days. 422 says what in the spec to change. The answer is what the agent
    gets: the file, what was changed to make the slides fit, and `ui`, the card the chat shows."""
    try:
        # python-pptx works for a while without awaiting: off the event loop.
        built = await run_in_threadpool(build_presentation, deck, user.name)
    except TemplateError as exc:
        raise invalid([problem("slides", str(exc))]) from exc
    row = await _keep(session, store, user, deck.file_name or deck.title, PPTX, built.content)
    return _created(row, _count(built.slides, "slide"), built.warnings)


@router.post("/files/workbooks", status_code=status.HTTP_201_CREATED)
async def create_workbook(
    workbook: Workbook, user: CurrentUserDep, session: SessionDep, store: FileStoreDep
) -> CreatedFile:
    """Makes an Excel workbook from a workbook spec and keeps it for the caller for
    files.retention_days. 422 says what in the spec to change. The answer is what the agent
    gets: the file, what was changed (a sheet's name Excel refuses), and `ui`, the card."""
    built = await run_in_threadpool(build_workbook, workbook, user.name)
    row = await _keep(session, store, user, workbook.file_name or workbook.title, XLSX, built.content)
    summary = f"{_count(built.sheets, 'sheet')}, {_count(built.rows, 'row')}"
    return _created(row, summary, built.warnings)


@router.get(
    "/files/{file_id}",
    response_class=Response,
    responses={200: {"content": {mime: {} for mime in OFFICE_TYPES}, "description": "The file."}},
)
async def download_file(
    file_id: UUID, user: CurrentUserDep, session: SessionDep, store: FileStoreDep
) -> Response:
    """The caller's file. 404 when it is someone else's, has expired, or never existed: the
    answer does not say which."""
    row = (
        await session.execute(
            select(GeneratedFile.name, GeneratedFile.mime).where(
                GeneratedFile.id == file_id,
                GeneratedFile.owner == user.id,
                GeneratedFile.expires_at > func.now(),
            )
        )
    ).one_or_none()
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="File not found.")
    try:
        content = await store.get(str(file_id))
    except AzureError as exc:
        raise storage_unavailable("read", exc) from exc
    if content is None:  # the row without its bytes: as good as gone
        logger.error("File %s has no blob in container %s", file_id, settings.files.container)
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="File not found.")
    return Response(
        content=content,
        media_type=row.mime,
        headers={
            "Content-Disposition": content_disposition(row.name),
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, no-store",
        },
    )
