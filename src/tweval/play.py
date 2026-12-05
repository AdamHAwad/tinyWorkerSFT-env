"""Play one task by hand: you type the prompt into Pi, the agent acts, the verifier decides.

The session uses the reference environment exactly, with one difference: Pi runs in its
normal interactive mode instead of RPC mode so a person can use it, and it records the
session so the replies can be graded afterwards.

Because nothing observes the world between turns of an interactive session, the turn-1
no-change guard that some multi-turn tasks carry is not applied here. `tw run` applies it.
"""

from __future__ import annotations

import copy
import json
import subprocess
import tempfile
from collections.abc import Callable, Sequence
from pathlib import Path

import httpx

from tweval import env as ref_env
from tweval.mock.app import EpisodeStore, MockHost, WorldFactory
from tweval.runner import build_subprocess_env
from tweval.state import AuditEntry
from tweval.suite.schema import EvalContext, TaskDef, Verdict, evaluate_task


def interactive_pi_command(
    spec: ref_env.ModelSpec, agent_dir: Path, system_prompt: str, session_dir: Path
) -> list[str]:
    """The reference Pi command, interactive and recorded instead of RPC and ephemeral."""
    reference = ref_env.build_pi_command(spec, agent_dir, system_prompt)
    mode_at = reference.index("--mode")
    kept = reference[:mode_at] + reference[mode_at + 2 :]
    kept.remove("--no-session")
    return [*kept, "--session-dir", str(session_dir)]


def read_replies(session_dir: Path) -> list[str]:
    """The assistant's last text reply to each user message, from Pi's saved session."""
    replies: list[str] = []
    for path in sorted(session_dir.rglob("*.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            message = json.loads(line).get("message") or {}
            content = message.get("content")
            blocks = content if isinstance(content, list) else []
            text = "".join(
                block.get("text", "")
                for block in blocks
                if isinstance(block, dict) and block.get("type") == "text"
            ).strip()
            if message.get("role") == "user":
                replies.append("")
            elif message.get("role") == "assistant" and text and replies:
                replies[-1] = text
    return replies


def play(
    task: TaskDef,
    *,
    model_alias: str,
    world_factory: WorldFactory,
    announce: Callable[[Sequence[str]], None],
) -> Verdict:
    """Run one interactive Pi session for `task` and return the verifier's verdict.

    `announce` receives the task's rendered prompts just before Pi starts, so the caller
    can show the person what to type.
    """
    spec = ref_env.get_model_spec(model_alias)
    with (
        MockHost(store=EpisodeStore(world_factory=world_factory)) as host,
        httpx.Client(base_url=host.base_url, timeout=30.0) as http,
    ):
        created = http.post("/_episodes", json={"persona": task.persona}).raise_for_status()
        episode_id = str(created.json()["episode_id"])
        world = host.store.get(episode_id)
        if world is None:
            raise RuntimeError(f"mock did not create episode {episode_id}")
        initial, symbols = world.clone(), copy.deepcopy(world.symbols)
        announce(task.render_turns(initial, symbols))

        with tempfile.TemporaryDirectory(prefix="tweval-play-") as tmp:
            agent_dir, session_dir = Path(tmp) / "agent", Path(tmp) / "sessions"
            ref_env.write_episode_agent_dir(
                agent_dir,
                model_spec=spec,
                mock_base_url=host.base_url,
                episode_id=episode_id,
                seed=ref_env.trial_seed(1),
            )
            ref_env.PI_WORKING_DIRECTORY.mkdir(parents=True, exist_ok=True)
            system_prompt = ref_env.render_system_prompt(
                now_iso=world.account.now_iso, timezone=world.account.timezone
            )
            subprocess.run(
                interactive_pi_command(spec, agent_dir, system_prompt, session_dir),
                cwd=ref_env.PI_WORKING_DIRECTORY,
                env={**build_subprocess_env(spec), "PI_CODING_AGENT_DIR": str(agent_dir)},
                check=False,
            )
            replies = read_replies(session_dir)

        snapshot = http.get(f"/_episodes/{episode_id}/snapshot").raise_for_status().json()
        final = host.store.get(episode_id)
        if final is None:
            raise RuntimeError(f"episode {episode_id} disappeared from the mock")
        context = EvalContext(
            initial_state=initial,
            final_state=final.clone(),
            symbols=symbols,
            final_reply=replies[-1] if replies else "",
            turn_replies=replies,
            audit_log=[AuditEntry(**entry) for entry in snapshot.get("audit_log", [])],
        )
    return evaluate_task(task, context)
