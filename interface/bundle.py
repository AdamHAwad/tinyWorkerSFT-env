"""Make a local participant archive using a closed list of runtime files."""

import ast
import hashlib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
ENV = ROOT.parent
APP_FILES = (
    "README.md",
    "requirements.txt",
    "run.py",
    "workbench/__init__.py",
    "workbench/bridge.py",
    "workbench/common.py",
    "workbench/google.py",
    "workbench/oauth.py",
    "workbench/pi.py",
    "workbench/sample.py",
    "workbench/server.py",
    "workbench/session.py",
    "web/index.html",
    "web/app.js",
    "web/style.css",
    "web/mark.svg",
    "web/reviews.js",
    "web/study.js",
    "web/ui.js",
)
SERVICES = ("calendar", "chat", "docs", "drive", "gmail", "people", "sheets", "slides", "tasks")
RUNTIME_FILES = (
    "contract/servers.json",
    *(f"contract/tools/{key}.json" for key in SERVICES),
    *(f"contract/trim/{key}.json" for key in ("docs", "sheets", "slides")),
    *(f"src/tweval/{name}.py" for name in ("__init__", "contract", "state", "ids")),
    *(f"src/tweval/mock/{name}.py" for name in ("__init__", "_helpers", "app", "core", *SERVICES)),
)

CONSTANTS = {
    "PI_VERSION",
    "PI_EXECUTABLE",
    "MAX_TOOL_CALLS_PER_EPISODE",
    "TURN_INFRA_TIMEOUT_SECONDS",
    "MCP_REQUEST_TIMEOUT_SECONDS",
    "_PI_FLAG_LINE",
    "PI_STATIC_FLAGS",
    "PI_SETTINGS",
    "MCP_SERVER_DESCRIPTIONS",
    "SYSTEM_PROMPT_TEMPLATE",
}
HELPERS = {"render_system_prompt", "build_mcp_json", "build_pi_command"}


def runtime_helpers(source):
    """Preserve the actual shared prompt and builders, excluding model/trial configuration."""
    parts = [
        "from __future__ import annotations\nfrom datetime import datetime\n"
        "from pathlib import Path\nfrom typing import Any, Protocol\nfrom zoneinfo import ZoneInfo\n"
        "from tweval import contract\n\n"
        "class ModelSpec(Protocol):\n    provider: str\n    model_id: str",
    ]
    found = set()
    for node in ast.parse(source).body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            name = getattr(node.targets[0], "id", None)
        elif isinstance(node, ast.AnnAssign):
            name = getattr(node.target, "id", None)
        elif isinstance(node, ast.FunctionDef) and node.name in HELPERS:
            name = node.name
        else:
            continue
        if name in CONSTANTS | HELPERS:
            parts.append(ast.get_source_segment(source, node))
            found.add(name)
    if found != CONSTANTS | HELPERS:
        raise ValueError("Shared Pi helpers changed. Review the runtime allowlist.")
    return ("\n\n".join(parts) + "\n").encode()


def read(root, name):
    file = root / name
    if file.resolve() != file:
        raise ValueError("Bundle inputs must be ordinary files inside their own repository.")
    return file.read_bytes()


def app_files():
    """Only the permitted, reviewable application code and tool environment."""
    entries = {name: read(ROOT, name) for name in APP_FILES}
    entries.update({"runtime/" + name: read(ENV, name) for name in RUNTIME_FILES})
    source = read(ENV, "src/tweval/env.py").decode()
    entries["runtime/src/tweval/env.py"] = runtime_helpers(source)
    return entries


def build(target):
    entries = app_files()
    target.parent.mkdir(exist_ok=True)
    with zipfile.ZipFile(target, "w") as archive:
        for name, data in sorted(entries.items()):
            info = zipfile.ZipInfo("tinyworker/" + name)
            info.external_attr = 0o100644 << 16
            archive.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED)
    return hashlib.sha256(target.read_bytes()).hexdigest()


if __name__ == "__main__":
    output = ROOT / "dist" / "tinyworker-source.zip"
    print(output, build(output))
