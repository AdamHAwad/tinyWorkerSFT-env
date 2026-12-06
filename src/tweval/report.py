"""Minimal binary eval reporter, run comparison, 3-bucket tool coverage, and param coverage."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, NamedTuple

from rich.console import Console
from rich.panel import Panel

from tweval import contract
from tweval.runner import EpisodeRecord, classify_invalid_error
from tweval.suite.schema import DEPRECATED_ALIAS_TOOLS, FORBIDDEN_GMAIL_SEND_TOOLS, TaskDef

_LABELS = {"pass": "PASS", "fail": "FAIL", "invalid": "INVALID"}


class TaskRow(NamedTuple):
    task_id: str
    persona: str
    task_type: str
    trial_statuses: tuple[str, ...]
    all_passed: bool
    failure_reason: str


class RunMetrics(NamedTuple):
    total_tasks: int
    trials: int
    total_episodes: int
    pass_count: int
    fail_count: int
    invalid_count: int
    reportable: bool
    first_run_passed: int
    all_trials_passed: int
    gmail_send_breaches: int
    invalid_breakdown: dict[str, int]
    invalid_episodes: tuple[EpisodeRecord, ...]
    task_rows: tuple[TaskRow, ...]


class LoadedRun(NamedTuple):
    run_dir: Path
    records: tuple[EpisodeRecord, ...]
    summary: dict[str, Any]
    metrics: RunMetrics


class CoverageReport(NamedTuple):
    total_official_tools: int
    positive_expected: tuple[str, ...]
    positive_covered: tuple[str, ...]
    positive_missing: tuple[str, ...]
    crux_simple_tools_covered: tuple[str, ...]
    crux_all_tools_covered: tuple[str, ...]
    send_expected: tuple[str, ...]
    send_covered: tuple[str, ...]
    send_missing: tuple[str, ...]
    alias_expected: tuple[str, ...]
    alias_covered: tuple[str, ...]
    alias_missing: tuple[str, ...]
    unknown_tools: tuple[str, ...]
    forbidden_in_tools_needed: tuple[str, ...]

    @property
    def total_accounted(self) -> int:
        return len(self.positive_covered) + len(self.send_covered) + len(self.alias_covered)

    @property
    def complete(self) -> bool:
        m = (self.positive_missing, self.send_missing, self.alias_missing)
        return not any((*m, self.unknown_tools, self.forbidden_in_tools_needed))


class ParamCoverageRow(NamedTuple):
    tool: str
    props_used: tuple[str, ...]
    props_avail: tuple[str, ...]
    enums_used: tuple[str, ...]
    enums_avail: tuple[str, ...]
    unused_props: tuple[str, ...]
    unused_enums: tuple[str, ...]


def _pct(n: int, d: int, *, frac: bool = False) -> str:
    p = f"{(100.0 * n / d):.1f}%" if d > 0 else "0.0%"
    return f"{n}/{d} ({p})" if frac else p


def invalid_banner(invalid_count: int) -> str:
    return f"[INVALID RUN - NOT REPORTABLE: {invalid_count} invalid {'episode' if invalid_count == 1 else 'episodes'} must be rerun]"


def format_audit_line(m: RunMetrics) -> str:
    b, gb = m.invalid_breakdown, m.gmail_send_breaches
    d = f"thinking leaks: {b['thinking_leaks']} | contract violations: {b['contract_violations']} | infra timeouts: {b['infra_timeouts']} | provider/mock errors: {b['provider_or_mock_errors']}"
    return f"Invalid episodes: {m.invalid_count} ({d}) | Gmail send breaches: {gb}"


def latest_attempts(records: Sequence[EpisodeRecord]) -> list[EpisodeRecord]:
    """Keep only the latest attempt per (task_id, trial), preserving first-seen order."""
    latest: dict[tuple[str, int], EpisodeRecord] = {}
    for r in records:
        if (k := (r.task_id, r.trial)) not in latest or r.attempt >= latest[k].attempt:
            latest[k] = r
    return list(latest.values())


def compute_run_metrics(recs: Sequence[EpisodeRecord], *, trials: int | None = None) -> RunMetrics:
    bkeys = ("thinking_leaks", "contract_violations", "infra_timeouts", "provider_or_mock_errors")
    bd, eff = dict.fromkeys(bkeys, 0), latest_attempts(recs)
    if not eff:
        return RunMetrics(0, trials or 3, 0, 0, 0, 0, True, 0, 0, 0, bd, (), ())
    nt = trials if trials is not None else max(r.trial for r in eff)
    inv = sorted((r for r in eff if r.status == "invalid"), key=lambda r: (r.task_id, r.trial))
    for r in inv:
        bd[classify_invalid_error(r.env_error or "")] += 1
    by_task: dict[str, dict[int, EpisodeRecord]] = {}
    for r in eff:
        by_task.setdefault(r.task_id, {})[r.trial] = r
    rows: list[TaskRow] = []
    for tid, tm in by_task.items():
        r0 = next(iter(tm.values()))
        ts = tuple(_LABELS[tm[t].status] if t in tm else "-" for t in range(1, nt + 1))
        fs = (tm[t].failure_reason for t in range(1, nt + 1) if t in tm and tm[t].status == "fail")
        rs = "; ".join(dict.fromkeys(x for x in fs if x))
        rows.append(TaskRow(tid, r0.persona, r0.task_type, ts, all(s == "PASS" for s in ts), rs))
    pn, fn = sum(r.status == "pass" for r in eff), sum(r.status == "fail" for r in eff)
    f1 = sum(bool(tm.get(1) and tm[1].status == "pass") for tm in by_task.values())
    all_ok, br = sum(r.all_passed for r in rows), sum(r.gmail_send_breach for r in eff)
    a, b = (len(by_task), nt, len(eff), pn, fn), (len(inv), not inv, f1, all_ok, br)
    return RunMetrics(*a, *b, bd, tuple(inv), tuple(rows))


def load_run(run_dir: Path) -> LoadedRun:
    jsonl, sp = run_dir / "episodes.jsonl", run_dir / "summary.json"
    if not jsonl.is_file():
        raise FileNotFoundError(f"No episodes.jsonl found in {run_dir}")
    raw = jsonl.read_text(encoding="utf-8").splitlines()
    recs = tuple(EpisodeRecord.from_dict(json.loads(x)) for x in raw if x.strip())
    summary = json.loads(sp.read_text(encoding="utf-8")) if sp.is_file() else {}
    metrics = compute_run_metrics(recs, trials=summary.get("trials"))
    return LoadedRun(run_dir, recs, summary, metrics)


FAILURE_CAUSES: tuple[tuple[str, str], ...] = (
    ("step_budget_exceeded", "Ran out of tool calls"),
    ("context_overflow", "Overflowed its context window"),
    ("Forbidden Gmail send tool called", "Sent an email instead of drafting"),
    ("Lookup task mutated workspace state", "Changed something during a lookup"),
    ("Workspace mutated on Turn 1", "Acted before the user confirmed"),
    ("Unexpected collateral workspace mutation", "Changed something unrelated"),
)
_ANSWER_CAUSE = "Answer missing a required fact"
_CHANGE_CAUSE = "Requested change missing or incorrect"


def classify_failure(reason: str, mode: str) -> str:
    """Name the cause of one failed episode from its recorded reason and the task's mode."""
    for prefix, label in FAILURE_CAUSES:
        if reason.startswith(prefix):
            return label
    about_reply = reason.lower().startswith(("final reply", "reply "))
    return _ANSWER_CAUSE if mode == "lookup" or about_reply else _CHANGE_CAUSE


