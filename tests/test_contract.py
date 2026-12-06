"""The stored contract is complete and internally consistent."""

import json

import pytest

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

    edited = {key: [dict(t) for t in ts] for key, ts in contract.all_served_tools().items()}
    edited["sheets"][0]["description"] += " reworded"
    monkeypatch.setattr(contract, "all_served_tools", lambda: edited)
    assert contract.contract_hash() != before


def test_the_environment_fingerprint_covers_the_contract(monkeypatch):
    from tweval import env

    before = env.environment_fingerprint()
    assert env.environment_manifest()["contract_sha256"] == contract.contract_hash()
    monkeypatch.setattr(contract, "contract_hash", lambda: "0" * 64)
    assert env.environment_fingerprint() != before


# --- The served layer: upstream definitions with over-long request lists trimmed ---

DOC = """Updates a thing.

The list of possible updates is:

- `alpha`: Does alpha.
  Schema:
    - `a` (string, required): The a.
- `beta`: Does beta.
  Schema:
    - `b` (integer, optional): The b.
      - `deep` (string): Nested.
- `gamma`: Does gamma.
  Schema:
    - `c` (boolean, required): The c.

## Pitfalls
* Mind the gap."""


def test_the_trims_as_committed_are_safe_to_serve():
    assert contract.trim_problems() == []


def test_every_served_tool_fits_the_budget():
    for key, tools in contract.all_served_tools().items():
        for tool in tools:
            size = contract.model_facing_chars(tool)
            assert size <= contract.TOOL_BUDGET_CHARS, f"{key}.{tool['name']} is {size} characters"


def test_a_description_splits_into_opening_request_blocks_and_closing_notes():
    parts = contract.split_request_list(DOC)
    assert parts.names == ("alpha", "beta", "gamma")
    assert parts.preamble[-2:] == ("The list of possible updates is:", "")
    assert parts.blocks[1][1][-1] == "      - `deep` (string): Nested."
    assert parts.tail == ("", "## Pitfalls", "* Mind the gap.")
    rebuilt = [*parts.preamble, *(line for _, block in parts.blocks for line in block), *parts.tail]
    assert "\n".join(rebuilt) == DOC


def test_trimming_keeps_named_request_types_whole_and_the_rest_as_one_line():
    trimmed = contract.trim_request_list(DOC, ["beta"])
    assert (
        trimmed
        == """Updates a thing.

The list of possible updates is:
"""
        + contract.TRIM_NOTE
        + """

- `alpha`: Does alpha.
- `beta`: Does beta.
  Schema:
    - `b` (integer, optional): The b.
      - `deep` (string): Nested.
- `gamma`: Does gamma.

## Pitfalls
* Mind the gap."""
    )


def test_naming_every_request_type_changes_nothing():
    assert contract.trim_request_list(DOC, ["alpha", "beta", "gamma"]) == DOC


def test_a_rule_naming_a_request_type_google_does_not_list_is_an_error():
    with pytest.raises(contract.TrimError, match="does not list"):
        contract.trim_request_list(DOC, ["alpha", "delta"])
    with pytest.raises(contract.TrimError, match="does not contain a list"):
        contract.trim_request_list("Just a sentence.", ["alpha"])


def _is_subsequence(needle: list[str], haystack: list[str]) -> bool:
    remaining = iter(haystack)
    return all(line in remaining for line in needle)


def test_a_trim_only_deletes_every_served_line_is_googles_line_in_googles_order():
    trimmed = 0
    for server in contract.servers():
        for before, after in zip(
            contract.tools(server.key), contract.served_tools(server.key), strict=True
        ):
            # Everything except the description is untouched.
            assert {k: v for k, v in before.items() if k != "description"} == {
                k: v for k, v in after.items() if k != "description"
            }
            if before["description"] == after["description"]:
                continue
            trimmed += 1
            served = [
                line for line in after["description"].split("\n") if line != contract.TRIM_NOTE
            ]
            assert _is_subsequence(served, before["description"].split("\n"))
            assert after["description"].count(contract.TRIM_NOTE) == 1
            # No request type disappears: each keeps at least its first line.
            assert (
                contract.split_request_list(after["description"]).names
                == contract.split_request_list(before["description"]).names
            )
    assert trimmed == sum(len(contract.load_trim(s.key)) for s in contract.servers())


