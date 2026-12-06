"""Tests for the unified single-process Streamable HTTP mock host and episode isolation."""

from __future__ import annotations

import httpx

from tweval import contract
from tweval.mock.app import EpisodeStore, MockHost
from tweval.state import WorkspaceState

_MCP_HEADERS = {
    "Content-Type": "application/json",
    "Accept": "application/json, text/event-stream",
}


def _mcp_rpc(
    client: httpx.Client,
    url: str,
    method: str,
    params: dict | None = None,
    *,
    bearer: str | None = None,
) -> dict:
    headers = dict(_MCP_HEADERS)
    if bearer is not None:
        headers["Authorization"] = f"Bearer {bearer}"
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}
    resp = client.post(url, json=body, headers=headers)
    resp.raise_for_status()
    return resp.json()


def test_http_mock_host_mounts_all_nine_servers_with_zero_contract_diffs():
    with MockHost(handlers_by_server={}) as host, httpx.Client(timeout=10.0) as client:
        health = client.get(f"{host.base_url}/_health").json()
        assert health["status"] == "ok"
        assert len(health["servers"]) == 9

        total = 0
        for server in contract.servers():
            url = host.mcp_url(server.key)
            init = _mcp_rpc(
                client,
                url,
                "initialize",
                {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "test", "version": "1.0"},
                },
            )
            caps = init["result"]["capabilities"]
            assert caps.get("resources") is None
            assert caps.get("prompts") is None

            listed = _mcp_rpc(client, url, "tools/list")["result"]["tools"]
            diffs = contract.diff_tools(contract.served_tools(server.key), listed)
            assert diffs == [], f"{server.key} drift: {diffs}"
            total += len(listed)
        assert total == 93


def test_bearer_episodes_are_strictly_isolated_and_snapshotted():
    def _factory(persona: str) -> WorkspaceState:
        return WorkspaceState.empty(
            persona=persona,
            name=f"User {persona}",
            email=f"{persona}@example.com",
            world_seed=f"seed-{persona}",
        )

    def _get_profile(world: WorkspaceState, args: dict) -> dict:
        me = world.self_person()
        return {"name": me.name, "emailAddress": me.email}

    store = EpisodeStore(world_factory=_factory)
    with (
        MockHost(
            handlers_by_server={"people": {"get_user_profile": _get_profile}},
            store=store,
        ) as host,
        httpx.Client(timeout=10.0) as client,
    ):
        ep_a = client.post(f"{host.base_url}/_episodes", json={"persona": "alpha"}).json()
        ep_b = client.post(f"{host.base_url}/_episodes", json={"persona": "beta"}).json()

        res_a = _mcp_rpc(
            client,
            host.mcp_url("people"),
            "tools/call",
            {"name": "get_user_profile", "arguments": {}},
            bearer=ep_a["episode_id"],
        )
        res_b = _mcp_rpc(
            client,
            host.mcp_url("people"),
            "tools/call",
            {"name": "get_user_profile", "arguments": {}},
            bearer=ep_b["episode_id"],
        )

        assert res_a["result"]["structuredContent"] == {
            "name": "User alpha",
            "emailAddress": "alpha@example.com",
        }
        assert res_b["result"]["structuredContent"] == {
            "name": "User beta",
            "emailAddress": "beta@example.com",
        }

        snap_a = client.get(f"{host.base_url}/_episodes/{ep_a['episode_id']}/snapshot").json()
        assert len(snap_a["audit_log"]) == 1
        assert snap_a["audit_log"][0]["tool"] == "get_user_profile"
        assert snap_a["snapshot"] == ep_a["initial_snapshot"]

        # Unknown Bearer token is rejected with 401.
        bad = client.post(
            host.mcp_url("people"),
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
            headers={**_MCP_HEADERS, "Authorization": "Bearer does-not-exist"},
        )
        assert bad.status_code == 401

        # Cleanup deletes episode state.
        deleted = client.delete(f"{host.base_url}/_episodes/{ep_a['episode_id']}")
        assert deleted.status_code == 200
        assert (
            client.get(f"{host.base_url}/_episodes/{ep_a['episode_id']}/snapshot").status_code
            == 404
        )
