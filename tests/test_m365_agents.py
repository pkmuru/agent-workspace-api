"""Microsoft 365 agents (GET /api/m365-agents), with a fake workiq-proxy: nothing leaves the test.

The fake answers MCP's JSON-RPC as plain JSON, so the real MCP client of app/m365_agents.py runs.
"""

import asyncio
import json
from collections.abc import Iterator
from typing import Any

import httpx2
import pytest

from app import m365_agents
from app.core import security
from app.core.config import settings

AGENTS = [
    {"agentId": "a-2", "name": "travel helper", "provider": "Contoso"},
    {"agentId": "a-1", "name": "HR Assistant", "description": "Leave and benefits", "icon": "ignored"},
]

CHALLENGE = 'Bearer error="insufficient_claims", claims="eyJhY2Nlc3NfdG9rZW4iOnt9fQ=="'


def text_result(text: str, is_error: bool = False) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


class FakeProxy:
    """Stands in for workiq-proxy and Work IQ behind it, and records every request.

    `tool_result` is the result of every tool call; with `refusal` set, every request gets it.
    """

    def __init__(self) -> None:
        self.requests: list[httpx2.Request] = []
        self.tool_result: dict[str, Any] = text_result(json.dumps(AGENTS))
        self.refusal: httpx2.Response | None = None
        self.delay = 0.0

    async def handle(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        await asyncio.sleep(self.delay)
        if self.refusal is not None:
            return self.refusal
        if request.method != "POST":  # no stream for server messages
            return httpx2.Response(405)
        message = json.loads(request.content)
        if "id" not in message:  # a notification
            return httpx2.Response(202)
        if message["method"] == "initialize":
            result = {
                "protocolVersion": message["params"]["protocolVersion"],
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "Work IQ", "version": "1"},
            }
        elif message["method"] == "tools/call":
            result = self.tool_result
        else:
            result = {"tools": []}
        return httpx2.Response(
            200,
            json={"jsonrpc": "2.0", "id": message["id"], "result": result},
            headers={"mcp-session-id": "s-1"},
        )

    def tool_calls(self) -> list[dict[str, Any]]:
        messages = [json.loads(request.content) for request in self.requests if request.method == "POST"]
        return [message["params"] for message in messages if message.get("method") == "tools/call"]


@pytest.fixture
def proxy(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeProxy]:
    fake = FakeProxy()
    monkeypatch.setattr(m365_agents, "http_transport", lambda: httpx2.MockTransport(fake.handle))
    m365_agents.cache.clear()
    yield fake
    m365_agents.cache.clear()


def test_lists_the_users_agents_by_name(no_database, proxy):
    response = no_database.get("/api/m365-agents")
    assert response.status_code == 200
    assert response.json() == {
        "items": [
            {"id": "a-1", "name": "HR Assistant", "provider": None, "description": "Leave and benefits"},
            {"id": "a-2", "name": "travel helper", "provider": "Contoso", "description": None},
        ]
    }
    assert [call["name"] for call in proxy.tool_calls()] == ["list_agents"]
    # The proxy runs on this API's app registration: it gets the user's own token, unchanged.
    assert proxy.requests
    assert {request.headers["authorization"] for request in proxy.requests} == {"Bearer test-token"}
    assert {str(request.url) for request in proxy.requests} == {settings.m365_agents.proxy_url}


def test_with_scopes_the_proxy_gets_an_on_behalf_of_token(no_database, proxy, monkeypatch):
    """For a proxy on an app registration of its own (m365_agents.scopes set)."""
    asked: list[tuple[str, list[str]]] = []

    class FakeMsal:
        def acquire_token_on_behalf_of(self, user_assertion: str, scopes: list[str]) -> dict[str, str]:
            asked.append((user_assertion, scopes))
            return {"access_token": "proxy-token"}

    scopes = ["api://workiq-proxy/access_as_user"]
    monkeypatch.setattr(settings.m365_agents, "scopes", scopes)
    monkeypatch.setattr(security, "msal_app", FakeMsal)
    assert no_database.get("/api/m365-agents").status_code == 200
    assert asked == [("test-token", scopes)]
    assert {request.headers["authorization"] for request in proxy.requests} == {"Bearer proxy-token"}


