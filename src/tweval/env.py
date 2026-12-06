"""Canonical reference environment for tweval v1 (single source of truth).

Training trace generation and eval runs must copy these settings verbatim.
Any change here is a breaking change for cross-run score comparability.
"""

from __future__ import annotations

import copy
import hashlib
import json
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from tweval import contract

PACKAGE_ROOT = Path(__file__).resolve().parents[2]
REFERENCE_ENV_DOC_PATH = PACKAGE_ROOT / "docs" / "REFERENCE_ENVIRONMENT.md"

PI_VERSION = "1.7.0"
PI_EXECUTABLE = "pi"
# Pi always appends `<cwd>...</cwd>` to the system prompt. A fixed, empty, neutral directory
# keeps the prompt identical across episodes and machines and keeps local paths (which can
# contain a username) out of what is sent to the model provider.
PI_WORKING_DIRECTORY = Path("/tmp/tweval-cwd")
MAX_TOOL_CALLS_PER_EPISODE: int = 40  # All tool calls (tool_search + MCP); exceeding = fail.
TURN_INFRA_TIMEOUT_SECONDS: int = 600  # Infra safety net; exceeding = invalid (not model fail).
TRIAL_SEEDS: tuple[int, ...] = (101, 202, 303)
MCP_REQUEST_TIMEOUT_SECONDS: int = 60

_PI_FLAG_LINE = (
    "--mode rpc --thinking off -nbt -ne -e builtin:mcp -e builtin:tool-search "
    "-ns -np -nc --no-themes -na --offline --no-session"
)
PI_STATIC_FLAGS: tuple[str, ...] = tuple(_PI_FLAG_LINE.split())

PI_SETTINGS: dict[str, Any] = {
    "quietStartup": True,
    "hideThinkingBlock": False,
    "enableAnalytics": False,
    "compaction": {"enabled": False},
    "retry": {"enabled": True, "maxRetries": 2},
}

# Domain-noun-only descriptions (avoids BM25 sibling pollution from action verbs).
MCP_SERVER_DESCRIPTIONS: dict[str, str] = {
    "calendar": "Google Calendar events and schedule",
    "chat": "Google Chat spaces and direct messages",
    "docs": "Google Docs documents",
    "drive": "Google Drive files and folders",
    "gmail": "Google Gmail email inbox",
    "people": "Google People contacts, colleagues, and organization directory",
    "sheets": "Google Sheets spreadsheets and cells",
    "slides": "Google Slides presentations and slide decks",
    "tasks": "Google Tasks to-dos and reminders",
}

# Injects ONLY local date, time, weekday, and IANA timezone. NEVER user name or email.
SYSTEM_PROMPT_TEMPLATE: str = (
    "You are a helpful assistant with access to the user's Google Workspace through MCP tools.\n"
    "Current local time: {local_datetime} ({timezone}).\n"
    "Ground all answers and actions in Workspace tools; never guess facts or IDs. "
    "Discover tools with tool_search using short service-and-action queries "
    '(e.g. "gmail create draft", "calendar list events", "drive search files").\n'
    "Hard email rule: never send, reply to, or forward emails directly. "
    "Always save emails as Gmail drafts instead and tell the user the draft is saved. "
    "Google Chat messages and Google Drive sharing are normal actions when requested."
)

RECOMMENDED_LLAMA_SERVER_COMMAND: str = (
    "llama-server -m /path/to/LFM3-1.7B-Q4_K_M.gguf --alias LFM3-1.7B-Q4_K_M "
    "--host 127.0.0.1 --port 9931 --jinja --reasoning off --reasoning-budget 0 "
    "--no-reasoning-preserve -c 65536 -np 1 -fa on"
)

# OpenRouter canary fallback if an upstream backend ignores reasoning.effort="none".
OPENROUTER_CANARY_FALLBACK: dict[str, Any] = {"off": {"reasoning": {"enabled": False}}}


