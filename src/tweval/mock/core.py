"""Turn the captured contract into MCP servers, with parity guaranteed by construction.

Every tool a mock server exposes is registered straight from `contract/tools/<server>.json`:
its name, description, input schema, output schema, and annotations are passed through
untouched. A server module only supplies behaviour, as plain functions
`handler(world, args) -> result`. It never restates a schema, so it cannot drift from one.

Two checks run on every call:
- arguments are validated against the official input schema (unknown fields are rejected,
  as Google's servers do), and a violation is returned to the model as a tool error;
- the handler's result is validated against the official output schema, and a violation
  raises `MockContractError`, because that is a bug in the mock, never the model's fault.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from fastmcp import FastMCP
from fastmcp.tools import Tool
from fastmcp.tools.base import ToolResult
from jsonschema import Draft202012Validator
from jsonschema.exceptions import best_match
from mcp import types as mcp_types
from pydantic import Field, PrivateAttr

from tweval import contract

Handler = Callable[[Any, dict[str, Any]], dict[str, Any]]
CallObserver = Callable[[dict[str, Any]], None]

_UNSET: Any = object()
_request_world: ContextVar[Any] = ContextVar("tweval_request_world", default=_UNSET)
_request_observer: ContextVar[CallObserver | None] = ContextVar(
    "tweval_request_observer", default=None
)

_STRIPPED_REQUEST_HANDLERS = (
    "resources/list",
    "resources/templates/list",
    "resources/read",
    "prompts/list",
    "prompts/get",
)


@contextmanager
def bind_request_context(world: Any, observer: CallObserver | None = None) -> Iterator[None]:
    """Bind the episode world and call observer for the duration of one HTTP request."""
    world_token = _request_world.set(world)
    obs_token = _request_observer.set(observer)
    try:
        yield
    finally:
        _request_world.reset(world_token)
        _request_observer.reset(obs_token)


class ToolError(Exception):
    """A handler raises this for an error the real server would report to the caller.

    For example an unknown ID or an operation the account is not allowed to perform. The
    model sees the message as a failed tool call and can recover.
    """


class MockContractError(Exception):
    """The mock produced a result that violates the official output schema."""


def _find_null_path(value: Any, path: str = "") -> str | None:
    """Return the first JSON path containing `None`, or None if no nulls exist.

    Google's ProtoJSON responses omit unset fields instead of emitting `null`.
    """
    if value is None:
        return path or "$"
    if isinstance(value, dict):
        for key, item in value.items():
            found = _find_null_path(item, f"{path}.{key}" if path else str(key))
            if found is not None:
                return found
    elif isinstance(value, list):
        for idx, item in enumerate(value):
            found = _find_null_path(item, f"{path}[{idx}]")
            if found is not None:
                return found
    return None


def _strip_non_tool_capabilities(server: FastMCP) -> None:
    """Ensure the mock advertises only tools, matching Google's official MCP servers.

    FastMCP registers default `resources/*` and `prompts/*` handlers even when empty, which
    causes Pi to inject extra `*_mcp_resource*` tools not present in the official contract.
    """
    low_level = server._mcp_server
    for method in _STRIPPED_REQUEST_HANDLERS:
        low_level._request_handlers.pop(method, None)
    original_get_capabilities = low_level.get_capabilities

    def _tool_only_capabilities(*args: Any, **kwargs: Any) -> mcp_types.ServerCapabilities:
        caps = original_get_capabilities(*args, **kwargs)
        return caps.model_copy(update={"resources": None, "prompts": None})

    low_level.get_capabilities = _tool_only_capabilities  # type: ignore[method-assign]


def _reject_unknown_fields(schema: Any) -> Any:
    """Return a copy of a schema in which objects refuse properties they do not declare."""
    if isinstance(schema, list):
        return [_reject_unknown_fields(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    strict = {key: _reject_unknown_fields(value) for key, value in schema.items()}
    if strict.get("type") == "object" and "additionalProperties" not in strict:
        strict["additionalProperties"] = False
    return strict


def _error_result(message: str) -> ToolResult:
    return ToolResult(content=[mcp_types.TextContent(type="text", text=message)], is_error=True)


class ContractTool(Tool):
    """One official tool: verbatim definition from the contract, behaviour from a handler."""

    server_key: str = Field(exclude=True)
    handler: Handler | None = Field(default=None, exclude=True)
    world: Any = Field(default=None, exclude=True)
    observer: CallObserver | None = Field(default=None, exclude=True)
    _input: Draft202012Validator = PrivateAttr()
    _output: Draft202012Validator | None = PrivateAttr(default=None)

    def model_post_init(self, context: Any, /) -> None:
        self._input = Draft202012Validator(_reject_unknown_fields(self.parameters))
        if self.output_schema:
            self._output = Draft202012Validator(self.output_schema)

    def _resolve_world(self) -> Any:
        bound = _request_world.get()
        if bound is not _UNSET:
            return bound
        return self.world

    def _resolve_observer(self) -> CallObserver | None:
        bound = _request_observer.get()
        if bound is not None:
            return bound
        return self.observer

    def _record(
        self,
        args: dict[str, Any],
        *,
        error: str | None,
        result: Any = None,
        contract_violation: str | None = None,
    ) -> None:
        observer = self._resolve_observer()
        if observer is not None:
            event: dict[str, Any] = {
                "server": self.server_key,
                "tool": self.name,
                "args": args,
                "error": error,
                "result": result,
            }
            if contract_violation is not None:
                event["contract_violation"] = contract_violation
            observer(event)

    async def run(self, arguments: dict[str, Any]) -> ToolResult:
        args = dict(arguments or {})
        invalid = best_match(self._input.iter_errors(args))
        if invalid is not None:
            where = ".".join(str(part) for part in invalid.absolute_path)
            message = f"Invalid arguments for {self.name}{f' at {where}' if where else ''}: {invalid.message}"
            self._record(args, error=message)
            return _error_result(message)
        if self.handler is None:
            raise NotImplementedError(f"{self.server_key}.{self.name} has no mock handler yet")
        world = self._resolve_world()
        try:
            result = self.handler(world, copy.deepcopy(args))
        except ToolError as failure:
            self._record(args, error=str(failure))
            return _error_result(str(failure))
        if self._output is not None:
            null_path = _find_null_path(result)
            if null_path is not None:
                violation = (
                    f"{self.server_key}.{self.name} returned null at {null_path}; "
                    f"official ProtoJSON outputs omit unset fields"
                )
                self._record(args, error=violation, result=result, contract_violation=violation)
                raise MockContractError(violation)
            broken = best_match(self._output.iter_errors(result))
            if broken is not None:
                where = ".".join(str(part) for part in broken.absolute_path)
                violation = (
                    f"{self.server_key}.{self.name} returned a result that violates the official "
                    f"output schema{f' at {where}' if where else ''}: {broken.message}"
                )
                self._record(args, error=violation, result=result, contract_violation=violation)
                raise MockContractError(violation)
        self._record(args, error=None, result=result)
        return ToolResult(
            content=[
                mcp_types.TextContent(type="text", text=json.dumps(result, ensure_ascii=False))
            ],
            structured_content=result if self.output_schema else None,
        )


def build_server(
    server_key: str,
    handlers: Mapping[str, Handler],
    world: Any = None,
    observer: CallObserver | None = None,
) -> FastMCP:
    """Build the mock MCP server for one official server.

    Every tool in the contract is registered, in upstream order, whether or not a handler
    exists yet, so the tool list always matches Google's. `handlers` maps tool name to
    behaviour; a name that is not in the contract is a programming error.
    """
    # Served definitions: Google's, with over-long text shortened (see tweval.contract).
    specs = contract.served_tools(server_key)
    unknown = set(handlers) - {spec["name"] for spec in specs}
    if unknown:
        raise KeyError(f"{server_key} handlers for tools not in the contract: {sorted(unknown)}")
    # Serve schemas exactly as captured; FastMCP would otherwise inline every `$ref`.
    server = FastMCP(server_key, dereference_schemas=False)
    _strip_non_tool_capabilities(server)
    for spec in specs:
        annotations = spec.get("annotations")
        server.add_tool(
            ContractTool(
                name=spec["name"],
                title=(annotations or {}).get("title"),
                description=spec["description"],
                parameters=copy.deepcopy(spec["inputSchema"]),
                output_schema=copy.deepcopy(spec.get("outputSchema")),
                annotations=mcp_types.ToolAnnotations(**annotations) if annotations else None,
                server_key=server_key,
                handler=handlers.get(spec["name"]),
                world=world,
                observer=observer,
            )
        )
    return server
