"""Small helpers that more than one route file uses: error answers, and the version of a feed."""

import hashlib
import json
from typing import Any

from fastapi import HTTPException, Response, status


def not_found(label: str) -> HTTPException:
    """404 with "<label> not found."."""
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"{label} not found.")


def problem(field: str, message: str) -> dict[str, str]:
    """One problem for invalid(): which field, and what is wrong with it."""
    return {"field": field, "message": message}


def invalid(problems: list[dict[str, str]]) -> HTTPException:
    """422 with every problem: `{"detail": [{"field": ..., "message": ...}, ...]}`."""
    return HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=problems)


def feed_version(content: Any, response: Response, if_none_match: str | None) -> str:
    """The version of a feed that a service polls (the published catalog, the published skills).

    The version is a hash of the content: it changes whenever the content does, and stays the
    same while nothing changed. It is also sent as the ETag header. When the caller already has
    this version (it sent the ETag back as `If-None-Match`), this raises 304 Not Modified, an
    answer without a body, so the caller knows it can keep what it has.
    """
    canonical = json.dumps(content, sort_keys=True, separators=(",", ":")).encode()
    version = hashlib.sha256(canonical).hexdigest()[:20]
    etag = f'"{version}"'

    if if_none_match is not None:
        # A list of ETags, maybe weak (W/"..."); "*" matches any.
        sent = set()
        for tag in if_none_match.split(","):
            sent.add(tag.strip().removeprefix("W/"))
        if etag in sent or "*" in sent:
            # FastAPI answers an HTTPException with status 304 without a body.
            raise HTTPException(status_code=status.HTTP_304_NOT_MODIFIED, headers={"ETag": etag})

    response.headers["ETag"] = etag
    return version
