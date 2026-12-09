"""The user's Microsoft 365 agents (Copilot agents), from Microsoft Work IQ.

Work IQ is an MCP server. workiq-proxy puts it behind our own sign-in: it takes a user's token for
its app registration and exchanges it for a Work IQ token. When the proxy runs on this API's app
registration (`m365_agents.scopes` empty), the user's token for this API is passed to it unchanged;
otherwise it is exchanged for `scopes` first (on-behalf-of). This module is an MCP client of the
proxy: one connection to `m365_agents.proxy_url` calls Work IQ's tool `list_agents`, whose answer
is JSON text such as `[{"agentId": "...", "name": "...", "provider": "..."}]`.

The list rarely changes and Work IQ is slow, so each user's list is kept for
`m365_agents.cache_seconds` in this process. A failure is not kept: the next request tries again.

What the web app gets when it fails (the details only in the log):

| What happened                                       | Answer |
|-----------------------------------------------------|--------|
| Entra wants the user to sign in again (Conditional  | 401 with the proxy's claims challenge, as         |
| Access, while the proxy exchanges the token)        | token_on_behalf_of in app/core/security.py does   |
| Work IQ's tool refuses (for example no licence)     | 502 with Work IQ's own message                    |
| Too slow                                            | 504                                               |
| Anything else (proxy refuses, network, odd answer)  | 502                                               |
"""

import asyncio
import json
import logging
import time
from typing import Any

import httpx2
from fastapi import HTTPException, status
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from mcp.types import TextContent
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from pydantic.alias_generators import to_camel

from app.core.config import settings
from app.core.security import CurrentUser, token_on_behalf_of
from app.schemas import M365Agent

logger = logging.getLogger(__name__)

# The longest part of an answer from the proxy or Work IQ that goes to the log.
LOGGED_CHARS = 500

# User id -> (when it expires, on time.monotonic(); that user's agents).
cache: dict[str, tuple[float, list[M365Agent]]] = {}


class WorkIQAgent(BaseModel):
    """One item of `list_agents`, as Work IQ writes it (camelCase). Other fields are ignored."""

    model_config = ConfigDict(alias_generator=to_camel, extra="ignore")

    agent_id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    provider: str | None = None
    description: str | None = None


async def list_agents(user: CurrentUser) -> list[M365Agent]:
    """The Microsoft 365 agents the user can chat with, by name."""
    config = settings.m365_agents
    if not config.proxy_url:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Microsoft 365 agents are not set up on this server.",
        )

    now = time.monotonic()
    kept = cache.get(user.id)
    if kept and kept[0] > now:
        return kept[1]

    token = await token_on_behalf_of(user, config.scopes) if config.scopes else user.access_token
    agents = parse_agents(await call_tool(token, "list_agents"))
    if config.cache_seconds:
        for expired in [key for key, (until, _) in cache.items() if until <= now]:
            del cache[expired]
        cache[user.id] = (now + config.cache_seconds, agents)
    return agents


def parse_agents(payload: Any) -> list[M365Agent]:
    """`list_agents`'s answer as our agents, by name. An item that does not fit is skipped and logged."""
    # A tool that declares an output schema sends a list as structured content {"result": [...]}.
    if isinstance(payload, dict) and isinstance(payload.get("result"), list):
        payload = payload["result"]
    if not isinstance(payload, list):
        logger.warning("Work IQ's list_agents answered with no list: %s", str(payload)[:LOGGED_CHARS])
        raise could_not_list()

    agents = []
    for item in payload:
        try:
            found = WorkIQAgent.model_validate(item)
        except ValidationError as exc:
            logger.warning("Skipped an agent of Work IQ's list_agents, %s: %s", str(item)[:LOGGED_CHARS], exc)
            continue
        agents.append(
            M365Agent(
                id=found.agent_id, name=found.name, provider=found.provider, description=found.description
            )
        )
    return sorted(agents, key=lambda agent: agent.name.casefold())


async def call_tool(token: str, name: str) -> Any:
    """Calls one Work IQ tool, without arguments, through the proxy as the user; returns its JSON."""
    config = settings.m365_agents
    # The MCP client says only that a call failed. The proxy's answer says why.
    refusals: list[httpx2.Response] = []

    async def remember_refusal(response: httpx2.Response) -> None:
        if response.status_code >= 400:
            await response.aread()  # small; for the log
            refusals.append(response)

    def make_http_client(
        headers: dict[str, str] | None = None,
        timeout: httpx2.Timeout | None = None,
        auth: httpx2.Auth | None = None,
        **_: Any,
    ) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(
            headers=headers,
            auth=auth,
            timeout=httpx2.Timeout(config.timeout_seconds),
            follow_redirects=False,  # a redirect from an API is usually a sign-in page
            event_hooks={"response": [remember_refusal]},
            transport=http_transport(),
        )

    transport = StreamableHttpTransport(config.proxy_url, auth=token, httpx_client_factory=make_http_client)
    try:
        # "legacy": Work IQ speaks the initialize handshake; no probing for a newer protocol first.
        async with asyncio.timeout(config.timeout_seconds), Client(transport, mode="legacy") as client:
            result = await client.call_tool(name, raise_on_error=False)
    except Exception as exc:
        raise failed(exc, refusals[-1] if refusals else None) from exc

    text = "\n".join(block.text for block in result.content if isinstance(block, TextContent))
    if result.is_error:
        logger.warning("Work IQ's %s refused: %s", name, text[:LOGGED_CHARS])
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Microsoft 365 refused: {text[:300]}" if text else "Microsoft 365 refused.",
        )
    if not text:
        return result.structured_content
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        logger.warning("Work IQ's %s answered with no JSON: %s", name, text[:LOGGED_CHARS])
        raise could_not_list() from None


def http_transport() -> httpx2.AsyncBaseTransport | None:
    """How the HTTP client reaches the proxy: None is the network. The tests answer instead."""
    return None


def failed(exc: Exception, refusal: httpx2.Response | None) -> HTTPException:
    """The answer for a call that did not get through; the reason goes to the log."""
    root: BaseException = exc
    while isinstance(root, BaseExceptionGroup) and root.exceptions:
        root = root.exceptions[0]

    if refusal is not None:
        logger.warning("workiq-proxy answered %s: %s", refusal.status_code, refusal.text[:LOGGED_CHARS])
        challenge = refusal.headers.get("www-authenticate", "")
        if refusal.status_code == status.HTTP_401_UNAUTHORIZED and "insufficient_claims" in challenge:
            # Conditional Access for Work IQ: only the web app can ask the user. It gets a new token
            # for this API with these claims and tries again (see README, on-behalf-of).
            return HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Sign in again to meet your organization's access policy.",
                headers={"WWW-Authenticate": challenge},
            )
        if refusal.status_code == status.HTTP_504_GATEWAY_TIMEOUT:
            return too_slow()
    else:
        logger.warning("Calling Work IQ through workiq-proxy failed: %r", root)

    if isinstance(root, TimeoutError | httpx2.TimeoutException):
        return too_slow()
    return could_not_list()


def too_slow() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_504_GATEWAY_TIMEOUT,
        detail="Microsoft 365 took too long to answer. Try again.",
    )


def could_not_list() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_502_BAD_GATEWAY,
        detail="Could not get your Microsoft 365 agents. Try again later.",
    )
