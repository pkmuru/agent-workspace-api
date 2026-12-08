"""Azure Blob Storage: where the files made for users are kept (app/api/routes/files.py).

The database keeps each file's owner, name and expiry (generated_files); the blob container
`files.container` keeps its bytes, under the file's id. Only this API reads and writes them: the
web app downloads through GET /api/files/{id}, which checks the owner first.

One client for the app, as Microsoft advises (it holds the connection pool), made from
AZURE_STORAGE_CONNECTION_STRING (app/core/config.py) and closed on shutdown. Without that
variable the API still starts; only the file routes answer 503.
"""

from contextlib import suppress

from azure.core.exceptions import ResourceNotFoundError
from azure.storage.blob import ContentSettings
from azure.storage.blob.aio import BlobServiceClient, ContainerClient, ExponentialRetry

from app.core.config import credentials, settings

# A person (or an agent's tool, which gives up after 30 s) waits for the answer, so few retries
# and short pauses, as Microsoft advises for interactive apps. The SDK's own default waits 15, 18
# and 24 s between attempts, each of which may take 20 s to connect. Worst case here: three
# attempts of 5 s to connect, about 1 and 3 s apart.
RETRY = ExponentialRetry(initial_backoff=1, increment_base=2, retry_total=2, random_jitter_range=1)
CONNECTION_TIMEOUT_SECONDS = 5
READ_TIMEOUT_SECONDS = 20


class FileStore:
    """The bytes of the files, by name, in one blob container."""

    def __init__(self, container: ContainerClient):
        self._container = container

    async def put(self, name: str, content: bytes, mime: str) -> None:
        """Stores a new blob; an existing one of that name is an error, never overwritten."""
        await self._container.upload_blob(
            name, content, overwrite=False, content_settings=ContentSettings(content_type=mime)
        )

    async def get(self, name: str) -> bytes | None:
        """The blob's bytes; None when there is no such blob."""
        try:
            downloader = await self._container.download_blob(name)
        except ResourceNotFoundError:
            return None
        return await downloader.readall()

    async def delete(self, name: str) -> None:
        """Deletes the blob; one that is gone already is fine."""
        with suppress(ResourceNotFoundError):
            await self._container.delete_blob(name)


def _connect() -> tuple[BlobServiceClient | None, FileStore | None]:
    """The app's client, or none without a connection string. A malformed connection string
    stops the start, with a message that says so."""
    if credentials.azure_storage_connection_string is None:
        return None, None
    service = BlobServiceClient.from_connection_string(
        credentials.azure_storage_connection_string.get_secret_value(),
        retry_policy=RETRY,
        connection_timeout=CONNECTION_TIMEOUT_SECONDS,
        read_timeout=READ_TIMEOUT_SECONDS,
    )
    return service, FileStore(service.get_container_client(settings.files.container))


# Connecting is lazy: nothing is sent to Azure until the first file is stored or read.
_service, file_store = _connect()


async def close() -> None:
    """On shutdown: close the client's connections."""
    if _service is not None:
        await _service.close()