@dataclass(frozen=True)
class ModelSpec:
    alias: str
    provider: str
    model_id: str
    display_name: str
    base_url: str
    context_window: int
    max_tokens: int
    thinking_level_map: dict[str, str | None]
    compat: dict[str, Any]
    sampling_params: dict[str, Any]
    default_concurrency: int
    api_key: str | None = None
    reasoning: bool = True  # Required True in Pi 1.7.0 so thinking-off wire params emit.
    api: str = "openai-completions"


MODEL_SPECS: dict[str, ModelSpec] = {
    "lfm3": ModelSpec(
        alias="lfm3",
        provider="llama.cpp",
        model_id="LFM3-1.7B-Q4_K_M",
        display_name="LFM3-1.7B-Q4_K_M",
        base_url="http://127.0.0.1:9931/v1",
        api_key="local",
        context_window=65536,
        max_tokens=4096,
        thinking_level_map={"off": "off", "low": "low", "high": "high"},
        compat={
            "thinkingFormat": "chat-template",
            "chatTemplateKwargs": {
                "enable_thinking": {"$var": "thinking.enabled"},
                "preserve_thinking": False,
            },
            "supportsStore": False,
            "maxTokensField": "max_tokens",
        },
        sampling_params={"temperature": 0.1, "top_p": 1.0, "top_k": 50, "repeat_penalty": 1.1},
        default_concurrency=1,
    ),
    # There is deliberately no hosted LFM entry. OpenRouter's only LFM3-1.7B endpoint makes
    # reasoning mandatory ("cannot be disabled"), and thinking is off for every model here.
    "qwen4": ModelSpec(
        alias="qwen4",
        provider="openrouter",
        model_id="qwen/qwen4-35b-a3b",
        display_name="Qwen: Qwen4 35B A3B",
        base_url="https://openrouter.ai/api/v1",
        context_window=262144,
        max_tokens=16384,
        thinking_level_map={"off": "none", "low": "low", "high": "high"},
        compat={
            "thinkingFormat": "openrouter",
            "supportsStrictMode": True,
            "sendSessionAffinityHeaders": True,
            # OpenRouter would otherwise spread requests over hosts that serve this model at
            # different precisions (4-bit to 16-bit). One host, the model's maker, no fallback:
            # the same weights for every request, and a failure instead of a silent switch.
            "openRouterRouting": {
                "only": ["alibaba"],
                "allow_fallbacks": False,
                "require_parameters": True,
            },
        },
        sampling_params={"temperature": 0.7, "top_p": 0.8, "top_k": 20, "presence_penalty": 1.5},
        default_concurrency=4,
    ),
}


def get_model_spec(model_alias: str) -> ModelSpec:
    key = model_alias.strip().lower()
    if key not in MODEL_SPECS:
        raise KeyError(f"Unknown model {model_alias!r}; expected {', '.join(sorted(MODEL_SPECS))}")
    return MODEL_SPECS[key]


def trial_seed(trial: int) -> int:
    if trial < 1:
        raise ValueError(f"trial must be >= 1, got {trial}")
    return TRIAL_SEEDS[trial - 1] if trial <= len(TRIAL_SEEDS) else 101 * trial


def render_system_prompt(*, now_iso: str, timezone: str) -> str:
    tz = ZoneInfo(timezone)
    dt = datetime.fromisoformat(now_iso)
    local = dt.replace(tzinfo=tz) if dt.tzinfo is None else dt.astimezone(tz)
    return SYSTEM_PROMPT_TEMPLATE.format(
        local_datetime=local.strftime("%A, %Y-%m-%d %H:%M"), timezone=timezone
    )


def build_mcp_json(mock_base_url: str, episode_id: str) -> dict[str, Any]:
    base = mock_base_url.rstrip("/")
    return {
        "autoEnableCodemode": False,
        "mcpServers": {
            s.key: {
                "url": f"{base}/{s.key}/mcp",
                "headers": {"Authorization": f"Bearer {episode_id}"},
                "exposure": "deferred",
                "timeout": MCP_REQUEST_TIMEOUT_SECONDS,
                "description": MCP_SERVER_DESCRIPTIONS[s.key],
            }
            for s in contract.servers()
        },
    }


