"""People search for the web app's people picker."""

from typing import Annotated

from fastapi import APIRouter, Query

from app import directory
from app.schemas import PersonList

router = APIRouter(tags=["people"])


@router.get("/people")
async def search_people(
    q: Annotated[
        str, Query(max_length=100, description="Words to find in name, email, title, department or office")
    ] = "",
    limit: Annotated[int, Query(ge=1, le=25)] = 8,
) -> PersonList:
    return PersonList(items=directory.search_people(q, limit))
