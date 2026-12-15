"""The signed-in user, from their access token.

The web app can show it, and the MCP server serves it as the catalog tool user_profile
(sql/seed_catalog_user_profile.sql): it calls this route with the user's token, exchanged
on-behalf-of, so the answer is always the agent's own user.
"""

from fastapi import APIRouter

from app.api.deps import CurrentUserDep
from app.schemas import UserProfile

router = APIRouter(tags=["me"])


@router.get("/me")
def get_me(user: CurrentUserDep) -> UserProfile:
    return UserProfile(oid=user.id, name=user.name or None, upn=user.upn, email=user.email, gpn=user.gpn)
