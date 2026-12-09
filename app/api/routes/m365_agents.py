"""Microsoft 365 agents for the web app's Agents page (app/m365_agents.py does the work)."""

from fastapi import APIRouter

from app import m365_agents
from app.api.deps import CurrentUserDep
from app.schemas import M365AgentList

router = APIRouter(tags=["m365-agents"])


@router.get("/m365-agents")
async def list_m365_agents(user: CurrentUserDep) -> M365AgentList:
    """The Microsoft 365 (Copilot) agents the signed-in user can chat with, from Work IQ."""
    return M365AgentList(items=await m365_agents.list_agents(user))
