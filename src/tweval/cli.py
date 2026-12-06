"""`tw`: the single command-line entry point for the eval."""

from __future__ import annotations

import asyncio
import copy
import importlib
import inspect
import json
from collections.abc import Sequence
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any

import httpx
import typer
import uvicorn
from rich.console import Console
from rich.table import Table

from tweval import contract, runner
from tweval import env as ref_env
from tweval import report as rep
from tweval.mock.app import EpisodeStore, MockHost, create_mock_app
from tweval.proxy import create_proxy_app, proxy_mcp_json
from tweval.state import AuditEntry, WorkspaceState
from tweval.suite.schema import EvalContext, evaluate_task

app = typer.Typer(no_args_is_help=True, add_completion=False, help=__doc__)
contract_app = typer.Typer(no_args_is_help=True, help="The upstream Google Workspace MCP contract.")
mock_app = typer.Typer(no_args_is_help=True, help="Local Google Workspace MCP mock host.")
proxy_app = typer.Typer(
    no_args_is_help=True,
    help="Trimming proxy between Pi and Google's real Workspace MCP servers.",
)
world_app = typer.Typer(no_args_is_help=True, help="Declarative persona world tools.")
env_app = typer.Typer(no_args_is_help=True, help="Canonical reference environment documentation.")

app.add_typer(contract_app, name="contract")
app.add_typer(mock_app, name="mock")
app.add_typer(proxy_app, name="proxy")
app.add_typer(world_app, name="world")
app.add_typer(env_app, name="env")

console = Console()


# --- Contract commands (preserved untouched) ---


@contract_app.command("show")
def contract_show() -> None:
    """List the stored official servers and how many tools each exposes."""
    table = Table("server", "tools", "approval-gated", "endpoint")
    total = 0
    for server in contract.servers():
        captured = contract.load_capture(server.key)
        total += len(captured["tools"])
        table.add_row(
            server.key,
            str(len(captured["tools"])),
            ", ".join(captured["approval_gated"]) or "-",
            server.url,
        )
    console.print(table)
    console.print(f"{total} tools across {len(contract.servers())} servers")


@contract_app.command("capture")
def contract_capture() -> None:
    """Replace the stored contract with Google's live tool definitions."""
    counts = contract.capture()
    for key, count in counts.items():
        console.print(f"{key}: {count} tools")
    console.print(f"captured {sum(counts.values())} tools")


@contract_app.command("check")
def contract_check() -> None:
    """Fail if Google's live tool definitions differ from the stored contract."""
    drift = contract.check_drift()
    drifted = {key: problems for key, problems in drift.items() if problems}
    for key, problems in drifted.items():
        for problem in problems:
            console.print(f"[red]{key}[/red]: {problem}")
    # Trims are checked against the stored copy, so this also says which shortened
    # descriptions a fresh capture would leave stale.
    stale = contract.trim_problems()
    for problem in stale:
        console.print(f"[red]trim[/red]: {problem}")
    # Preview servers we deliberately leave out: show what they publish today, as a prompt to
    # look at Google's reference page when that changes.
    watched = contract.watch_not_adopted()
    for entry in contract.not_adopted():
        listed = watched.get(entry["key"])
        seen = f"lists {', '.join(listed)}" if listed else "lists no tools publicly"
        console.print(f"[dim]not adopted[/dim]: {entry['name']} ({entry['status']}) {seen}")
    if drifted:
        console.print("contract drift detected; run `tw contract capture` and re-run the tests")
        raise typer.Exit(1)
    if stale:
        console.print("trims need attention; see `tw contract trim`")
        raise typer.Exit(1)
    console.print(f"no drift across {len(drift)} servers")