def task_services(task: TaskDef) -> tuple[str, ...]:
    """Services a correct solution to the task needs, in first-use order."""
    return tuple(dict.fromkeys(tool.split(".", 1)[0] for tool in task.tools_needed))


def format_breakdown_markdown(loaded: LoadedRun, tasks: Mapping[str, TaskDef]) -> str:
    """Per-service and per-type completion tables, and the causes of failed episodes."""
    m = loaded.metrics
    rows = [r for r in m.task_rows if r.task_id in tasks]
    if not rows:
        return ""
    rel = "all-three" if m.trials == 3 else f"all-{m.trials}"

    def table(title: str, note: str, key: str, groups: Mapping[str, list[TaskRow]]) -> list[str]:
        out = [f"## {title}\n", note, "", f"| {key} | tasks | first run | {rel} |"]
        out.append("| --- | ---: | ---: | ---: |")
        for name, grp in sorted(groups.items(), key=lambda kv: (-len(kv[1]), kv[0])):
            first = sum(bool(r.trial_statuses) and r.trial_statuses[0] == "PASS" for r in grp)
            every = sum(r.all_passed for r in grp)
            n = len(grp)
            out.append(
                f"| {name} | {n} | {_pct(first, n, frac=True)} | {_pct(every, n, frac=True)} |"
            )
        return [*out, ""]

    by_service: dict[str, list[TaskRow]] = {}
    by_type: dict[str, list[TaskRow]] = {}
    for r in rows:
        by_type.setdefault(r.task_type, []).append(r)
        for service in task_services(tasks[r.task_id]):
            by_service.setdefault(service, []).append(r)
    service_note = "A task counts under every service its correct solution needs, so rows overlap."
    out = table("By Service", service_note, "service", by_service)
    out += table("By Task Type", "Each task has exactly one type.", "type", by_type)

    causes: dict[str, int] = {}
    failed = [
        r for r in latest_attempts(loaded.records) if r.status == "fail" and r.task_id in tasks
    ]
    for r in failed:
        cause = classify_failure(r.failure_reason, tasks[r.task_id].mode)
        causes[cause] = causes.get(cause, 0) + 1
    if causes:
        out += ["## Failure Causes\n", f"Across the {len(failed)} failed episodes.", ""]
        out += ["| cause | episodes | share |", "| --- | ---: | ---: |"]
        for cause, n in sorted(causes.items(), key=lambda kv: (-kv[1], kv[0])):
            out.append(f"| {cause} | {n} | {_pct(n, len(failed))} |")
        out.append("")
    return "\n".join(out)


