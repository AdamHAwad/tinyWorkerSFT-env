"""The stored contract is complete and internally consistent."""

from tweval import contract

EXPECTED_COUNTS = {
    "gmail": 30,
    "calendar": 9,
    "tasks": 9,
    "drive": 18,
    "docs": 2,
    "sheets": 9,
    "slides": 4,
    "chat": 9,
    "people": 3,
}


def test_every_official_server_is_captured():
    assert {key: len(tools) for key, tools in contract.all_tools().items()} == EXPECTED_COUNTS


def test_qualified_names_are_unique():
    names = contract.qualified_names()
    assert len(names) == len(set(names)) == sum(EXPECTED_COUNTS.values())


def test_every_tool_has_the_fields_the_mock_must_reproduce():
    for key, tools in contract.all_tools().items():
        for tool in tools:
            for field in ("name", "description", "inputSchema"):
                assert tool.get(field), f"{key}.{tool.get('name')} is missing {field}"


def test_identical_tool_lists_report_no_drift():
    tools = contract.tools("gmail")
    assert contract.diff_tools(tools, tools) == []


def test_drift_is_reported_per_tool_and_field():
    stored = contract.tools("tasks")
    live = [dict(t) for t in stored[1:]]
    live[0]["description"] = live[0]["description"] + " changed"
    live.append({"name": "brand_new_tool", "description": "x", "inputSchema": {}})
    assert contract.diff_tools(stored, live) == [
        "added upstream: brand_new_tool",
        f"removed upstream: {stored[0]['name']}",
        f"changed upstream: {stored[1]['name']} (description)",
    ]


def test_contract_hash_changes_when_any_compared_field_changes(monkeypatch):
    before = contract.contract_hash()
    assert before == contract.contract_hash()
    assert len(before) == 64

    edited = {key: [dict(t) for t in ts] for key, ts in contract.all_tools().items()}
    edited["sheets"][0]["description"] += " reworded"
    monkeypatch.setattr(contract, "all_tools", lambda: edited)
    assert contract.contract_hash() != before


def test_the_environment_fingerprint_covers_the_contract(monkeypatch):
    from tweval import env

    before = env.environment_fingerprint()
    assert env.environment_manifest()["contract_sha256"] == contract.contract_hash()
    monkeypatch.setattr(contract, "contract_hash", lambda: "0" * 64)
    assert env.environment_fingerprint() != before