def _rule(monkeypatch, tmp_path, server_key, rules):
    payload = {tool: {"describe_in_full": names} for tool, names in rules.items()}
    (tmp_path / f"{server_key}.json").write_text(json.dumps(payload), encoding="utf-8")
    monkeypatch.setattr(contract, "TRIM_DIR", tmp_path)


def _docs_update_doc():
    upstream = contract.tools("docs")
    return upstream, next(t for t in upstream if t["name"] == "update_doc")


def test_a_rule_is_applied_to_the_text_google_serves_and_leaves_the_capture_alone(
    monkeypatch, tmp_path
):
    upstream, tool = _docs_update_doc()
    original = tool["description"]
    _rule(monkeypatch, tmp_path, "docs", {"update_doc": ["insertText"]})
    served = contract.apply_trim("docs", upstream)
    text = next(t for t in served if t["name"] == "update_doc")["description"]
    assert len(text) < len(original)
    assert "- `insertText`: Inserts text at the specified location.\n  Schema:" in text
    assert (
        "- `replaceAllText`: Replaces all instances of the specified text.\n- `insertText`" in text
    )
    assert tool["description"] == original, "the upstream copy must not be modified"


def test_a_rule_survives_google_rewording_a_description(monkeypatch, tmp_path):
    upstream, _ = _docs_update_doc()
    _rule(monkeypatch, tmp_path, "docs", {"update_doc": ["insertText"]})
    reworded = [dict(t) for t in upstream]
    target = next(t for t in reworded if t["name"] == "update_doc")
    target["description"] = target["description"].replace("Inserts text at", "Puts text at")
    text = next(t for t in contract.apply_trim("docs", reworded) if t["name"] == "update_doc")[
        "description"
    ]
    assert "- `insertText`: Puts text at the specified location.\n  Schema:" in text


def test_a_rule_goes_stale_only_when_what_it_names_disappears(monkeypatch, tmp_path):
    upstream, _ = _docs_update_doc()
    _rule(monkeypatch, tmp_path, "docs", {"update_doc": ["insertText", "noSuchRequest"]})
    with pytest.raises(contract.TrimError, match="noSuchRequest"):
        contract.apply_trim("docs", upstream)
    _rule(monkeypatch, tmp_path, "docs", {"no_such_tool": ["insertText"]})
    with pytest.raises(contract.TrimError, match="is not in the contract"):
        contract.apply_trim("docs", upstream)
    assert any("no_such_tool" in problem for problem in contract.trim_problems())


def test_a_live_proxy_keeps_trimming_as_far_as_the_rule_still_fits(monkeypatch, tmp_path):
    upstream, _ = _docs_update_doc()
    _rule(
        monkeypatch,
        tmp_path,
        "docs",
        {"update_doc": ["insertText", "noSuchRequest"], "no_such_tool": ["x"]},
    )
    tolerated: list[str] = []
    served = contract.apply_trim("docs", upstream, tolerated=tolerated)
    text = next(t for t in served if t["name"] == "update_doc")["description"]
    assert "- `insertText`: Inserts text at the specified location.\n  Schema:" in text
    assert contract.TRIM_NOTE in text
    assert len(tolerated) == 2
    assert any("noSuchRequest" in message for message in tolerated)


def test_the_fingerprint_hash_is_of_the_served_definitions(monkeypatch, tmp_path):
    before = contract.contract_hash()
    upstream_before = contract.upstream_hash()
    _rule(monkeypatch, tmp_path, "docs", {"update_doc": ["insertText"]})
    assert contract.contract_hash() != before
    assert contract.upstream_hash() == upstream_before