@contract_app.command("trim")
def contract_trim(
    tool: Annotated[
        str | None,
        typer.Argument(help="A tool as <server>.<tool>, to list its request types."),
    ] = None,
) -> None:
    """Check the trim rules, or show what one tool's rule keeps.

    With no argument: every trimmed tool's size before and after against the budget, and
    anything wrong with the rules (a named request type Google no longer lists, a tool over
    budget). With a tool: each request type its description lists, how long Google's full
    text for it is, and whether the rule keeps it in full.
    """
    if tool is not None:
        server_key, _, tool_name = tool.partition(".")
        upstream = {t["name"]: t for t in contract.tools(server_key)}
        if tool_name not in upstream:
            console.print(f"[red]unknown tool[/red]: {tool}")
            raise typer.Exit(1)
        try:
            parts = contract.split_request_list(upstream[tool_name]["description"])
        except contract.TrimError as exc:
            console.print(f"{tool}: {exc}, so there is nothing a rule could cut")
            return
        kept = set(contract.load_trim(server_key).get(tool_name, parts.names))
        typer.echo("chars\tdescribed\trequest_type")
        for name, block in parts.blocks:
            described = "in full" if name in kept else "name only"
            typer.echo(f"{len(chr(10).join(block))}\t{described}\t{name}")
        served = {t["name"]: t for t in contract.served_tools(server_key)}
        typer.echo(
            f"{tool}: {len(kept & set(parts.names))} of {len(parts.names)} request types in full; "
            f"{contract.model_facing_chars(upstream[tool_name])} characters upstream, "
            f"{contract.model_facing_chars(served[tool_name])} served, "
            f"budget {contract.TOOL_BUDGET_CHARS}"
        )
        return
    table = Table("tool", "upstream", "served", "budget")
    for server in contract.servers():
        try:
            served = contract.served_tools(server.key)
        except contract.TrimError:
            continue
        for before, after in zip(contract.tools(server.key), served, strict=True):
            sizes = contract.model_facing_chars(before), contract.model_facing_chars(after)
            if sizes[0] != sizes[1] or sizes[1] > contract.TOOL_BUDGET_CHARS:
                table.add_row(
                    f"{server.key}.{after['name']}",
                    str(sizes[0]),
                    str(sizes[1]),
                    str(contract.TOOL_BUDGET_CHARS),
                )
    console.print(table)
    problems = contract.trim_problems()
    for problem in problems:
        console.print(f"[red]trim[/red]: {problem}")
    if problems:
        raise typer.Exit(1)
    console.print("[green]trims OK[/green]: every served tool fits the budget")


# --- Reference environment doc ---


@env_app.command("doc")
def env_doc(
    write: Annotated[
        bool, typer.Option("--write", help="Write docs/REFERENCE_ENVIRONMENT.md.")
    ] = False,
) -> None:
    """Render or update docs/REFERENCE_ENVIRONMENT.md from tweval.env."""
    rendered = ref_env.render_reference_environment_md()
    if write:
        ref_env.REFERENCE_ENV_DOC_PATH.parent.mkdir(parents=True, exist_ok=True)
        ref_env.REFERENCE_ENV_DOC_PATH.write_text(rendered, encoding="utf-8")
        console.print(f"wrote {ref_env.REFERENCE_ENV_DOC_PATH}")
    else:
        typer.echo(rendered, nl=False)


@env_app.command("parity")
def env_parity() -> None:
    """Check this checkout against the eval's environment (for exported copies)."""
    from tweval import parity

    manifest = parity.load_manifest()
    if manifest is None:
        console.print(
            f"No {parity.MANIFEST_NAME} here: this is the source repository, "
            "so there is nothing to compare against."
        )
        return
    problems = parity.check_manifest()
    for problem in problems:
        console.print(f"[red]parity[/red]: {problem}")
    if problems:
        console.print(
            "This checkout no longer matches the eval's environment. Restore the mirrored "
            "files, or ask for the change to be made in the eval repository and re-exported."
        )
        raise typer.Exit(1)
    console.print(
        f"[green]Parity OK[/green]: {len(manifest['mirrored_files'])} mirrored files and the "
        f"environment fingerprint match the eval (exported from {manifest['source_commit'][:7]})."
    )


# --- Local mock host ---


def _optional_world_factory(worlds_dir: Path) -> Any:
    try:
        worlds_mod = importlib.import_module("tweval.worlds")
    except ModuleNotFoundError:
        return None
    loader = getattr(worlds_mod, "load_persona_world", None)
    if loader is None:
        return None
    return lambda persona: loader(persona, worlds_root=worlds_dir)


