"""Live HTTP schema parity and 93/93 handler completeness proof across all 9 mock servers."""

from __future__ import annotations

import httpx

from tweval import contract
from tweval.mock.app import MockHost, discover_handlers

_MCP_HEADERS = {
    "Content-Type": "application/json",
    "Accept": "application/json, text/event-stream",
}


def test_all_ninety_three_official_tools_have_implemented_handlers():
    discovered = discover_handlers()
    expected_servers = [s.key for s in contract.servers()]
    assert sorted(discovered.keys()) == sorted(expected_servers)

    total = 0
    for server in contract.servers():
        official_names = {tool["name"] for tool in contract.tools(server.key)}
        handler_names = set(discovered[server.key].keys())
        missing = sorted(official_names - handler_names)
        extra = sorted(handler_names - official_names)
        assert missing == [], f"{server.key} missing handlers: {missing}"
        assert extra == [], f"{server.key} unknown handlers: {extra}"
        total += len(handler_names)
    assert total == 93


def test_live_http_endpoints_match_contract_verbatim_with_tool_only_capabilities():
    with MockHost() as host, httpx.Client(timeout=10.0) as client:
        total = 0
        for server in contract.servers():
            url = host.mcp_url(server.key)
            init = client.post(
                url,
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-06-18",
                        "capabilities": {},
                        "clientInfo": {"name": "parity-check", "version": "1.0"},
                    },
                },
                headers=_MCP_HEADERS,
            )
            init.raise_for_status()
            caps = init.json()["result"]["capabilities"]
            assert caps.get("resources") is None, f"{server.key} advertised resources"
            assert caps.get("prompts") is None, f"{server.key} advertised prompts"

            listed_resp = client.post(
                url,
                json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
                headers=_MCP_HEADERS,
            )
            listed_resp.raise_for_status()
            listed = listed_resp.json()["result"]["tools"]
            diffs = contract.diff_tools(contract.served_tools(server.key), listed)
            assert diffs == [], f"{server.key} drift: {diffs}"
            total += len(listed)
        assert total == 93