def build_models_json(
    spec: ModelSpec,
    *,
    seed: int | None = None,
    base_url_override: str | None = None,
    api_key_override: str | None = None,
    use_openrouter_reasoning_disabled: bool = False,
) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "id": spec.model_id,
        "name": spec.display_name,
        "api": spec.api,
        "reasoning": spec.reasoning,
        "thinkingLevelMap": dict(spec.thinking_level_map),
        "input": ["text"],
        "cost": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0},
        "contextWindow": spec.context_window,
        "maxTokens": spec.max_tokens,
        "samplingParams": {**spec.sampling_params, **({"seed": seed} if seed is not None else {})},
        "compat": copy.deepcopy(spec.compat),
    }
    if use_openrouter_reasoning_disabled and spec.provider == "openrouter":
        entry["samplingParamsByThinkingLevel"] = copy.deepcopy(OPENROUTER_CANARY_FALLBACK)
    provider: dict[str, Any] = {
        "baseUrl": base_url_override or spec.base_url,
        "api": spec.api,
        "models": [entry],
    }
    if (key := api_key_override if api_key_override is not None else spec.api_key) is not None:
        provider["apiKey"] = key
    return {"providers": {spec.provider: provider}}


def build_pi_command(
    spec: ModelSpec, agent_dir: Path, system_prompt: str, *, pi_executable: str = PI_EXECUTABLE
) -> list[str]:
    head = [pi_executable, "--mode", "rpc", "--agent-dir", str(agent_dir)]
    model = ["--provider", spec.provider, "--model", spec.model_id]
    return [*head, *model, *PI_STATIC_FLAGS[2:], "--system-prompt", system_prompt]


def write_episode_agent_dir(
    agent_dir: Path,
    *,
    model_spec: ModelSpec,
    mock_base_url: str,
    episode_id: str,
    seed: int | None = None,
    use_openrouter_reasoning_disabled: bool = False,
) -> None:
    agent_dir.mkdir(parents=True, exist_ok=True)
    models = build_models_json(
        model_spec, seed=seed, use_openrouter_reasoning_disabled=use_openrouter_reasoning_disabled
    )
    for name, data in (
        ("settings.json", PI_SETTINGS),
        ("mcp.json", build_mcp_json(mock_base_url, episode_id)),
        ("models.json", models),
    ):
        (agent_dir / name).write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def environment_manifest() -> dict[str, Any]:
    return {
        # What the model is shown (Google's definitions with over-long text trimmed), and
        # what Google publishes. See tweval.contract.
        "contract_sha256": contract.contract_hash(),
        "contract_upstream_sha256": contract.upstream_hash(),
        "tool_budget_chars": contract.TOOL_BUDGET_CHARS,
        "pi_version": PI_VERSION,
        "pi_static_flags": list(PI_STATIC_FLAGS),
        "pi_working_directory": str(PI_WORKING_DIRECTORY),
        "pi_settings": PI_SETTINGS,
        "mcp_server_descriptions": MCP_SERVER_DESCRIPTIONS,
        "system_prompt_template": SYSTEM_PROMPT_TEMPLATE,
        "trial_seeds": list(TRIAL_SEEDS),
        "max_tool_calls_per_episode": MAX_TOOL_CALLS_PER_EPISODE,
        "turn_infra_timeout_seconds": TURN_INFRA_TIMEOUT_SECONDS,
        "models": {k: asdict(v) for k, v in sorted(MODEL_SPECS.items())},
        "openrouter_canary_fallback": OPENROUTER_CANARY_FALLBACK,
    }