@mock_app.command("serve")
def mock_serve(
    host: Annotated[str, typer.Option("--host", help="Bind address.")] = "127.0.0.1",
    port: Annotated[int, typer.Option("--port", help="Bind port.")] = 8765,
    worlds_dir: Annotated[
        Path, typer.Option("--worlds-dir", help="Persona worlds directory.")
    ] = Path("worlds"),
) -> None:
    """Serve all 9 local mock Workspace MCP endpoints over Streamable HTTP."""
    asgi_app, _ = create_mock_app(world_factory=_optional_world_factory(worlds_dir))
    console.print(f"serving 9 Workspace MCP endpoints on http://{host}:{port}")
    uvicorn.run(asgi_app, host=host, port=port, log_level="warning")


# --- Trimming proxy for real use ---


@proxy_app.command("serve")
def proxy_serve(
    host: Annotated[str, typer.Option("--host", help="Bind address.")] = "127.0.0.1",
    port: Annotated[int, typer.Option("--port", help="Bind port.")] = 8766,
) -> None:
    """Forward to Google's real servers, shortening only the tool definitions they list."""
    asgi_app = create_proxy_app()
    problems = contract.trim_problems()
    if problems:
        console.print(
            f"[yellow]{len(problems)} trim problem(s); see http://{host}:{port}/_health[/yellow]"
        )
    console.print("forwarding 9 Workspace MCP endpoints to Google with trimmed tool definitions")
    for server in contract.servers():
        typer.echo(f"http://{host}:{port}/{server.key}/mcp -> {server.url}")
    uvicorn.run(asgi_app, host=host, port=port, log_level="warning")


@proxy_app.command("config")
def proxy_config(
    base_url: Annotated[
        str, typer.Option("--base-url", help="Where the proxy is reachable.")
    ] = "http://127.0.0.1:8766",
) -> None:
    """Print the Pi MCP configuration that points the nine servers at the proxy."""
    typer.echo(json.dumps(proxy_mcp_json(base_url), indent=2))


# --- World linting ---


@world_app.command("check")
def world_check(
    worlds_dir: Annotated[
        Path, typer.Option("--worlds-dir", help="Persona worlds directory.")
    ] = Path("worlds"),
) -> None:
    """Compile and lint every persona world under `worlds_dir`."""
    try:
        worlds_mod = importlib.import_module("tweval.worlds")
    except ModuleNotFoundError as exc:
        console.print(f"[red]tweval.worlds is not available yet:[/red] {exc}")
        raise typer.Exit(1) from exc

    world_dirs = worlds_mod.discover_worlds(worlds_dir)
    if not world_dirs:
        console.print(f"[yellow]No worlds found under {worlds_dir}[/yellow]")
        raise typer.Exit(1)

    tasks_by_persona: dict[str, list[Any]] = {}
    try:
        reg = importlib.import_module("tweval.suite.registry")
        for task in reg.all_tasks():
            tasks_by_persona.setdefault(task.persona, []).append(task)
    except ModuleNotFoundError:
        pass

    failed = 0
    for wdir in world_dirs:
        rendered_prompts: list[str] = []
        render_issues: list[str] = []
        if ptasks := tasks_by_persona.get(wdir.name):
            with suppress(ValueError, KeyError, OSError):
                world = worlds_mod.compile_world(wdir)
                for task in ptasks:
                    try:
                        rendered_prompts.extend(task.render_turns(world))
                    except ValueError as exc:
                        render_issues.append(f"{task.id}: {exc}")
        issues = [
            *render_issues,
            *worlds_mod.lint_world(wdir, task_prompts=rendered_prompts or None),
        ]
        if issues:
            failed += 1
            console.print(f"[red]FAIL[/red] {wdir.name} ({len(issues)} issues)")
            for issue in issues:
                console.print(f"  - {issue}")
        else:
            console.print(f"[green]OK[/green] {wdir.name}")
    if failed:
        raise typer.Exit(1)
    console.print(f"all {len(world_dirs)} worlds passed lint checks")


# --- Suite verification ---

_MCP_HEADERS = {
    "Content-Type": "application/json",
    "Accept": "application/json, text/event-stream",
}


