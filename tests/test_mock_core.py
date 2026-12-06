"""The mock exposes exactly Google's tool definitions and enforces both schemas on every call."""

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError as ClientToolError

from tweval import contract
from tweval.mock.core import (
    MockContractError,
    ToolError,
    bind_request_context,
    build_server,
)

SERVER_KEYS = [server.key for server in contract.servers()]


@pytest.mark.parametrize("server_key", SERVER_KEYS)
async def test_listed_tools_match_the_contract_field_for_field(server_key):
    async with Client(build_server(server_key, {})) as client:
        listed = [
            tool.model_dump(mode="json", by_alias=True, exclude_none=True)
            for tool in await client.list_tools()
        ]
    expected = contract.served_tools(server_key)
    assert [tool["name"] for tool in listed] == [tool["name"] for tool in expected]
    for actual, official in zip(listed, expected, strict=True):
        for field in contract.TOOL_FIELDS:
            assert actual.get(field) == official.get(field), (
                f"{server_key}.{official['name']}: {field}"
            )


def test_a_handler_for_a_tool_outside_the_contract_is_rejected():
    with pytest.raises(KeyError):
        build_server("tasks", {"not_a_real_tool": lambda world, args: {}})


async def test_valid_call_reaches_the_handler_and_is_observed():
    calls = []
    world = {"lists": [{"id": "abc", "title": "Errands"}]}

    def list_task_lists(world, args):
        return {"taskLists": world["lists"]}

    server = build_server("tasks", {"list_task_lists": list_task_lists}, world, calls.append)
    async with Client(server) as client:
        result = await client.call_tool("list_task_lists", {})
    assert result.structured_content == {"taskLists": [{"id": "abc", "title": "Errands"}]}
    assert calls == [
        {
            "server": "tasks",
            "tool": "list_task_lists",
            "args": {},
            "error": None,
            "result": {"taskLists": [{"id": "abc", "title": "Errands"}]},
        }
    ]


async def test_arguments_that_break_the_input_schema_are_returned_as_a_tool_error():
    calls = []
    server = build_server("tasks", {"list_task_lists": lambda world, args: {}}, None, calls.append)
    async with Client(server) as client:
        with pytest.raises(ClientToolError, match="Invalid arguments for list_task_lists"):
            await client.call_tool("list_task_lists", {"madeUpField": 1})
    assert calls[0]["error"].startswith("Invalid arguments for list_task_lists")


async def test_a_handler_tool_error_is_returned_to_the_caller():
    def get_task(world, args):
        raise ToolError("Task not found.")

    async with Client(build_server("tasks", {"get_task": get_task})) as client:
        with pytest.raises(ClientToolError, match="Task not found."):
            await client.call_tool("get_task", {"taskId": "missing"})


async def test_a_result_that_breaks_the_output_schema_is_a_mock_bug():
    server = build_server("tasks", {"list_task_lists": lambda world, args: {"taskLists": "nope"}})
    tool = await server.get_tool("list_task_lists")
    with pytest.raises(MockContractError, match="violates the official output schema"):
        await tool.run({})


async def test_null_field_in_output_raises_mock_contract_error():
    server = build_server(
        "tasks",
        {"list_task_lists": lambda world, args: {"taskLists": [{"id": "a", "title": None}]}},
    )
    tool = await server.get_tool("list_task_lists")
    with pytest.raises(MockContractError, match="returned null at"):
        await tool.run({})


async def test_non_tool_capabilities_are_stripped():
    server = build_server("tasks", {})
    caps = server._mcp_server.get_capabilities()
    assert caps.resources is None
    assert caps.prompts is None
    assert caps.tools is not None


async def test_request_context_routes_world_and_observer_per_call():
    observed_a: list[dict] = []
    observed_b: list[dict] = []
    world_a = {"lists": [{"id": "a1", "title": "Alpha"}]}
    world_b = {"lists": [{"id": "b1", "title": "Beta"}]}

    server = build_server(
        "tasks",
        {"list_task_lists": lambda world, args: {"taskLists": world["lists"]}},
    )
    tool = await server.get_tool("list_task_lists")
    with bind_request_context(world_a, observed_a.append):
        res_a = await tool.run({})
    with bind_request_context(world_b, observed_b.append):
        res_b = await tool.run({})

    assert res_a.structured_content == {"taskLists": [{"id": "a1", "title": "Alpha"}]}
    assert res_b.structured_content == {"taskLists": [{"id": "b1", "title": "Beta"}]}
    assert len(observed_a) == 1 and observed_a[0]["tool"] == "list_task_lists"
    assert len(observed_b) == 1 and observed_b[0]["result"]["taskLists"][0]["title"] == "Beta"