def environment_fingerprint() -> str:
    raw = json.dumps(environment_manifest(), sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def render_reference_environment_md() -> str:
    """Generate `docs/REFERENCE_ENVIRONMENT.md` directly from the constants above."""
    cli = f"{PI_EXECUTABLE} --mode rpc --agent-dir <tmp> --provider <p> --model <m> {' '.join(PI_STATIC_FLAGS[2:])} --system-prompt <prompt>"
    rows = "\n".join(f"| `{k}` | `{v}` |" for k, v in sorted(MCP_SERVER_DESCRIPTIONS.items()))
    lfm3 = json.dumps(build_models_json(MODEL_SPECS["lfm3"], seed=TRIAL_SEEDS[0]), indent=2)
    qwen4 = json.dumps(build_models_json(MODEL_SPECS["qwen4"], seed=TRIAL_SEEDS[0]), indent=2)
    fb = json.dumps({"samplingParamsByThinkingLevel": OPENROUTER_CANARY_FALLBACK}, indent=2)
    return (
        f"# tweval v1 Reference Environment\n\n"
        f"<!-- Generated from src/tweval/env.py (`uv run tw env doc --write`). Do not hand-edit. -->\n"
        f"Fingerprint (SHA-256): `{environment_fingerprint()}`\n\n"
        f"## Tool Definitions\n"
        f"{len(contract.qualified_names())} tools from the {len(contract.servers())} Google Workspace "
        f"MCP servers that Google lists as generally available (`contract/servers.json`). "
        f"Google's text is stored as captured in `contract/tools/`. What the model is shown is that "
        f"text with the three largest descriptions shortened by the rules in `contract/trim/`. "
        f"A rule only deletes: the request types it names keep Google's full text, every other "
        f"request type keeps Google's first line, and nothing is reworded. No tool is larger than "
        f"{contract.TOOL_BUDGET_CHARS:,} characters (description plus input definition). "
        f"The mock serves the shortened definitions. Against Google's real servers the same "
        f"rules are applied by the proxy (`tw proxy serve`), so use it whenever the model "
        f"talks to Google directly.\n\n"
        f"- Shown to the model, SHA-256: `{contract.contract_hash()}`\n"
        f"- Google's originals, SHA-256: `{contract.upstream_hash()}`\n\n"
        f"The fingerprint above covers both, so two runs are comparable only on the same capture "
        f"and the same rules.\n\n"
        f"## Pi {PI_VERSION} CLI & Settings\n"
        f"Spawned with the fixed empty working directory `{PI_WORKING_DIRECTORY}` (Pi appends it to the system prompt as `<cwd>`).\n"
        f"```bash\n{cli}\n```\n```json\n{json.dumps(PI_SETTINGS, indent=2)}\n```\n\n"
        f"## MCP Servers (`autoEnableCodemode: false`, `exposure: deferred`, timeout `{MCP_REQUEST_TIMEOUT_SECONDS}s`)\n"
        f"Every entry sends `Authorization: Bearer <episode-id>` (episode isolation + OAuth lock bypass).\n"
        f"| Server | Description |\n| --- | --- |\n{rows}\n\n"
        f"## System Prompt\n"
        f"Injects ONLY local date, time, weekday, and IANA timezone (never user name or email).\n"
        f"```text\n{SYSTEM_PROMPT_TEMPLATE}\n```\n\n"
        f"## Budgets, Seeds & Validity\n"
        f"- Trial seeds: `{TRIAL_SEEDS}` (`101 * trial` for `trial > {len(TRIAL_SEEDS)}`), injected as `samplingParams.seed`.\n"
        f'- Step budget: `{MAX_TOOL_CALLS_PER_EPISODE}` tool calls across episode (`tool_search` + MCP); exceeding is `status="fail"`.\n'
        f'- Turn timeout: `{TURN_INFRA_TIMEOUT_SECONDS}s` (`status="invalid"`); thinking leaks, contract violations, and infra errors are `status="invalid"`.\n\n'
        f"## Models (`reasoning: true` required in Pi 1.7.0)\n"
        f"### `lfm3`\nRecommended `llama-server`: `{RECOMMENDED_LLAMA_SERVER_COMMAND}`\n"
        f"```json\n{lfm3}\n```\n"
        f"### `qwen4`\n"
        f"```json\n{qwen4}\n```\n"
        f"OpenRouter canary fallback (`use_openrouter_reasoning_disabled=True`):\n"
        f"```json\n{fb}\n```\n"
    )