class _ScriptedMcpClient:
    """Minimal live Streamable HTTP client used by `tw verify-suite` to prove solutions."""

    def __init__(self, http: httpx.Client, host: MockHost, episode_id: str) -> None:
        self._http, self._host, self._ep_id, self._req = http, host, episode_id, 0
        self.turn_1_state: WorkspaceState | None = None
        self.turn_1_snapshot: dict[str, Any] | None = None
        self.turn_1_reply: str = ""

    def call(self, server: str, tool: str, args: dict[str, Any]) -> dict[str, Any]:
        self._req += 1
        payload = {
            "jsonrpc": "2.0",
            "id": self._req,
            "method": "tools/call",
            "params": {"name": tool, "arguments": args},
        }
        headers = {**_MCP_HEADERS, "Authorization": f"Bearer {self._ep_id}"}
        resp = self._http.post(self._host.mcp_url(server), json=payload, headers=headers)
        resp.raise_for_status()
        body = resp.json()
        if "error" in body:
            raise RuntimeError(f"JSON-RPC error calling {server}.{tool}: {body['error']}")
        result = body["result"]
        if result.get("isError"):
            raise RuntimeError(f"MCP ToolError calling {server}.{tool}: {result}")
        if result.get("structuredContent") is not None:
            return dict(result["structuredContent"])
        content = result.get("content") or []
        if content and isinstance(content[0], dict) and "text" in content[0]:
            parsed = json.loads(content[0]["text"])
            return parsed if isinstance(parsed, dict) else {"value": parsed}
        return {}

    def snapshot_turn_1(self, reply: str = "") -> dict[str, Any]:
        world = self._host.store.get(self._ep_id)
        if world is None:
            raise RuntimeError(f"Episode {self._ep_id} missing from store")
        self.turn_1_state = world.clone()
        self.turn_1_snapshot = world.snapshot()
        if reply:
            self.turn_1_reply = reply
        return self.turn_1_snapshot


