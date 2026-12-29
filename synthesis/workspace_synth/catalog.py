"""In-process dispatch through the shared MCP tool objects, with independent wire checks."""

from __future__ import annotations

import copy
from dataclasses import dataclass
from importlib.metadata import version
from typing import Any

from fastmcp import Client, FastMCP

from tweval import contract
from tweval.mock.app import discover_handlers
from tweval.mock.core import ContractTool, bind_request_context, build_server
from tweval.state import WorkspaceState


@dataclass(frozen=True)
class Result:
    text: str
    error: bool = False
    loaded: tuple[str, ...] = ()


class Catalog:
    def __init__(self) -> None:
        self.servers: dict[str, FastMCP] = {}
        self.tools: dict[str, ContractTool] = {}
        self.definitions: dict[str, dict[str, Any]] = {}

    @classmethod
    async def load(cls, baseline: dict) -> Catalog:
        if (
            not contract.trimming_enabled()
            or contract.trim_problems()
            or contract.contract_hash() != baseline["served"]
            or contract.upstream_hash() != baseline["upstream"]
        ):
            raise ValueError("The served contract or its upstream capture changed.")
        catalog = cls()
        handlers = discover_handlers()
        for server in contract.servers():
            key = server.key
            built = build_server(key, handlers[key])
            catalog.servers[key] = built
            registered = await built.list_tools()
            specs = contract.served_tools(key)
            if [tool.name for tool in registered] != [spec["name"] for spec in specs]:
                raise ValueError(f"Registration order changed on {key}.")
            for tool, spec in zip(registered, specs, strict=True):
                name = server.tool_prefix + tool.name
                if name in catalog.tools or not isinstance(tool, ContractTool) or not tool.handler:
                    raise ValueError(f"Missing handler or duplicate tool {name}.")
                catalog.tools[name] = tool
                catalog.definitions[name] = spec
        return catalog

    def declaration(self, name: str) -> dict:
        spec = self.definitions[name]
        return {"name": name, "description": spec["description"], "parameters": spec["inputSchema"]}

    async def call(self, name: str, args: dict, world: WorkspaceState) -> Result:
        # Reuse schema validators, never an episode's mutable world.
        with bind_request_context(world, world.record_call):
            reply = await self.tools[name].run(copy.deepcopy(args))
        if len(reply.content) != 1 or reply.content[0].type != "text":
            raise ValueError("Unsupported tool result. No lossy conversion.")
        return Result(text=reply.content[0].text, error=bool(reply.is_error))

    async def doctor(self) -> dict:
        counts, trimmed = {}, []
        for key, server in self.servers.items():
            # The client uses the MCP protocol in memory. Do not start an HTTP host.
            async with Client(server) as client:
                listed = await client.list_tools()
            expected = contract.served_tools(key)
            for raw, spec, tool in zip(contract.tools(key), expected, listed, strict=True):
                serialized = tool.model_dump(by_alias=True, exclude_none=True)
                for field in contract.TOOL_FIELDS:
                    if serialized.get(field) != spec.get(field):
                        raise ValueError(f"MCP mismatch on {key}.{tool.name} {field}.")
                    if raw.get(field) != spec.get(field):
                        if field != "description":
                            raise ValueError(f"Non-description trim on {key}.{tool.name}.")
                        trimmed.append(f"{key}.{tool.name}")
            counts[key] = len(listed)
        deps = (
            "fastmcp",
            "mcp",
            "httpx",
            "jsonschema",
            "pyyaml",
            "pydantic",
            "starlette",
            "uvicorn",
        )
        return {
            "tools": len(self.tools),
            "servers": counts,
            "description_trims": trimmed,
            "upstream": contract.upstream_hash(),
            "served": contract.contract_hash(),
            "packages": {name: version(name) for name in deps},
        }
