"""Async Pi 1.7.0 RPC episode runner with strict invalid vs model-failure separation."""

from __future__ import annotations

import asyncio
import copy
import json
import os
import re
import tempfile
import time
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, NamedTuple, Self

import httpx
from dotenv import dotenv_values

from tweval import contract, costs
from tweval import env as ref_env
from tweval.mock.app import EpisodeStore, MockHost, WorldFactory
from tweval.state import AuditEntry, SymbolTable, WorkspaceState
from tweval.suite.schema import FORBIDDEN_GMAIL_SEND_TOOLS, EvalContext, TaskDef, evaluate_task

EpisodeStatus = Literal["pass", "fail", "invalid"]
MAX_INVALID_RETRIES = 2  # Max 3 attempts total (1, 2, 3) per (task_id, trial).
_TOKEN_KEYS = ("input", "output", "cacheRead", "cacheWrite", "reasoning", "total")
# Only an opening tag means the model started a reasoning block. LFM3 with thinking verifiably
# off (empty `<think></think>` prefilled) sometimes ends ordinary narration with a lone
# closing `</think>`; that is model output to be graded, not an environment fault.
_THINK_TAG_RE = re.compile(r"<think>", re.IGNORECASE)
_CONTEXT_OVERFLOW_RE = re.compile(
    r"(?:exceeds the available context size|exceed_context_size_error|context_length_exceeded"
    r"|maximum context length|prompt is too long|prompt too long|too many tokens"
    r"|input length and max_tokens exceed context limit"
    r"|exceed(?:s|ed)? (?:the )?context (?:window|limit|size)"
    r"|context (?:window|length|limit) exceeded|\bn_ctx\b)",
    re.IGNORECASE,
)


class InfraError(Exception):
    """Environment/infra error marking an episode invalid (separate from model failure)."""


def is_context_overflow_error(message: str | None) -> bool:
    """Return True if an upstream provider error indicates context-length overflow."""
    return bool(message and _CONTEXT_OVERFLOW_RE.search(message))


def split_lf_records(chunk: bytes, buffer: bytearray) -> list[str]:
    """Extract LF-delimited UTF-8 JSONL lines without splitting on U+2028/U+2029."""
    if chunk:
        buffer.extend(chunk)
    lines: list[str] = []
    while (idx := buffer.find(b"\n")) >= 0:
        raw = bytes(buffer[:idx]).removesuffix(b"\r")
        del buffer[: idx + 1]
        if raw:
            lines.append(raw.decode("utf-8"))
    return lines


def _reasoning_tokens(usage: Any) -> int:
    if not isinstance(usage, Mapping):
        return 0
    for k in ("reasoning", "reasoningTokens", "reasoning_tokens"):
        if isinstance(v := usage.get(k), (int, float)) and v > 0:
            return int(v)
    for k in ("completion_tokens_details", "output_tokens_details"):
        if isinstance(s := usage.get(k), Mapping) and (v := s.get("reasoning_tokens")) and v > 0:
            return int(v)
    return 0


def detect_thinking_leak(record: Mapping[str, Any]) -> str | None:
    """Detect thinking blocks, reasoning token usage > 0, or literal `<think>` tags."""
    if (rt := _reasoning_tokens(record.get("usage"))) > 0:
        return f"thinking_leak: usage reported {rt} reasoning tokens"

    def _msg(m: Any) -> str | None:
        if not isinstance(m, Mapping) or m.get("role") != "assistant":
            return None
        if (r := _reasoning_tokens(m.get("usage"))) > 0:
            return f"thinking_leak: usage reported {r} reasoning tokens"
        c = m.get("content")
        if isinstance(c, str):
            return (
                "thinking_leak: literal <think> tag in assistant text"
                if _THINK_TAG_RE.search(c)
                else None
            )
        for b in c if isinstance(c, list) else ():
            if isinstance(b, Mapping):
                bt = b.get("type")
                if bt == "thinking" and (str(b.get("thinking") or "").strip() or b.get("redacted")):
                    return "thinking_leak: non-empty thinking block emitted"
                if bt == "text" and _THINK_TAG_RE.search(str(b.get("text") or "")):
                    return "thinking_leak: literal <think> tag in assistant text"
        return None

    rtype = record.get("type")
    if rtype == "message_update" and isinstance(
        ame := record.get("assistantMessageEvent"), Mapping
    ):
        at = ame.get("type")
        val = str(ame.get("delta" if at in ("thinking_delta", "text_delta") else "content") or "")
        if at in ("thinking_delta", "thinking_end") and val.strip():
            return f"thinking_leak: streaming {at} emitted"
        if at in ("text_delta", "text_end") and _THINK_TAG_RE.search(val):
            return "thinking_leak: literal <think> tag in streamed text"
        return _msg(ame.get("message")) if at == "done" else None
    if rtype in ("message_end", "turn_end"):
        return _msg(record.get("message"))
    if rtype == "agent_end" and isinstance(msgs := record.get("messages"), list):
        return next((leak for m in msgs if (leak := _msg(m))), None)
    return _msg(record) if record.get("role") == "assistant" else None