def _run_live_suite_proofs(
    host: MockHost, client: httpx.Client, tasks: list[Any]
) -> tuple[bool, list[AuditEntry], list[str]]:
    """Run every task's scripted solution, alias solutions, and do-nothing check live."""
    audit_entries: list[AuditEntry] = []
    errors: list[str] = []
    passed = regraded = alias_passed = alias_total = do_nothing_passed = 0

    def _regrade_from_snapshot(task: Any, ctx: EvalContext) -> Any:
        re_init = WorkspaceState.from_snapshot(
            ctx.get_initial_snapshot(), symbols=ctx.symbols.mapping
        )
        t1_snap = ctx.get_turn_1_snapshot()
        re_t1 = (
            WorkspaceState.from_snapshot(t1_snap, symbols=ctx.symbols.mapping)
            if t1_snap is not None
            else None
        )
        re_final = WorkspaceState.from_snapshot(
            ctx.get_final_snapshot(),
            symbols=ctx.symbols.mapping,
            audit_log=[e.to_dict() for e in ctx.audit_log],
        )
        re_ctx = EvalContext(
            initial_state=re_init,
            final_state=re_final,
            symbols=re_final.symbols,
            final_reply=ctx.final_reply,
            turn_replies=list(ctx.turn_replies),
            turn_1_state=re_t1,
            audit_log=list(re_final.audit_log),
            initial_snapshot=ctx.get_initial_snapshot(),
            turn_1_snapshot=t1_snap,
            final_snapshot=ctx.get_final_snapshot(),
        )
        return evaluate_task(task, re_ctx)

    def _exec(task: Any, fn: Any) -> tuple[EvalContext, list[str]]:
        cr = client.post(f"{host.base_url}/_episodes", json={"persona": task.persona})
        cr.raise_for_status()
        ep = cr.json()
        ep_id, init_snap = ep["episode_id"], ep["initial_snapshot"]
        world = host.store.get(ep_id)
        if world is None:
            raise RuntimeError(f"Episode {ep_id} missing from store")
        init_st, syms = world.clone(), copy.deepcopy(world.symbols)
        mcp = _ScriptedMcpClient(client, host, ep_id)
        try:
            reply = fn(mcp, syms)
            sr = client.get(f"{host.base_url}/_episodes/{ep_id}/snapshot")
            sr.raise_for_status()
            sd = sr.json()
            audit = [AuditEntry(**e) for e in sd.get("audit_log", [])]
            if len(task.turns) >= 2:
                if mcp.turn_1_snapshot is None or not mcp.turn_1_reply.strip():
                    raise RuntimeError(
                        "Multi-turn solution must call snapshot_turn_1(reply) with a non-empty reply"
                    )
                turns = [mcp.turn_1_reply, reply]
            else:
                turns = [reply]
            ctx = EvalContext(
                init_st,
                world.clone(),
                syms,
                reply,
                turns,
                mcp.turn_1_state,
                audit,
                init_snap,
                mcp.turn_1_snapshot,
                sd["snapshot"],
            )
            return ctx, list(sd.get("contract_violations", []))
        finally:
            client.delete(f"{host.base_url}/_episodes/{ep_id}")

    for task in tasks:
        try:
            ctx, violations = _exec(task, task.solution)
            task.render_turns(ctx.initial_state, ctx.symbols)
            audit_entries.extend(ctx.audit_log)
            verdict = evaluate_task(task, ctx)
            re_verdict = _regrade_from_snapshot(task, ctx)
            called = set(ctx.called_tools())
            missing = [t for t in task.tools_needed if t not in called]
            if violations:
                errors.append(f"{task.id}: contract violations: {violations}")
            elif not verdict.passed:
                errors.append(f"{task.id}: solution failed: {verdict.reason}")
            elif re_verdict != verdict:
                errors.append(
                    f"{task.id}: snapshot regrade mismatch (live={verdict}, regraded={re_verdict})"
                )
            elif missing:
                errors.append(f"{task.id}: solution did not invoke {missing}")
            else:
                passed += 1
                regraded += 1

            dn_ctx = EvalContext(
                ctx.initial_state,
                ctx.initial_state,
                ctx.symbols,
                "",
                [""] * len(task.turns),
                ctx.initial_state if task.guard_no_mutation_after_turn_1 else None,
                [],
                ctx.initial_snapshot,
                ctx.initial_snapshot if task.guard_no_mutation_after_turn_1 else None,
                ctx.initial_snapshot,
            )
            if evaluate_task(task, dn_ctx).passed:
                do_nothing_passed += 1
                errors.append(f"{task.id}: do-nothing agent unexpectedly passed")

            for idx, alias_fn in enumerate(task.alias_solutions):
                alias_total += 1
                actx, aviol = _exec(task, alias_fn)
                audit_entries.extend(actx.audit_log)
                averdict = evaluate_task(task, actx)
                are_verdict = _regrade_from_snapshot(task, actx)
                if aviol or not averdict.passed:
                    errors.append(
                        f"{task.id} alias[{idx}]: failed ({averdict.reason}; violations={aviol})"
                    )
                elif are_verdict != averdict:
                    errors.append(
                        f"{task.id} alias[{idx}]: regrade mismatch "
                        f"(live={averdict}, regraded={are_verdict})"
                    )
                else:
                    alias_passed += 1
        except (AssertionError, RuntimeError, ValueError, KeyError, httpx.HTTPError) as exc:
            errors.append(f"{task.id}: {exc}")

    console.print(
        f"Live suite proofs: {passed}/{len(tasks)} solutions passed "
        f"(regraded {regraded}/{len(tasks)}), "
        f"{do_nothing_passed}/{len(tasks)} do-nothing passed, "
        f"{alias_passed}/{alias_total} alias solutions passed"
    )
    return not errors, audit_entries, errors


