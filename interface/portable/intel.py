"""Build the Intel Mac HTTP adapter from the same permitted handler and validator code.

The pinned cryptography package has no Intel wheel. Only FastMCP pulls it in.
Keep the actual validation and handler dispatch methods, substitute the transport
objects at the serialization boundary and avoid shipping an outdated binary.
"""

import ast
import textwrap
from pathlib import Path

RUNTIME_PACKAGES = {
    "anyio",
    "attrs",
    "certifi",
    "click",
    "h11",
    "httpcore",
    "httpx",
    "idna",
    "jsonschema",
    "jsonschema-specifications",
    "referencing",
    "rpds-py",
    "starlette",
    "typing-extensions",
    "uvicorn",
    "websockets",
}
BASE = "app/runtime/src/tweval/mock/"
REGISTRY = """from __future__ import annotations
import importlib
import threading
import uuid
from collections.abc import Callable
from tweval import contract
from tweval.mock.core import Handler
from tweval.state import WorkspaceState
WorldFactory = Callable[[str], WorkspaceState]
"""
CORE = """from __future__ import annotations
import copy
import json
from collections.abc import Callable
from typing import Any
from jsonschema import Draft202012Validator
from jsonschema.exceptions import best_match

Handler = Callable[[Any, dict[str, Any]], dict[str, Any]]

def response(*, content, structured_content=None, is_error=False):
    out = {"content": content, "isError": is_error}
    if structured_content is not None:
        out["structuredContent"] = structured_content
    return out
"""
TOOL = """
class ContractTool:
    def __init__(self, server, spec, handler, world):
        self.server_key, self.handler, self._world = server, handler, world
        self.name = spec["name"]
        self.parameters = spec["inputSchema"]
        self.output_schema = spec.get("outputSchema")
        self._output = None
        self.model_post_init(None)

    def _resolve_world(self):
        return self._world

    def _record(self, *args, **kwargs):
        # This local chat transport never attaches an episode observer.
        pass
"""


def select(source, names, *, owner=None):
    tree = ast.parse(source)
    namespace = tree.body
    if owner:
        namespace = next(
            n.body for n in namespace if isinstance(n, ast.ClassDef) and n.name == owner
        )
    selected = {
        n.name: ast.unparse(n)
        for n in namespace
        if isinstance(n, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and n.name in names
    }
    if set(selected) != set(names):
        raise ValueError("Shared tool implementation changed. Review the Intel transport.")
    return "\n\n".join(selected[name] for name in names) + "\n"


def adapt(app):
    registry = REGISTRY + select(app[BASE + "app.py"], ["discover_handlers", "EpisodeStore"])
    source = app[BASE + "core.py"]
    helpers = select(
        source,
        [
            "ToolError",
            "MockContractError",
            "_find_null_path",
            "_reject_unknown_fields",
            "_error_result",
        ],
    )
    methods = select(source, ["model_post_init", "run"], owner="ContractTool")
    core = CORE + helpers + TOOL + "\n" + textwrap.indent(methods, "    ")
    core = core.replace("mcp_types.TextContent(", "dict(").replace("ToolResult(", "response(")
    core = core.replace("-> ToolResult:", "-> dict:")
    if "mcp_types" in core or "ToolResult" in core:
        raise ValueError("Review tool result conversion.")
    compile(core, "core.py", "exec")
    compile(registry, "registry.py", "exec")
    app[BASE + "core.py"] = core.encode()
    app[BASE + "registry.py"] = registry.encode()
    app[BASE + "__init__.py"] = b"from tweval.mock.app import create_mock_app\n"
    app[BASE + "app.py"] = Path(__file__).with_name("handler_host.py").read_bytes()
