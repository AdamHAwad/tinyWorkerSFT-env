"""Independent fixtures. All endpoints are intercepted or loopback."""

import json
from urllib.parse import parse_qs

import httpx
from starlette.applications import Starlette
from starlette.routing import Route

from tweval import contract
from workbench import sample
from workbench.google import URLS
from workbench.oauth import TOKEN_URL

MODEL = {"provider": "lab-local", "id": "experiments/student-ft-v2"}
CLIENT = {
    "installed": {"client_id": "fixture.invalid", "client_secret": "test-only-client-placeholder"}
}
STATE = "opaque:approval-state-for-test-only"
TOKEN = "not-a-google-token"


def models_config(origin):
    return {
        "providers": {
            MODEL["provider"]: {
                "baseUrl": origin + "/v1",
                "api": "openai-completions",
                "apiKey": "ignored-test-value",
                "headers": {"X-Fixture": "private-provider-header"},
                "models": [
                    {"id": MODEL["id"], "maxTokens": 2048, "contextWindow": 32768},
                    {"id": "teacher/other-variant"},
                ],
            }
        }
    }


def provider(calls):
    async def reply(request):
        payload = await request.json()
        calls.append(payload)
        return sample.complete(payload)

    return Starlette(routes=[Route("/v1/chat/completions", reply, methods=["POST"])])


def form():
    field = {
        "type": "string",
        "title": "Approve this test operation?",
        "enum": ["ALLOW_ONCE", "ALLOW_TOOL_ALWAYS", "DENY_ONCE"],
    }
    return {
        "resultType": "input_required",
        "requestState": STATE,
        "inputRequests": {
            "approval_choice": {
                "method": "elicitation/create",
                "params": {
                    "mode": "form",
                    "message": "Fixture only. Review this request.",
                    "requestedSchema": {
                        "type": "object",
                        "required": ["approval_choice"],
                        "properties": {"approval_choice": field},
                    },
                },
            },
        },
    }


class GoogleFixture:
    def __init__(self):
        self.exchanges = []
        self.calls = []
        self.listings = []
        self.error = None

    def __call__(self, request):
        if str(request.url) == TOKEN_URL:
            self.exchanges.append(parse_qs(request.content.decode()))
            return httpx.Response(
                200,
                json={
                    "token_type": "Bearer",
                    "access_token": TOKEN,
                    "scope": "https://www.googleapis.com/auth/tasks.readonly",
                    "expires_in": 3600,
                },
            )
        assert str(request.url) == URLS["tasks"]
        data = json.loads(request.content)
        params = data["params"]
        assert request.headers["MCP-Protocol-Version"] == "2026-07-28"
        assert request.headers["Mcp-Method"] == data["method"]
        if self.error:
            return httpx.Response(self.error, text="NEVER DISCLOSE UPSTREAM CONTENT")
        if data["method"] == "tools/list":
            assert "authorization" not in request.headers
            assert "Mcp-Name" not in request.headers
            self.listings.append(params)
            result = {"tools": contract.tools("tasks")}
        else:
            assert data["method"] == "tools/call"
            assert request.headers["Mcp-Name"] == params["name"]
            assert request.headers["authorization"] == "Bearer " + TOKEN
            self.calls.append(params)
            if params["name"] == "list_task_lists":
                result = {"content": [{"type": "text", "text": "PRIVATE LIST CONTENT"}]}
            elif "requestState" not in params:
                result = form()
            else:
                choice = params["inputResponses"]["approval_choice"]["content"]["approval_choice"]
                result = {
                    "resultType": "complete",
                    "isError": choice != "ALLOW_ONCE",
                    "content": [
                        {
                            "type": "text",
                            "text": json.dumps({"tasks": [{"title": "Sort the glass tiles"}]}),
                        }
                    ],
                }
        body = {"jsonrpc": "2.0", "id": data["id"], "result": result}
        if self.calls:
            return httpx.Response(
                200,
                headers={"Content-Type": "text/event-stream"},
                text=": ping\r\n\r\nevent: message\r\ndata: " + json.dumps(body) + "\r\n\r\n",
            )
        return httpx.Response(200, json=body)