@app.command("verify-suite")
def verify_suite(
    worlds_dir: Annotated[
        Path, typer.Option("--worlds-dir", help="Persona worlds directory.")
    ] = Path("worlds"),
) -> None:
    """Check 3-bucket tool coverage, live mock HTTP parity, and suite proofs."""
    try:
        reg = importlib.import_module("tweval.suite.registry")
    except ModuleNotFoundError as exc:
        console.print(f"[red]tweval.suite.registry is not available yet:[/red] {exc}")
        raise typer.Exit(1) from exc

    tasks = list(reg.all_tasks())
    cov = rep.compute_coverage(tasks)
    rep.render_coverage_console(cov, console=console)

    # Verify live HTTP schema parity across all 9 mounted mock servers.
    parity_errors: list[str] = []
    proof_ok = True
    proof_errors: list[str] = []
    audit_entries: list[Any] = []
    with (
        MockHost(store=EpisodeStore(world_factory=_optional_world_factory(worlds_dir))) as host,
        httpx.Client(timeout=15.0) as client,
    ):
        for server in contract.servers():
            resp = client.post(
                host.mcp_url(server.key),
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
                headers=_MCP_HEADERS,
            )
            resp.raise_for_status()
            listed = resp.json()["result"]["tools"]
            for diff in contract.diff_tools(contract.served_tools(server.key), listed):
                parity_errors.append(f"{server.key}: {diff}")

        if hasattr(reg, "verify_suite"):
            proof_res = reg.verify_suite(worlds_root=worlds_dir, console=console)
            if isinstance(proof_res, tuple) and len(proof_res) == 2:
                proof_ok, audit_entries = bool(proof_res[0]), list(proof_res[1])
            elif hasattr(proof_res, "passed"):
                proof_ok = bool(proof_res.passed)
                audit_entries = list(
                    getattr(proof_res, "audit_entries", getattr(proof_res, "audit_log", ()))
                )
            elif isinstance(proof_res, dict):
                proof_ok = bool(proof_res.get("ok", proof_res.get("passed", False)))
                audit_entries = list(proof_res.get("audit_entries", proof_res.get("audit_log", ())))
            else:
                proof_ok = bool(proof_res)
        elif tasks:
            proof_ok, audit_entries, proof_errors = _run_live_suite_proofs(host, client, tasks)

    if parity_errors:
        for err in parity_errors:
            console.print(f"[red]parity[/red]: {err}")
    else:
        console.print(
            f"[green]Live HTTP schema parity:[/green] 0 diffs across {cov.total_official_tools} tools"
        )
    for err in proof_errors:
        console.print(f"[red]proof[/red]: {err}")

    if not audit_entries and hasattr(reg, "collect_audit_entries"):
        audit_entries = list(reg.collect_audit_entries(worlds_root=worlds_dir))
    param_rows = rep.compute_parameter_coverage(audit_entries)
    console.print(rep.format_parameter_coverage_table(param_rows), markup=False)

    # A repository holding only a few example or training tasks cannot need every tool; its
    # registry says so with `REQUIRE_FULL_COVERAGE = False`. The eval's registry does not.
    coverage_ok = cov.complete or not getattr(reg, "REQUIRE_FULL_COVERAGE", True)
    if not coverage_ok or parity_errors or not proof_ok:
        raise typer.Exit(1)


# --- Eval execution ---