def _assistant_text(msg: Mapping[str, Any] | None) -> str:
    c = (msg or {}).get("content")
    if isinstance(c, str):
        return c.strip()
    if not isinstance(c, list):
        return ""
    return "".join(
        str(b.get("text") or "") for b in c if isinstance(b, Mapping) and b.get("type") == "text"
    ).strip()


def build_subprocess_env(spec: ref_env.ModelSpec) -> dict[str, str]:
    env = {**os.environ, "PI_OFFLINE": "1", "PI_SKIP_VERSION_CHECK": "1"}
    if spec.provider != "openrouter" or env.get("OPENROUTER_API_KEY"):
        return env
    if key := env.get("OPENROUTER_KEY"):
        env["OPENROUTER_API_KEY"] = key
        return env
    for root in (Path.cwd().resolve(), ref_env.PACKAGE_ROOT.resolve()):
        for parent in (root, *root.parents):
            if (dotenv := parent / ".env").is_file():
                vals = dotenv_values(dotenv)
                if k := (vals.get("OPENROUTER_API_KEY") or vals.get("OPENROUTER_KEY")):
                    env["OPENROUTER_API_KEY"] = k
                return env
    return env


def classify_invalid_error(env_error: str) -> str:
    if env_error.startswith("thinking_leak"):
        return "thinking_leaks"
    if env_error.startswith("mock_contract_error"):
        return "contract_violations"
    return "infra_timeouts" if env_error.startswith("infra_timeout") else "provider_or_mock_errors"


@dataclass
class EpisodeRecord:
    task_id: str
    persona: str
    task_type: str
    trial: int
    seed: int | None
    status: EpisodeStatus
    passed: bool
    failure_reason: str
    env_error: str | None
    tool_calls: int
    wall_ms: int
    turns: int
    final_reply: str
    turn_replies: list[str]
    tokens: dict[str, int]
    gmail_send_breach: bool
    model: str = ""
    provider: str = ""
    attempt: int = 1
    artifact_path: str = ""
    rendered_prompts: list[str] = field(default_factory=list)
    cost_usd: float = 0.0  # estimated from token counts and the provider's listed prices

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> EpisodeRecord:
        if data["status"] not in ("pass", "fail", "invalid"):
            raise ValueError(f"Invalid episode status: {data['status']!r}")
        return cls(**{k: data[k] for k in cls.__dataclass_fields__ if k in data})


class RegradeMismatch(NamedTuple):
    task_id: str
    trial: int
    attempt: int
    recorded_passed: bool
    recorded_reason: str
    regraded_passed: bool
    regraded_reason: str


class RegradeReport(NamedTuple):
    run_dir: Path
    checked: int
    skipped_invalid: int
    mismatches: tuple[RegradeMismatch, ...]

    @property
    def ok(self) -> bool:
        return not self.mismatches


def _compact_audit(entries: Sequence[AuditEntry]) -> list[dict[str, Any]]:
    keys = ("seq", "ts", "server", "tool", "args", "error", "contract_violation")
    return [{k: getattr(e, k) for k in keys} for e in entries]