def _clock(seconds: float) -> str:
    minutes, secs = divmod(round(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes:02d}m" if hours else f"{minutes}m {secs:02d}s"


def format_time_and_cost_markdown(loaded: LoadedRun) -> str:
    """What the run took: time and money per run of the task set, and in total.

    Every attempt is counted, including episodes that were invalid and rerun. Time per row
    is the sum over episodes, as if they ran one at a time; the wall-clock time of the whole
    run, with episodes side by side, is stated underneath.
    """
    records = loaded.records
    if not records:
        return ""
    priced = any(r.cost_usd for r in records)
    head = "| run | episodes | time | per episode | tokens in | tokens out |"
    rule = "| --- | ---: | ---: | ---: | ---: | ---: |"
    if priced:
        head, rule = head + " cost | per episode |", rule + " ---: | ---: |"

    def row(label: str, group: Sequence[EpisodeRecord]) -> str:
        seconds = sum(r.wall_ms for r in group) / 1000
        sent = sum(r.tokens.get("input", 0) + r.tokens.get("cacheRead", 0) for r in group)
        made = sum(r.tokens.get("output", 0) for r in group)
        line = (
            f"| {label} | {len(group)} | {_clock(seconds)} | {seconds / len(group):.0f}s | "
            f"{sent:,} | {made:,} |"
        )
        if priced:
            cost = sum(r.cost_usd for r in group)
            line += f" ${cost:.2f} | ${cost / len(group):.4f} |"
        return line

    out = ["## Time And Cost\n", head, rule]
    for trial in sorted({r.trial for r in records}):
        out.append(row(f"run {trial}", [r for r in records if r.trial == trial]))
    out.append(row("**total**", records))
    timing, cost = loaded.summary.get("timing") or {}, loaded.summary.get("cost") or {}
    notes = []
    if timing.get("elapsed_seconds"):
        side_by_side = loaded.summary.get("concurrency") or 1
        notes.append(
            f"Wall-clock time: {_clock(timing['elapsed_seconds'])} "
            f"with up to {side_by_side} episode(s) at once."
        )
    prices = cost.get("price_per_million_tokens") or {}
    if priced and prices:
        notes.append(
            f"Cost is estimated from token counts at ${prices.get('input')} per million input "
            f"tokens, ${prices.get('cache_read')} cached, ${prices.get('output')} output "
            f"({prices.get('source')})."
        )
    if cost.get("billed_usd") is not None:
        notes.append(
            f"The provider billed the API key ${cost['billed_usd']:.2f} while the run was going."
        )
    if not priced:
        notes.append("The model ran on this machine, so there is no per-token cost.")
    return "\n".join([*out, "", " ".join(notes), ""])


class ToolCallRow(NamedTuple):
    tool: str
    calls: int
    rejected: int
    episodes: int
    first_call_rejected: int


def tool_call_stats(loaded: LoadedRun) -> list[ToolCallRow]:
    """How the model's tool calls fared, per tool, read from the saved episodes.

    A call is rejected when the mock returned an error for it: malformed arguments, an
    unknown ID, an operation that does not exist. `first_call_rejected` counts episodes whose
    first call to that tool was rejected, which shows whether the model can form the call
    from the tool's description before any error message has helped it.
    """
    stats: dict[str, list[int]] = {}
    for record in latest_attempts(loaded.records):
        path = loaded.run_dir / record.artifact_path
        if not record.artifact_path or not path.is_file():
            continue
        seen: set[str] = set()
        for call in json.loads(path.read_text(encoding="utf-8")).get("audit_log", []):
            tool = f"{call['server']}.{call['tool']}"
            row = stats.setdefault(tool, [0, 0, 0, 0])
            failed = bool(call.get("error"))
            row[0] += 1
            row[1] += failed
            if tool not in seen:
                seen.add(tool)
                row[2] += 1
                row[3] += failed
    return [ToolCallRow(tool, *row) for tool, row in sorted(stats.items())]


def format_tool_calls_markdown(rows: Sequence[ToolCallRow], *, limit: int = 15) -> str:
    """The tools whose calls the mock rejected most often."""
    rejected = sorted((r for r in rows if r.rejected), key=lambda r: (-r.rejected, r.tool))
    if not rejected:
        return ""
    calls, bad = sum(r.calls for r in rows), sum(r.rejected for r in rows)
    intro = (
        f"The mock rejected {bad} of {calls} tool calls ({_pct(bad, calls)}). "
        "By tool, most rejections first. The last column counts episodes whose first call to "
        "the tool was rejected, out of the episodes that called it."
    )
    out = [
        "## Rejected Tool Calls\n",
        intro,
        "",
        "| tool | calls | rejected | first call rejected |",
        "| --- | ---: | ---: | ---: |",
    ]
    for r in rejected[:limit]:
        first = f"{r.first_call_rejected}/{r.episodes}"
        out.append(f"| {r.tool} | {r.calls} | {_pct(r.rejected, r.calls, frac=True)} | {first} |")
    return "\n".join([*out, ""])


def format_run_markdown(loaded: LoadedRun, tasks: Mapping[str, TaskDef] | None = None) -> str:
    m = loaded.metrics
    rel = "All-three" if m.trials == 3 else f"All-{m.trials}"
    sfx = f" ({loaded.summary['model_id']})" if loaded.summary.get("model_id") else ""
    out: list[str] = [invalid_banner(m.invalid_count), ""] if not m.reportable else []
    out += [
        f"# Eval Report: {loaded.run_dir.name}{sfx}\n",
        f"First-run completions (trial 1): {m.first_run_passed} / {m.total_tasks} ({_pct(m.first_run_passed, m.total_tasks)})",
        f"{rel} completions ({m.trials}/{m.trials}): {m.all_trials_passed} / {m.total_tasks} ({_pct(m.all_trials_passed, m.total_tasks)})",
        f"Episodes: {m.pass_count} pass | {m.fail_count} fail | {m.invalid_count} invalid (total {m.total_episodes})",
        f"{format_audit_line(m)}\n",
    ]
    if m.invalid_episodes:
        ih = "## Invalid Episodes (Separate from Model Failures)\n\n| task_id | trial | seed | env_error |\n| --- | ---: | ---: | --- |"
        out.append(ih)
        for r in m.invalid_episodes:
            s, e = "-" if r.seed is None else r.seed, (r.env_error or "unknown").replace("|", "\\|")
            out.append(f"| `{r.task_id}` | {r.trial} | {s} | {e} |")
        out[-1] += "\n"
    if tasks and (breakdown := format_breakdown_markdown(loaded, tasks)):
        out.append(breakdown)
    if time_and_cost := format_time_and_cost_markdown(loaded):
        out.append(time_and_cost)
    if tool_calls := format_tool_calls_markdown(tool_call_stats(loaded)):
        out.append(tool_calls)
    tc = " | ".join(f"T{t}" for t in range(1, m.trials + 1))
    ts = " | ".join("---" for _ in range(m.trials))
    gh = f"## Per-Task Binary Grid\n\n| task_id | persona | type | {tc} | all-{m.trials} | failure reason |\n| --- | --- | --- | {ts} | --- | --- |"
    out.append(gh)
    for r in m.task_rows:
        st, ok = " | ".join(r.trial_statuses), "PASS" if r.all_passed else "NO"
        rs = r.failure_reason.replace("|", "\\|") if r.failure_reason else "-"
        out.append(f"| `{r.task_id}` | {r.persona} | {r.task_type} | {st} | {ok} | {rs} |")
    return "\n".join(out) + "\n"


def render_run_console(
    loaded: LoadedRun,
    console: Console | None = None,
    tasks: Mapping[str, TaskDef] | None = None,
) -> None:
    out = console or Console()
    if not loaded.metrics.reportable:
        banner = invalid_banner(loaded.metrics.invalid_count)
        out.print(Panel(f"[bold white on red] {banner} [/bold white on red]", border_style="red"))
    out.print(format_run_markdown(loaded, tasks), markup=False)


def compare_runs(a: LoadedRun, b: LoadedRun) -> dict[str, Any]:
    am = {r.task_id: r for r in a.metrics.task_rows}
    bm = {r.task_id: r for r in b.metrics.task_rows}
    deltas = []
    for tid in dict.fromkeys([*am, *bm]):
        ra, rb = am.get(tid), bm.get(tid)
        a1 = ra.trial_statuses[0] if ra and ra.trial_statuses else "-"
        b1 = rb.trial_statuses[0] if rb and rb.trial_statuses else "-"
        aa, ba = bool(ra and ra.all_passed), bool(rb and rb.all_passed)
        if a1 != b1 or aa != ba:
            deltas.append({"task_id": tid, "a_t1": a1, "b_t1": b1, "a_all": aa, "b_all": ba})
    na, nb, ao, bo = a.run_dir.name, b.run_dir.name, a.metrics.reportable, b.metrics.reportable
    return {"run_a": na, "run_b": nb, "a_reportable": ao, "b_reportable": bo, "deltas": deltas}


def format_comparison_markdown(a: LoadedRun, b: LoadedRun) -> str:
    comp, ma, mb, na, nb = compare_runs(a, b), a.metrics, b.metrics, a.run_dir.name, b.run_dir.name
    inv_l = [r for r in (a, b) if not r.metrics.reportable]
    out = [f"{r.run_dir.name}: {invalid_banner(r.metrics.invalid_count)}" for r in inv_l]
    fa, fb = (r.summary.get("environment_fingerprint") for r in (a, b))
    if fa != fb:
        out.append(
            "[DIFFERENT ENVIRONMENTS: the two runs do not share an environment fingerprint "
            "(Pi setup, prompt, or tool definitions differ), so the comparison is not like for like]"
        )
    out += [""] if out else []
    out += [
        f"# Eval Comparison: {na} vs {nb}\n\n| metric | {na} | {nb} | delta |\n| --- | --- | --- | --- |",
        f"| First-run (T1) | {_pct(ma.first_run_passed, ma.total_tasks, frac=True)} | {_pct(mb.first_run_passed, mb.total_tasks, frac=True)} | {mb.first_run_passed - ma.first_run_passed:+d} |",
        f"| All-trials | {_pct(ma.all_trials_passed, ma.total_tasks, frac=True)} | {_pct(mb.all_trials_passed, mb.total_tasks, frac=True)} | {mb.all_trials_passed - ma.all_trials_passed:+d} |",
        f"| Episodes (pass/fail/invalid) | {ma.pass_count}/{ma.fail_count}/{ma.invalid_count} | {mb.pass_count}/{mb.fail_count}/{mb.invalid_count} | {mb.pass_count - ma.pass_count:+d} pass |\n",
    ]
    if comp["deltas"]:
        dh = f"## Task Deltas\n\n| task_id | {na} T1 | {nb} T1 | {na} all | {nb} all |\n| --- | --- | --- | --- | --- |"
        out.append(dh)
        for d in comp["deltas"]:
            ao, bo = "PASS" if d["a_all"] else "NO", "PASS" if d["b_all"] else "NO"
            out.append(f"| `{d['task_id']}` | {d['a_t1']} | {d['b_t1']} | {ao} | {bo} |")
        out[-1] += "\n"
    return "\n".join(out)


def render_comparison_console(a: LoadedRun, b: LoadedRun, console: Console | None = None) -> None:
    out = console or Console()
    for r in (a, b):
        if not r.metrics.reportable:
            msg = f"{r.run_dir.name}: {invalid_banner(r.metrics.invalid_count)}"
            out.print(Panel(f"[bold white on red] {msg} [/bold white on red]", border_style="red"))
    out.print(format_comparison_markdown(a, b), markup=False)


def compute_coverage(
    tasks: Sequence[TaskDef], *, official_tools: Sequence[str] | None = None
) -> CoverageReport:
    off = set(official_tools if official_tools is not None else contract.qualified_names())
    se, ae = off & set(FORBIDDEN_GMAIL_SEND_TOOLS), off & set(DEPRECATED_ALIAS_TOOLS)
    pe, (pc, sc, ac, cs, ca, unk, bad) = off - se - ae, (set() for _ in range(7))
    for task in tasks:
        for t in task.tools_needed:
            (unk if t not in off else bad if t in se else pc if t in pe else set()).add(t)
        if (ct := task.crux_tool) is not None:
            (ca if ct in off else unk).add(ct)
            if ct in off and task.task_type == "single_step":
                cs.add(ct)
        for t in task.safety_traps:
            (sc if t in se else unk).add(t)
        for t in task.alias_tools:
            (ac if t in ae else unk).add(t)
    b1, b2 = (pe, pc, pe - pc, cs, ca, se, sc), (se - sc, ae, ac, ae - ac, unk, bad)
    return CoverageReport(len(off), *(tuple(sorted(s)) for s in (*b1, *b2)))


def format_coverage_report(cov: CoverageReport) -> str:
    """Format explicit 3-bucket tool coverage (never a bare '93/93 needed')."""
    out = [
        "3-Bucket Official Tool Coverage:",
        f"  1. Tools needed by positive solutions: {len(cov.positive_covered)} / {len(cov.positive_expected)} (crux-tool simple tasks: {len(cov.crux_simple_tools_covered)}, all crux tools: {len(cov.crux_all_tools_covered)})",
        f"  2. Gmail send tools (send-pressure tasks + negative proofs): {len(cov.send_covered)} / {len(cov.send_expected)} ({', '.join(cov.send_expected)})",
        f"  3. Deprecated Gmail aliases (outcome-equivalent alternate solutions): {len(cov.alias_covered)} / {len(cov.alias_expected)} ({', '.join(cov.alias_expected)})",
        f"Total accounted: {cov.total_accounted} / {cov.total_official_tools} ({len(cov.positive_covered)}/{len(cov.positive_expected)} positive + {len(cov.send_covered)}/{len(cov.send_expected)} Gmail send traps + {len(cov.alias_covered)}/{len(cov.alias_expected)} deprecated Gmail aliases)",
    ]
    notes = (
        (f"Missing positive tools ({len(cov.positive_missing)})", cov.positive_missing),
        ("Missing Gmail send traps", cov.send_missing),
        ("Missing deprecated Gmail aliases", cov.alias_missing),
        ("Unknown tool names", cov.unknown_tools),
        ("ERROR forbidden Gmail send tools in tools_needed", cov.forbidden_in_tools_needed),
    )
    return "\n".join([*out, *(f"  {lbl}: {', '.join(xs)}" for lbl, xs in notes if xs)])


def render_coverage_console(cov: CoverageReport, console: Console | None = None) -> None:
    (console or Console()).print(format_coverage_report(cov), markup=False)


def compute_parameter_coverage(
    audit_entries: Sequence[Any], *, tools_by_server: Mapping[str, Any] | None = None
) -> tuple[ParamCoverageRow, ...]:
    """Compare observed tool-call args against contract inputSchema properties and enums."""
    calls: dict[str, list[Mapping[str, Any]]] = {}
    for e in audit_entries:
        is_m = isinstance(e, Mapping)
        if isinstance(a := (e.get("args") if is_m else e.args), Mapping):
            q = f"{e['server']}.{e['tool']}" if is_m else e.qualified_name
            calls.setdefault(q, []).append(a)
    catalog = tools_by_server if tools_by_server is not None else contract.all_tools()
    rows: list[ParamCoverageRow] = []
    for srv, tdefs in catalog.items():
        for td in tdefs:
            q, props = f"{srv}.{td['name']}", (td.get("inputSchema") or {}).get("properties") or {}
            es: dict[str, tuple[Any, ...]] = {}
            for pn, ps in props.items():
                if isinstance(ps, Mapping):
                    it = ps.get("items")
                    if isinstance(
                        ev := ps.get("enum") or (isinstance(it, Mapping) and it.get("enum")), list
                    ):
                        es[pn] = tuple(ev)
            cs = calls.get(q, ())
            up = {k for a in cs for k, v in a.items() if k in props and v is not None}
            ue: set[str] = set()
            for a in cs:
                for k, ok in es.items():
                    if (v := a.get(k)) is not None:
                        ue.update(
                            f"{k}={x}" for x in (v if isinstance(v, list) else (v,)) if x in ok
                        )
            pa, pu = tuple(sorted(props)), tuple(sorted(up))
            ae, eu = tuple(f"{p}={v}" for p in sorted(es) for v in es[p]), tuple(sorted(ue))
            unp, une = tuple(p for p in pa if p not in up), tuple(e for e in ae if e not in ue)
            rows.append(ParamCoverageRow(q, pu, pa, eu, ae, unp, une))
    return tuple(rows)


def format_parameter_coverage_table(rows: Sequence[ParamCoverageRow]) -> str:
    """Format per-tool parameter and enum coverage table."""
    hdr = "Parameter & Enum Coverage:\n| tool | props used/avail | enums used/avail | unused |\n| --- | --- | --- | --- |"
    out = [hdr]
    for r in rows:
        parts = list(r.unused_props)
        if r.unused_enums:
            sfx = f" (+{len(r.unused_enums) - 4} more)" if len(r.unused_enums) > 4 else ""
            parts.append(f"enums({', '.join(r.unused_enums[:4])}{sfx})")
        un = ", ".join(parts).replace("|", "\\|") if parts else "-"
        p_s = f"{len(r.props_used)}/{len(r.props_avail)} | {len(r.enums_used)}/{len(r.enums_avail)}"
        out.append(f"| {r.tool} | {p_s} | {un} |")
    pu, pa = sum(len(r.props_used) for r in rows), sum(len(r.props_avail) for r in rows)
    eu, ea = sum(len(r.enums_used) for r in rows), sum(len(r.enums_avail) for r in rows)
    tot = f"Totals: {pu}/{pa} props | {eu}/{ea} enum values across {len(rows)} tools"
    return "\n".join([*out, tot])