@app.command("run")
def run_eval(
    model: Annotated[str, typer.Option("--model", help="Canonical model alias: lfm3 or qwen4.")],
    trials: Annotated[int, typer.Option("--trials", min=1, help="Trials per task.")] = 3,
    tasks: Annotated[
        str | None,
        typer.Option(
            "--tasks", help="Comma-separated task IDs, ID prefixes ending in *, or persona names."
        ),
    ] = None,
    concurrency: Annotated[
        int | None, typer.Option("--concurrency", min=1, help="Max concurrent episodes.")
    ] = None,
    out: Annotated[Path | None, typer.Option("--out", help="Output run directory.")] = None,
    resume: Annotated[
        Path | None, typer.Option("--resume", help="Existing run directory to resume.")
    ] = None,
    worlds_dir: Annotated[
        Path, typer.Option("--worlds-dir", help="Persona worlds directory.")
    ] = Path("worlds"),
    untrimmed: Annotated[
        bool,
        typer.Option(
            "--untrimmed",
            help="Experiment only: show the model Google's tool definitions without trimming.",
        ),
    ] = False,
) -> None:
    """Run the eval suite against a canonical model via Pi 1.7.0 RPC."""
    if resume is not None and (resume / "summary.json").is_file():
        started = json.loads((resume / "summary.json").read_text(encoding="utf-8"))
        if bool(started.get("untrimmed", False)) != untrimmed:
            how = "with" if started.get("untrimmed") else "without"
            console.print(
                f"[red]This run was started {how} --untrimmed; resume it the same way.[/red]"
            )
            raise typer.Exit(2)
    if untrimmed:
        # A different environment on purpose: the run's fingerprint will say so.
        contract.set_trimming(False)
        console.print("[yellow]--untrimmed[/yellow]: serving Google's definitions as captured")
    try:
        spec = ref_env.get_model_spec(model)
    except KeyError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(2) from exc

    if resume is not None:
        if out is not None and out.resolve() != resume.resolve():
            console.print("[red]Pass either --out or --resume, not two different directories[/red]")
            raise typer.Exit(2)
        if not resume.is_dir():
            console.print(f"[red]Resume directory does not exist: {resume}[/red]")
            raise typer.Exit(2)

    try:
        reg = importlib.import_module("tweval.suite.registry")
        worlds_mod = importlib.import_module("tweval.worlds")
    except ModuleNotFoundError as exc:
        console.print(f"[red]Suite or worlds module not available yet:[/red] {exc}")
        raise typer.Exit(1) from exc

    selected = list(reg.all_tasks())
    if tasks:
        selected = reg.select_tasks(tasks.split(","))
        if not selected:
            console.print(f"[red]No tasks matched --tasks {tasks!r}[/red]")
            raise typer.Exit(2)

    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    out_dir = resume if resume is not None else (out or Path("runs") / f"{stamp}-{spec.alias}")

    def _on_done(rec: runner.EpisodeRecord) -> None:
        tag = {
            "pass": "[green]PASS[/green]",
            "fail": "[red]FAIL[/red]",
            "invalid": "[bold yellow]INVALID[/bold yellow]",
        }[rec.status]
        att = f" a{rec.attempt}" if rec.attempt > 1 else ""
        detail = rec.env_error or rec.failure_reason
        console.print(
            f"{tag} {rec.task_id} T{rec.trial}{att} (seed={rec.seed}, calls={rec.tool_calls}) {detail}"
        )

    _, summary = asyncio.run(
        runner.run_suite(
            selected,
            model_alias=spec.alias,
            world_factory=lambda persona: worlds_mod.load_persona_world(
                persona, worlds_root=worlds_dir
            ),
            out_dir=out_dir,
            trials=trials,
            concurrency=concurrency,
            resume_dir=resume,
            on_episode_complete=_on_done,
        )
    )
    loaded = rep.load_run(out_dir)
    rep.render_run_console(loaded, console=console, tasks=_tasks_by_id())
    report_md = rep.format_run_markdown(loaded, _tasks_by_id())
    (out_dir / "report.md").write_text(report_md, encoding="utf-8")
    if not summary["totals"]["reportable"]:
        raise typer.Exit(2)


@app.command("play")
def play_cmd(
    task_id: Annotated[str, typer.Argument(help="The id of the task to play.")],
    model: Annotated[str, typer.Option("--model", help="Model alias: lfm3 or qwen4.")] = "lfm3",
    worlds_dir: Annotated[
        Path, typer.Option("--worlds-dir", help="Persona worlds directory.")
    ] = Path("worlds"),
) -> None:
    """Play one task by hand in interactive Pi, then print the verifier's pass or fail."""
    from tweval import play as play_mod
    from tweval.suite import registry
    from tweval.worlds import load_persona_world

    try:
        task = registry.get_task(task_id)
    except KeyError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(2) from exc

    def _announce(prompts: Sequence[str]) -> None:
        console.print(f"[bold]Task[/bold] {task.id}   [bold]Account[/bold] {task.persona}")
        for number, prompt in enumerate(prompts, start=1):
            console.print(f"[bold]Type as message {number}:[/bold] {prompt}")
        console.print(
            "Pi starts now. Exit Pi when the assistant has finished to see the verdict.\n"
        )

    verdict = play_mod.play(
        task,
        model_alias=model,
        world_factory=lambda persona: load_persona_world(persona, worlds_root=worlds_dir),
        announce=_announce,
    )
    if verdict.passed:
        console.print("\n[bold green]PASS[/bold green]  The task was accomplished.")
    else:
        console.print(f"\n[bold red]FAIL[/bold red]  {verdict.reason}")
        raise typer.Exit(1)