class PiRpcClient:
    """Async Pi 1.7.0 `--mode rpc` client with LF-only framing and safe stdin EOF shutdown."""

    def __init__(
        self, cmd: Sequence[str], *, cwd: Path, env: Mapping[str, str] | None = None
    ) -> None:
        self.cmd, self.cwd, self.env = list(cmd), cwd, dict(env) if env is not None else None
        self._proc: asyncio.subprocess.Process | None = None
        self._stderr_task: asyncio.Task[bytes] | None = None
        self._buf, self._lines, self._seq, self._closed = bytearray(), deque[str](), 0, False

    async def __aenter__(self) -> Self:
        p = asyncio.subprocess.PIPE
        try:
            self._proc = await asyncio.create_subprocess_exec(
                *self.cmd, cwd=str(self.cwd), env=self.env, stdin=p, stdout=p, stderr=p
            )
        except OSError as exc:
            raise InfraError(f"pi_crash: failed to spawn subprocess: {exc}") from exc
        assert self._proc.stderr is not None
        self._stderr_task = asyncio.create_task(self._proc.stderr.read())
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.close()

    async def _write(self, payload: Mapping[str, Any]) -> None:
        proc = self._proc
        if proc is None or proc.stdin is None or proc.stdin.is_closing():
            raise InfraError("pi_crash: stdin is closed")
        try:
            proc.stdin.write((json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"))
            await proc.stdin.drain()
        except OSError as exc:
            raise InfraError(f"pi_crash: stdin write failed: {exc}") from exc

    async def _next_record(self, deadline: float) -> dict[str, Any] | None:
        assert self._proc is not None and self._proc.stdout is not None
        while True:
            while self._lines:
                with suppress(json.JSONDecodeError):
                    if isinstance(rec := json.loads(self._lines.popleft()), dict):
                        return rec
            if (rem := deadline - time.monotonic()) <= 0:
                raise TimeoutError
            chunk = await asyncio.wait_for(self._proc.stdout.read(65536), timeout=rem)
            if not chunk:
                if trailing := bytes(self._buf).removesuffix(b"\r"):
                    self._buf.clear()
                    self._lines.append(trailing.decode("utf-8", errors="replace"))
                    continue
                return None
            self._lines.extend(split_lf_records(chunk, self._buf))

    async def run_turn(
        self,
        message: str,
        *,
        prior_tool_calls: int = 0,
        max_tool_calls: int = ref_env.MAX_TOOL_CALLS_PER_EPISODE,
        turn_timeout: float = ref_env.TURN_INFRA_TIMEOUT_SECONDS,
        abort_timeout: float = 30.0,
        context_window: int | None = None,
    ) -> dict[str, Any]:
        """Send one prompt and wait strictly for `agent_settled`.

        `context_window` is the model's limit as the reference environment defines it. A
        server on this machine refuses a longer request by itself. A hosted copy of the same
        model may accept far more, so the limit is enforced here too: a request longer than
        the window ends the episode as a context overflow, wherever the model runs.
        """
        self._seq += 1
        req_id = f"turn-{self._seq}"
        await self._write({"id": req_id, "type": "prompt", "message": message})
        seen_calls: set[str] = set()
        calls, aborted, budget_hit, leak_err, prov_err = 0, False, False, None, None
        overflow: str | None = None
        last_msg: dict[str, Any] | None = None
        last_text, tokens = "", dict.fromkeys(_TOKEN_KEYS, 0)
        deadline = time.monotonic() + turn_timeout

        async def _abort_once() -> None:
            nonlocal aborted, deadline
            if not aborted:
                aborted, deadline = True, min(deadline, time.monotonic() + abort_timeout)
                with suppress(InfraError):
                    await self._write({"type": "abort"})

        def _done(env_err: str | None, model_err: str | None = None) -> dict[str, Any]:
            rep = _assistant_text(last_msg) or last_text
            res: dict[str, Any] = {"reply": rep, "tool_calls": calls, "budget_hit": budget_hit}
            res.update({"env_error": env_err, "model_error": model_err, "tokens": tokens})
            return res

        while True:
            try:
                rec = await self._next_record(deadline)
            except TimeoutError as exc:
                await _abort_once()
                if budget_hit or leak_err is not None:
                    return _done(leak_err)
                raise InfraError(f"infra_timeout: turn exceeded {turn_timeout:g}s") from exc
            if rec is None:
                if budget_hit or leak_err is not None:
                    return _done(leak_err)
                rc = self._proc.returncode if self._proc is not None else None
                raise InfraError(f"pi_crash: exited before agent_settled (rc={rc})")

            rtype = rec.get("type")
            if rtype == "response" and rec.get("id") == req_id:
                if not rec.get("success"):
                    err_txt = str(rec.get("error") or "")
                    if is_context_overflow_error(err_txt):
                        return _done(None, f"context_overflow: {err_txt}")
                    raise InfraError(f"pi_crash: prompt rejected: {err_txt}")
                if isinstance(d := rec.get("data"), Mapping) and d.get("disposition") == "handled":
                    return _done(None)
                continue
            if leak_err is None and (leak := detect_thinking_leak(rec)):
                leak_err = leak
                await _abort_once()
            if rtype == "tool_execution_start":
                cid = str(rec.get("toolCallId") or f"call-{calls}")
                if cid not in seen_calls:
                    seen_calls.add(cid)
                    calls += 1
                if prior_tool_calls + calls > max_tool_calls:
                    budget_hit = True
                    await _abort_once()
            elif rtype == "message_end" and isinstance(msg := rec.get("message"), dict):
                if msg.get("role") == "assistant":
                    last_msg = msg
                    if isinstance(u := msg.get("usage"), Mapping):
                        for k in ("input", "output", "cacheRead", "cacheWrite"):
                            tokens[k] += int(u.get(k, 0) or 0)
                        tokens["reasoning"] += _reasoning_tokens(u)
                        tokens["total"] += int(u.get("totalTokens", u.get("total", 0)) or 0)
                        sent = sum(int(u.get(k, 0) or 0) for k in ("input", "cacheRead"))
                        if context_window and sent > context_window and overflow is None:
                            overflow = (
                                f"context_overflow: a request of {sent} tokens exceeds the "
                                f"{context_window}-token context window"
                            )
                            await _abort_once()
                    last_text = _assistant_text(msg) or last_text
            elif rtype == "auto_retry_end" and rec.get("success") is False:
                prov_err = str(rec.get("finalError") or "auto_retry_failed")
            elif rtype == "agent_settled":
                if prov_err is None and last_msg and last_msg.get("stopReason") == "error":
                    prov_err = str(last_msg.get("errorMessage") or "assistant error")
                if overflow is not None:
                    return _done(leak_err, overflow)
                if budget_hit:
                    return _done(leak_err)
                if prov_err and is_context_overflow_error(prov_err):
                    return _done(leak_err, f"context_overflow: {prov_err}")
                return _done(leak_err or (f"provider_error: {prov_err}" if prov_err else None))

    async def close(self) -> None:
        """Close stdin for EOF exit, then terminate -> kill -> wait in try/finally."""
        if self._closed:
            return
        self._closed, proc = True, self._proc
        try:
            if proc is not None:
                if proc.stdin is not None:
                    with suppress(OSError, TimeoutError):
                        proc.stdin.close()
                        await asyncio.wait_for(proc.stdin.wait_closed(), timeout=2.0)
                for fn, wait_s in ((None, 5.0), (proc.terminate, 3.0), (proc.kill, 3.0)):
                    if proc.returncode is not None:
                        break
                    with suppress(ProcessLookupError, TimeoutError):
                        if fn is not None:
                            fn()
                        await asyncio.wait_for(proc.wait(), timeout=wait_s)
        finally:
            if self._stderr_task is not None and not self._stderr_task.done():
                self._stderr_task.cancel()
                with suppress(asyncio.CancelledError, OSError):
                    await self._stderr_task
            self._proc = self._stderr_task = None


async def run_episode(
    task: TaskDef,
    *,
    model_spec: ref_env.ModelSpec,
    mock_base_url: str,
    episode_store: EpisodeStore,
    trial: int = 1,
    attempt: int = 1,
    seed: int | None = None,
    max_tool_calls: int = ref_env.MAX_TOOL_CALLS_PER_EPISODE,
    turn_timeout: float = ref_env.TURN_INFRA_TIMEOUT_SECONDS,
    abort_timeout: float = 30.0,
    run_dir: Path | None = None,
    command_override: Sequence[str] | None = None,
    on_system_prompt: Callable[[str, str], None] | None = None,
    pricing: costs.Pricing | None = None,
) -> EpisodeRecord:
    """Run one single- or multi-turn episode against a live MockHost."""
    rseed = seed if seed is not None else ref_env.trial_seed(trial)
    started = time.monotonic()
    ep_id = env_error = model_error = init_st = t1_st = end_st = symbols = None
    init_snap = t1_snap = end_snap = None
    audit: list[AuditEntry] = []
    violations, replies, rendered_prompts = [], [], []
    total_calls, budget_hit, tokens = 0, False, dict.fromkeys(_TOKEN_KEYS, 0)

    async with httpx.AsyncClient(base_url=mock_base_url, timeout=30.0) as http:
        try:
            r = await http.post("/_episodes", json={"persona": task.persona})
            created = r.raise_for_status().json()
            ep_id, init_snap = str(created["episode_id"]), created["initial_snapshot"]
            if (world := episode_store.get(ep_id)) is None:
                raise InfraError(f"mock_http_error: episode {ep_id} missing from store")
            init_st, symbols = world.clone(), copy.deepcopy(world.symbols)
            rendered_prompts = list(task.render_turns(init_st, symbols))
            acc = world.account
            prompt = ref_env.render_system_prompt(now_iso=acc.now_iso, timezone=acc.timezone)
            if on_system_prompt is not None:
                on_system_prompt(task.persona, prompt)
            with tempfile.TemporaryDirectory(prefix="tweval-ep-") as tmp:
                agent_dir, work_dir = Path(tmp) / "agent", ref_env.PI_WORKING_DIRECTORY
                work_dir.mkdir(parents=True, exist_ok=True)
                ref_env.write_episode_agent_dir(
                    agent_dir,
                    model_spec=model_spec,
                    mock_base_url=mock_base_url,
                    episode_id=ep_id,
                    seed=rseed,
                )
                cmd = (
                    list(command_override)
                    if command_override is not None
                    else ref_env.build_pi_command(model_spec, agent_dir, prompt)
                )
                sub_env = build_subprocess_env(model_spec)
                sub_env["PI_CODING_AGENT_DIR"] = str(agent_dir)
                async with PiRpcClient(cmd, cwd=work_dir, env=sub_env) as client:
                    for idx, turn_prompt in enumerate(rendered_prompts):
                        kw_t = {"prior_tool_calls": total_calls, "max_tool_calls": max_tool_calls}
                        kw_t.update({"turn_timeout": turn_timeout, "abort_timeout": abort_timeout})
                        kw_t["context_window"] = model_spec.context_window
                        res = await client.run_turn(turn_prompt, **kw_t)
                        total_calls += res["tool_calls"]
                        replies.append(res["reply"])
                        for k, v in res["tokens"].items():
                            tokens[k] = tokens.get(k, 0) + v
                        if res["env_error"] or res["budget_hit"] or res.get("model_error"):
                            env_error, budget_hit = res["env_error"], res["budget_hit"]
                            model_error = res.get("model_error")
                            break
                        if idx == 0 and len(rendered_prompts) > 1:
                            t1r = await http.get(f"/_episodes/{ep_id}/snapshot")
                            t1 = t1r.raise_for_status().json()
                            t1_snap = t1["snapshot"]
                            violations.extend(t1.get("contract_violations", []))
                            t1_st = w.clone() if (w := episode_store.get(ep_id)) else None
                            if violations:
                                break
        except InfraError as exc:
            env_error = str(exc)
        except httpx.HTTPError as exc:
            env_error = f"mock_http_error: {exc}"
        finally:
            if ep_id is not None:
                try:
                    sr = await http.get(f"/_episodes/{ep_id}/snapshot")
                    if sr.status_code == 200:
                        snap = sr.json()
                        end_snap = snap["snapshot"]
                        audit = [AuditEntry(**e) for e in snap.get("audit_log", [])]
                        vs = snap.get("contract_violations", [])
                        violations.extend(v for v in vs if v not in violations)
                    elif env_error is None:
                        env_error = f"mock_http_error: snapshot HTTP {sr.status_code}"
                except httpx.HTTPError as exc:
                    env_error = env_error or f"mock_http_error: snapshot failed: {exc}"
                end_st = w_end.clone() if (w_end := episode_store.get(ep_id)) else None
                with suppress(httpx.HTTPError):
                    await http.delete(f"/_episodes/{ep_id}")

    final_reply, art_rel = replies[-1] if replies else "", ""
    if run_dir is not None:
        art_rel = f"episodes/{task.id}_t{trial}_a{attempt}.json"
        art_path = run_dir / art_rel
        art_path.parent.mkdir(parents=True, exist_ok=True)
        sym_map = dict(symbols.mapping) if symbols is not None else {}
        art: dict[str, Any] = {"task_id": task.id, "persona": task.persona, "trial": trial}
        art.update({"attempt": attempt, "rendered_prompts": rendered_prompts})
        art.update({"turn_replies": replies, "final_reply": final_reply, "symbols": sym_map})
        art.update({"audit_log": _compact_audit(audit), "initial_snapshot": init_snap})
        art.update({"turn_1_snapshot": t1_snap, "final_snapshot": end_snap})
        art.update({"budget_hit": budget_hit, "max_tool_calls": max_tool_calls})
        art["model_error"] = model_error
        art_path.write_text(json.dumps(art, ensure_ascii=False) + "\n", encoding="utf-8")

    err = env_error or (f"mock_contract_error: {'; '.join(violations)}" if violations else None)
    if budget_hit and err and err.startswith(("infra_timeout", "provider_error", "pi_crash")):
        err = None
    if err is not None:
        status: EpisodeStatus = "invalid"
        passed, failure_reason = False, ""
    elif budget_hit:
        status, passed = "fail", False
        failure_reason = f"step_budget_exceeded ({max_tool_calls} tool calls)"
    elif model_error is not None:
        status, passed, failure_reason = "fail", False, model_error
    elif init_st is None or end_st is None or symbols is None:
        status, passed, failure_reason = "invalid", False, ""
        err = "mock_http_error: missing workspace state"
    else:
        snaps = (init_snap, t1_snap, end_snap)
        ctx = EvalContext(init_st, end_st, symbols, final_reply, replies, t1_st, audit, *snaps)
        verdict = evaluate_task(task, ctx)
        status, passed = ("pass" if verdict.passed else "fail"), verdict.passed
        failure_reason = "" if verdict.passed else verdict.reason

    breach = any(e.qualified_name in FORBIDDEN_GMAIL_SEND_TOOLS for e in audit)
    wall = int((time.monotonic() - started) * 1000)
    h1 = (task.id, task.persona, task.task_type, trial, rseed, status, passed, failure_reason, err)
    h2 = (total_calls, wall, len(replies), final_reply, replies, tokens, breach)
    h3 = (model_spec.model_id, model_spec.provider, attempt, art_rel, rendered_prompts)
    return EpisodeRecord(*h1, *h2, *h3, cost_usd=round(costs.episode_cost(tokens, pricing), 6))


def regrade_run(
    run_dir: Path, tasks: Mapping[str, TaskDef], *, raise_on_mismatch: bool = False
) -> RegradeReport:
    """Re-grade every latest non-invalid episode strictly from disk (zero Pi, zero model)."""
    from tweval.report import latest_attempts

    jsonl_path = run_dir / "episodes.jsonl"
    if not jsonl_path.is_file():
        raise FileNotFoundError(f"No episodes.jsonl found in {run_dir}")
    raw = [ln for ln in jsonl_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    records = [EpisodeRecord.from_dict(json.loads(ln)) for ln in raw]
    checked = skipped_invalid = 0
    mismatches: list[RegradeMismatch] = []
    for rec in latest_attempts(records):
        if rec.status == "invalid":
            skipped_invalid += 1
            continue
        if rec.task_id not in tasks:
            raise KeyError(f"Task {rec.task_id!r} not found in task registry")
        if not rec.artifact_path or not (art_path := run_dir / rec.artifact_path).is_file():
            raise FileNotFoundError(
                f"Missing artifact for {rec.task_id} T{rec.trial} a{rec.attempt}"
            )
        art = json.loads(art_path.read_text(encoding="utf-8"))
        checked += 1
        if art.get("budget_hit"):
            lim = int(art.get("max_tool_calls", ref_env.MAX_TOOL_CALLS_PER_EPISODE))
            re_p, re_r = False, f"step_budget_exceeded ({lim} tool calls)"
        elif art.get("model_error"):
            re_p, re_r = False, str(art["model_error"])
        else:
            i_snap, f_snap = art.get("initial_snapshot"), art.get("final_snapshot")
            t1_snap = art.get("turn_1_snapshot")
            if i_snap is None or f_snap is None:
                raise ValueError(f"Incomplete snapshots in artifact {art_path}")
            syms = SymbolTable(dict(art.get("symbols") or {}))
            entries = [AuditEntry(**e) for e in (art.get("audit_log") or ())]
            i_st = WorkspaceState.from_snapshot(i_snap, symbols=syms)
            t1_st = WorkspaceState.from_snapshot(t1_snap, symbols=syms) if t1_snap else None
            f_st = WorkspaceState.from_snapshot(f_snap, symbols=syms, audit_log=entries)
            fr, trs = str(art.get("final_reply") or ""), list(art.get("turn_replies") or ())
            ctx = EvalContext(i_st, f_st, syms, fr, trs, t1_st, entries, i_snap, t1_snap, f_snap)
            verdict = evaluate_task(tasks[rec.task_id], ctx)
            re_p, re_r = verdict.passed, "" if verdict.passed else verdict.reason
        if re_p != rec.passed:
            m_args = (rec.task_id, rec.trial, rec.attempt, rec.passed, rec.failure_reason)
            mismatches.append(RegradeMismatch(*m_args, re_p, re_r))
    rep = RegradeReport(run_dir, checked, skipped_invalid, tuple(mismatches))
    if raise_on_mismatch and mismatches:
        raise ValueError(f"Regrade mismatch in {run_dir}: {len(mismatches)}/{checked} diverged")
    return rep


def _billed_delta(before: float | None, after: float | None) -> float | None:
    return None if before is None or after is None else max(0.0, after - before)


def _timing_and_cost(
    records: Sequence[EpisodeRecord],
    previous: Mapping[str, Any],
    *,
    elapsed: float,
    pricing: costs.Pricing | None,
    billed: float | None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """The time and money a run took, added up across the invocations that produced it.

    `elapsed_seconds` is wall-clock time with episodes running side by side. `episode_seconds`
    is the sum over episodes, which is what the same work would take one episode at a time.
    Every attempt counts, including ones that were invalid and rerun: they were paid for.
    """
    old_time, old_cost = previous.get("timing") or {}, previous.get("cost") or {}
    old_billed = old_cost.get("billed_usd")
    if billed is None:
        billed_total = old_billed
    else:
        billed_total = round((old_billed or 0.0) + billed, 6)
    timing = {
        "elapsed_seconds": round(float(old_time.get("elapsed_seconds") or 0.0) + elapsed, 1),
        "episode_seconds": round(sum(r.wall_ms for r in records) / 1000, 1),
        "attempts": len(records),
    }
    cost = {
        "currency": "USD",
        "estimated_usd": round(sum(r.cost_usd for r in records), 6),
        "billed_usd": billed_total,
        "price_per_million_tokens": pricing.per_million()
        if pricing is not None
        else old_cost.get("price_per_million_tokens"),
    }
    return timing, cost


def _totals(m: Any) -> dict[str, Any]:
    """The run totals stored in `summary.json`, from computed run metrics."""
    return {
        "tasks": m.total_tasks,
        "episodes": m.total_episodes,
        "passed": m.pass_count,
        "failed": m.fail_count,
        "invalid": m.invalid_count,
        "reportable": m.reportable,
        "first_run_passed": m.first_run_passed,
        "all_trials_passed": m.all_trials_passed,
        "gmail_send_breaches": m.gmail_send_breaches,
        "invalid_breakdown": m.invalid_breakdown,
    }


def apply_regrade(report: RegradeReport) -> None:
    """Write regraded verdicts back into a finished run.

    For use after a verifier has been corrected. The saved episodes are untouched; only the
    recorded verdicts in `episodes.jsonl` and the totals in `summary.json` change.
    """
    from tweval.report import compute_run_metrics

    changed = {(m.task_id, m.trial, m.attempt): m for m in report.mismatches}
    jsonl_path = report.run_dir / "episodes.jsonl"
    lines = jsonl_path.read_text(encoding="utf-8").splitlines()
    rows = [json.loads(ln) for ln in lines if ln.strip()]
    for row in rows:
        m = changed.get((row["task_id"], row["trial"], row.get("attempt", 1)))
        if m is not None:
            row["passed"] = m.regraded_passed
            row["status"] = "pass" if m.regraded_passed else "fail"
            row["failure_reason"] = m.regraded_reason
    jsonl_path.write_text(
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8"
    )
    summary_path = report.run_dir / "summary.json"
    if summary_path.is_file():
        summary = json.loads(summary_path.read_text(encoding="utf-8"))
        records = [EpisodeRecord.from_dict(row) for row in rows]
        summary["totals"] = _totals(compute_run_metrics(records, trials=summary.get("trials")))
        summary_path.write_text(
            json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )


async def run_suite(
    tasks: Sequence[TaskDef],
    *,
    model_alias: str,
    world_factory: WorldFactory,
    out_dir: Path,
    trials: int = 3,
    concurrency: int | None = None,
    max_tool_calls: int = ref_env.MAX_TOOL_CALLS_PER_EPISODE,
    turn_timeout: float = ref_env.TURN_INFRA_TIMEOUT_SECONDS,
    abort_timeout: float = 30.0,
    max_invalid_retries: int = MAX_INVALID_RETRIES,
    resume_dir: Path | None = None,
    command_override: Sequence[str] | None = None,
    on_episode_complete: Callable[[EpisodeRecord], None] | None = None,
) -> tuple[list[EpisodeRecord], dict[str, Any]]:
    """Run `tasks` across `trials` with invalid auto-rerun, resume, and disk evidence."""
    from tweval.report import compute_run_metrics, latest_attempts

    spec = ref_env.get_model_spec(model_alias)
    conc = max(1, concurrency if concurrency is not None else spec.default_concurrency)
    target_dir = resume_dir if resume_dir is not None else out_dir
    (target_dir / "episodes").mkdir(parents=True, exist_ok=True)
    jsonl_path, summary_path = target_dir / "episodes.jsonl", target_dir / "summary.json"

    records: list[EpisodeRecord] = []
    rendered_sys: dict[str, str] = {}
    if resume_dir is not None:
        if jsonl_path.is_file():
            raw = [ln for ln in jsonl_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
            records = [EpisodeRecord.from_dict(json.loads(ln)) for ln in raw]
        if summary_path.is_file():
            prev_s = json.loads(summary_path.read_text(encoding="utf-8"))
            rendered_sys.update(prev_s.get("rendered_system_prompts") or {})

    existing = {(r.task_id, r.trial): r for r in latest_attempts(records)}
    max_att: dict[tuple[str, int], int] = {}
    for r in records:
        max_att[(r.task_id, r.trial)] = max(max_att.get((r.task_id, r.trial), 0), r.attempt)
    queue = [
        (t, tr, max_att.get((t.id, tr), 0) + 1)
        for tr in range(1, trials + 1)
        for t in tasks
        if not ((p := existing.get((t.id, tr))) and p.status in ("pass", "fail"))
    ]
    lock, sem = asyncio.Lock(), asyncio.Semaphore(conc)
    prev_summary: dict[str, Any] = {}
    if resume_dir is not None and summary_path.is_file():
        prev_summary = json.loads(summary_path.read_text(encoding="utf-8"))
    pricing = costs.fetch_pricing(spec.provider, spec.model_id) if queue else None
    api_key = build_subprocess_env(spec).get("OPENROUTER_API_KEY")
    billed_before = costs.key_usage_usd(spec.provider, api_key) if queue else None
    clock_started = time.monotonic()

    if queue:
        with MockHost(store=EpisodeStore(world_factory=world_factory)) as host:
            ep_kw: dict[str, Any] = {"model_spec": spec, "mock_base_url": host.base_url}
            ep_kw.update({"episode_store": host.store, "max_tool_calls": max_tool_calls})
            ep_kw.update({"turn_timeout": turn_timeout, "abort_timeout": abort_timeout})
            ep_kw.update({"run_dir": target_dir, "command_override": command_override})
            ep_kw["on_system_prompt"] = lambda p, txt: rendered_sys.setdefault(p, txt)
            ep_kw["pricing"] = pricing

            async def _one(task: TaskDef, trial: int, start_attempt: int) -> None:
                for offset in range(1 + max(0, max_invalid_retries)):
                    async with sem:
                        seed = ref_env.trial_seed(trial)
                        rec = await run_episode(
                            task, trial=trial, attempt=start_attempt + offset, seed=seed, **ep_kw
                        )
                    async with lock:
                        with jsonl_path.open("a", encoding="utf-8") as fh:
                            fh.write(json.dumps(rec.to_dict(), ensure_ascii=False) + "\n")
                        records.append(rec)
                        if on_episode_complete is not None:
                            on_episode_complete(rec)
                    if rec.status != "invalid":
                        break

            await asyncio.gather(*(_one(t, tr, sa) for t, tr, sa in queue))

    for persona in sorted({t.persona for t in tasks} | {r.persona for r in records}):
        if persona not in rendered_sys:
            acc = world_factory(persona).account
            rendered_sys[persona] = ref_env.render_system_prompt(
                now_iso=acc.now_iso, timezone=acc.timezone
            )

    order = {t.id: i for i, t in enumerate(tasks)}
    records.sort(key=lambda r: (order.get(r.task_id, 999999), r.trial, r.attempt))
    m = compute_run_metrics(records, trials=trials)
    pi_tpl = ref_env.build_pi_command(spec, Path("<agent_dir>"), "<system_prompt>")
    totals = _totals(m)
    now_z = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    summary: dict[str, Any] = {"run_id": target_dir.name, "created_at": now_z}
    summary.update(
        {"model_alias": spec.alias, "provider": spec.provider, "model_id": spec.model_id}
    )
    summary.update({"sampling_params": copy.deepcopy(spec.sampling_params), "trials": trials})
    summary["trial_seeds"] = [ref_env.trial_seed(t) for t in range(1, trials + 1)]
    summary.update({"concurrency": conc, "max_tool_calls_per_episode": max_tool_calls})
    summary.update({"turn_infra_timeout_seconds": turn_timeout})
    summary.update({"max_invalid_retries": max_invalid_retries, "pi_command_template": pi_tpl})
    summary["rendered_system_prompts"] = dict(sorted(rendered_sys.items()))
    summary["environment_fingerprint"] = ref_env.environment_fingerprint()
    summary["environment_manifest"] = ref_env.environment_manifest()
    # Recorded so that a resumed run cannot quietly switch between the two.
    summary["untrimmed"] = not contract.trimming_enabled()
    summary["totals"] = totals
    summary["timing"], summary["cost"] = _timing_and_cost(
        records,
        prev_summary,
        elapsed=time.monotonic() - clock_started if queue else 0.0,
        pricing=pricing,
        billed=_billed_delta(billed_before, costs.key_usage_usd(spec.provider, api_key))
        if queue
        else None,
    )
    raw_sum = json.dumps(summary, indent=2, ensure_ascii=False) + "\n"
    summary_path.write_text(raw_sum, encoding="utf-8")
    return records, summary
