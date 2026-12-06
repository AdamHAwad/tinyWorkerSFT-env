"""Tests pinning docs/REFERENCE_ENVIRONMENT.md and tweval.env canonical configuration."""

from __future__ import annotations

from pathlib import Path

import pytest

from tweval import contract
from tweval import env as ref_env


def test_reference_environment_doc_matches_generator_byte_for_byte():
    assert ref_env.REFERENCE_ENV_DOC_PATH.is_file(), (
        "docs/REFERENCE_ENVIRONMENT.md missing; run `uv run tw env doc --write`"
    )
    actual = ref_env.REFERENCE_ENV_DOC_PATH.read_text(encoding="utf-8")
    expected = ref_env.render_reference_environment_md()
    assert actual == expected
    assert "\u2014" not in actual


def test_pi_command_contains_all_canonical_flags():
    spec = ref_env.get_model_spec("lfm3")
    cmd = ref_env.build_pi_command(spec, Path("/tmp/agent"), "SYS")
    assert (
        cmd[:8]
        == [
            "pi",
            "--mode",
            "rpc",
            "--agent-dir",
            "/tmp/agent",
            "--provider",
            "llama.cpp",
            "--model",
            "LFM3-1.7B-Q4_K_M",
        ][:8]
    )
    joined = " ".join(cmd)
    for flag in (
        "--mode rpc",
        "--thinking off",
        "-nbt",
        "-ne",
        "-e builtin:mcp",
        "-e builtin:tool-search",
        "-ns",
        "-np",
        "-nc",
        "--no-themes",
        "-na",
        "--offline",
        "--no-session",
        "--system-prompt SYS",
    ):
        assert flag in joined


def test_system_prompt_injects_only_local_datetime_and_timezone():
    prompt = ref_env.render_system_prompt(
        now_iso="2026-01-06T11:30:00Z",
        timezone="Africa/Nairobi",
    )
    assert "Tuesday, 2026-01-06 14:30" in prompt
    assert "Africa/Nairobi" in prompt
    assert "draft" in prompt.lower()
    assert "tool_search" in prompt
    assert "@" not in prompt
    assert "\u2014" not in prompt


def test_mcp_json_uses_deferred_domain_noun_descriptions_and_bearer_header():
    payload = ref_env.build_mcp_json("http://127.0.0.1:8765", "ep-abc")
    assert payload["autoEnableCodemode"] is False
    servers = payload["mcpServers"]
    assert set(servers.keys()) == {s.key for s in contract.servers()}
    assert len(servers) == 9
    for key, entry in servers.items():
        assert entry["url"] == f"http://127.0.0.1:8765/{key}/mcp"
        assert entry["headers"] == {"Authorization": "Bearer ep-abc"}
        assert entry["exposure"] == "deferred"
        assert entry["description"] == ref_env.MCP_SERVER_DESCRIPTIONS[key]


def test_models_json_pins_thinking_off_sampling_params_and_trial_seeds():
    assert ref_env.TRIAL_SEEDS == (101, 202, 303)
    assert [ref_env.trial_seed(i) for i in range(1, 6)] == [101, 202, 303, 404, 505]
    with pytest.raises(ValueError):
        ref_env.trial_seed(0)

    lfm3_cfg = ref_env.build_models_json(ref_env.get_model_spec("lfm3"), seed=ref_env.trial_seed(1))
    lfm3_model = lfm3_cfg["providers"]["llama.cpp"]["models"][0]
    assert lfm3_model["reasoning"] is True
    assert lfm3_model["thinkingLevelMap"] == {"off": "off", "low": "low", "high": "high"}
    assert lfm3_model["compat"]["thinkingFormat"] == "chat-template"
    assert lfm3_model["compat"]["chatTemplateKwargs"] == {
        "enable_thinking": {"$var": "thinking.enabled"},
        "preserve_thinking": False,
    }
    assert lfm3_model["compat"]["supportsStore"] is False
    assert lfm3_model["compat"]["maxTokensField"] == "max_tokens"
    assert lfm3_model["samplingParams"] == {
        "temperature": 0.1,
        "top_p": 1.0,
        "top_k": 50,
        "repeat_penalty": 1.1,
        "seed": 101,
    }

    qwen4_cfg = ref_env.build_models_json(
        ref_env.get_model_spec("qwen4"),
        seed=ref_env.trial_seed(2),
    )
    qwen4_model = qwen4_cfg["providers"]["openrouter"]["models"][0]
    assert qwen4_model["reasoning"] is True
    assert qwen4_model["thinkingLevelMap"] == {"off": "none", "low": "low", "high": "high"}
    assert qwen4_model["compat"] == {
        "thinkingFormat": "openrouter",
        "supportsStrictMode": True,
        "sendSessionAffinityHeaders": True,
        "openRouterRouting": {
            "only": ["alibaba"],
            "allow_fallbacks": False,
            "require_parameters": True,
        },
    }
    assert qwen4_model["samplingParams"] == {
        "temperature": 0.7,
        "top_p": 0.8,
        "top_k": 20,
        "presence_penalty": 1.5,
        "seed": 202,
    }

    fallback_cfg = ref_env.build_models_json(
        ref_env.get_model_spec("qwen4"),
        seed=ref_env.trial_seed(3),
        use_openrouter_reasoning_disabled=True,
    )
    fb_model = fallback_cfg["providers"]["openrouter"]["models"][0]
    assert fb_model["samplingParamsByThinkingLevel"] == {"off": {"reasoning": {"enabled": False}}}
    assert fb_model["samplingParams"]["seed"] == 303