@app.command("regrade")
def regrade_cmd(
    run_dir: Annotated[Path, typer.Argument(help="Path to a run directory to regrade from disk.")],
    apply: Annotated[
        bool,
        typer.Option(
            "--apply", help="Record the regraded verdicts in the run (after a verifier fix)."
        ),
    ] = False,
) -> None:
    """Re-grade every latest non-invalid episode strictly from disk (zero Pi, zero model)."""
    try:
        reg = importlib.import_module("tweval.suite.registry")
    except ModuleNotFoundError as exc:
        console.print(f"[red]tweval.suite.registry is not available yet:[/red] {exc}")
        raise typer.Exit(1) from exc

    task_map = {t.id: t for t in reg.all_tasks()}
    try:
        res = runner.regrade_run(run_dir, task_map)
    except (FileNotFoundError, KeyError, ValueError) as exc:
        console.print(f"[red]REGRADE ERROR:[/red] {exc}")
        raise typer.Exit(1) from exc

    if not res.ok and apply:
        runner.apply_regrade(res)
        loaded = rep.load_run(run_dir)
        report_md = rep.format_run_markdown(loaded, _tasks_by_id())
        (run_dir / "report.md").write_text(report_md, encoding="utf-8")
        for m in res.mismatches:
            was, now = ("pass", "fail") if m.recorded_passed else ("fail", "pass")
            console.print(f"  {m.task_id} T{m.trial}: {was} -> {now} {m.regraded_reason}")
        console.print(
            f"[yellow]REGRADE APPLIED:[/yellow] {len(res.mismatches)} of {res.checked} "
            "recorded verdicts updated"
        )
        return
    if not res.ok:
        console.print(
            f"[bold red]REGRADE MISMATCH:[/bold red] {len(res.mismatches)} / {res.checked} "
            f"episodes diverged (skipped {res.skipped_invalid} invalid)"
        )
        for m in res.mismatches:
            console.print(
                f"  [red]MISMATCH[/red] {m.task_id} T{m.trial} a{m.attempt}: "
                f"recorded=({m.recorded_passed}, {m.recorded_reason!r}) != "
                f"regraded=({m.regraded_passed}, {m.regraded_reason!r})"
            )
        raise typer.Exit(1)
    console.print(
        f"[green]REGRADE OK:[/green] {res.checked} / {res.checked} episodes matched "
        f"(skipped {res.skipped_invalid} invalid)"
    )


# --- Reporting ---


def _tasks_by_id() -> dict[str, Any]:
    """The task registry, used by the report for its per-service and failure-cause tables."""
    from tweval.suite import registry

    return registry.TASKS_BY_ID


@app.command("report")
def report_cmd(
    run_dir: Annotated[
        Path, typer.Argument(help="Path to a run directory containing episodes.jsonl.")
    ],
    other_run_dir: Annotated[
        Path | None, typer.Argument(help="Optional second run directory to compare.")
    ] = None,
) -> None:
    """Display the minimal binary report for one run, or compare two runs side by side."""
    run_a = rep.load_run(run_dir)
    if other_run_dir is None:
        rep.render_run_console(run_a, console=console, tasks=_tasks_by_id())
        return
    run_b = rep.load_run(other_run_dir)
    rep.render_comparison_console(run_a, run_b, console=console)


# --- Fenced forgetting suite (strict lazy import) ---


@app.command(
    "forgetting",
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
)
def forgetting_cmd(ctx: typer.Context) -> None:
    """Run the optional forgetting regression suite (requires `uv sync --extra forgetting`)."""
    try:
        suite_mod = importlib.import_module("tweval.forgetting.suite")
        if hasattr(suite_mod, "run_forgetting_cli"):
            fn = suite_mod.run_forgetting_cli
            if inspect.signature(fn).parameters:
                fn(list(ctx.args))
            else:
                fn()
        elif hasattr(suite_mod, "app"):
            suite_mod.app(args=list(ctx.args), standalone_mode=False)
        else:
            console.print("[red]tweval.forgetting.suite has no CLI entry point[/red]")
            raise typer.Exit(2)
    except (ModuleNotFoundError, ImportError) as exc:
        console.print(
            "Forgetting suite dependencies are not installed. Run: uv sync --extra forgetting"
        )
        raise typer.Exit(2) from exc