def test_keeps_each_users_list_for_a_while(no_database, proxy, monkeypatch):
    no_database.get("/api/m365-agents")
    no_database.get("/api/m365-agents")
    assert len(proxy.tool_calls()) == 1
    no_database.get("/api/m365-agents", headers={"X-Test-User": "ben"})
    assert len(proxy.tool_calls()) == 2

    monkeypatch.setattr(settings.m365_agents, "cache_seconds", 0)
    m365_agents.cache.clear()
    no_database.get("/api/m365-agents")
    no_database.get("/api/m365-agents")
    assert len(proxy.tool_calls()) == 4


def test_skips_an_agent_it_cannot_read(no_database, proxy):
    proxy.tool_result = text_result(json.dumps([{"agentId": "a-1"}, {"agentId": "a-2", "name": "Travel"}]))
    assert no_database.get("/api/m365-agents").json()["items"] == [
        {"id": "a-2", "name": "Travel", "provider": None, "description": None}
    ]


def test_reads_the_list_from_structured_content_too(no_database, proxy):
    proxy.tool_result = {"content": [], "structuredContent": {"result": AGENTS[:1]}, "isError": False}
    assert [agent["id"] for agent in no_database.get("/api/m365-agents").json()["items"]] == ["a-2"]


def test_work_iqs_refusal_reaches_the_user_and_is_not_kept(no_database, proxy):
    proxy.tool_result = text_result("The user has no Microsoft 365 Copilot licence.", is_error=True)
    response = no_database.get("/api/m365-agents")
    assert response.status_code == 502
    assert response.json() == {
        "detail": "Microsoft 365 refused: The user has no Microsoft 365 Copilot licence."
    }

    proxy.tool_result = text_result(json.dumps(AGENTS))
    assert no_database.get("/api/m365-agents").status_code == 200


def test_conditional_access_goes_back_to_the_web_app_as_a_claims_challenge(no_database, proxy):
    proxy.refusal = httpx2.Response(
        401, json={"detail": "Sign in again"}, headers={"WWW-Authenticate": CHALLENGE}
    )
    response = no_database.get("/api/m365-agents")
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == CHALLENGE
    assert response.json() == {"detail": "Sign in again to meet your organization's access policy."}


@pytest.mark.parametrize(
    ("proxy_status", "expected"),
    [
        (401, 502),  # the proxy does not take this API's tokens: configuration, not the user
        (403, 502),
        (502, 502),  # the proxy could not exchange the token, or reach Work IQ
        (504, 504),
    ],
)
def test_a_refusing_proxy_is_a_502_or_504_without_details(no_database, proxy, proxy_status, expected):
    proxy.refusal = httpx2.Response(proxy_status, json={"detail": "AADSTS65001: consent missing"})
    response = no_database.get("/api/m365-agents")
    assert response.status_code == expected
    assert "AADSTS" not in response.text
    assert "www-authenticate" not in response.headers


@pytest.mark.parametrize("answer", ["You have no agents.", json.dumps({"agents": AGENTS})])
def test_an_answer_that_is_not_a_list_is_a_502(no_database, proxy, answer):
    proxy.tool_result = text_result(answer)
    response = no_database.get("/api/m365-agents")
    assert response.status_code == 502
    assert response.json() == {"detail": "Could not get your Microsoft 365 agents. Try again later."}


def test_too_slow_is_a_504(no_database, proxy, monkeypatch):
    monkeypatch.setattr(settings.m365_agents, "timeout_seconds", 0.2)
    proxy.delay = 2
    response = no_database.get("/api/m365-agents")
    assert response.status_code == 504
    assert response.json() == {"detail": "Microsoft 365 took too long to answer. Try again."}


def test_not_set_up_is_a_503(no_database, proxy, monkeypatch):
    monkeypatch.setattr(settings.m365_agents, "proxy_url", "")
    response = no_database.get("/api/m365-agents")
    assert response.status_code == 503
    assert proxy.requests == []


def test_requires_sign_in(anonymous, proxy):
    assert anonymous.get("/api/m365-agents").status_code == 401
    assert proxy.requests == []
