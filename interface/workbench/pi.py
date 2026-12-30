"""Pi is the only agent loop. A chat owns one disposable RPC process."""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import tempfile
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field, replace
from pathlib import Path, PureWindowsPath

from tweval import env

from .common import SAMPLE, Emit, Model, Problem

# Pi may include full model objects, credentials in headers, tool results and
# provider failures in RPC records. Only the projections below leave this file.
MAX_RECORD = 32 * 1024 * 1024
# First execution can include OS validation and Rosetta translation of bundled Node.
STARTUP_TIMEOUT = 60
MODEL_TIMEOUT = 25
# Pi appends different protocol paths for the two bundled OpenRouter adapters.
# Pin each complete base URL to its adapter before any prompt can be sent.
OPENROUTER_ROUTES = (
    ("openai-completions", "https://openrouter.ai/api/v1"),
    ("anthropic-messages", "https://openrouter.ai/api"),
)
FAILED_TURN = "Pi could not finish. Check the provider, context limit and tool support."


def provider_problem(detail: object) -> str:
    """Classify Pi's error locally. Never send upstream text, headers or bodies to the UI."""
    if not isinstance(detail, str):
        return FAILED_TURN
    message = detail[:2048].strip().lower()
    match = re.match(r"(?:http(?: error)?[ :]+)?([45][0-9]{2})(?=[:\s]|$)", message)
    status = int(match[1]) if match else None
    if status == 401 or message.startswith(("no api key", "invalid api key")):
        return (
            "The provider rejected authentication. Check your session key or Pi profile. "
            "Keep keys out of chat."
        )
    if status == 402:
        return "The provider rejected the cost or credit limit. Check your budget and token limit."
    if status == 403:
        return "The provider denied access. Check model permissions and provider policy."
    if status == 429:
        return "The provider reported a rate or quota limit. Check your allowance before retrying."
    if status in (400, 404, 422) and any(
        phrase in message
        for phrase in ("tool use", "tool calling", "function calling", "support tools")
    ):
        return "The provider rejected tool use. Choose a model and endpoint that support tools."
    if status == 404:
        return "No matching provider endpoint was found. Check model availability and routing."
    if status == 413 or (status in (400, 422) and "context length" in message):
        return "The request exceeded a provider limit. Try a shorter chat or larger context."
    if status in (400, 422):
        return "The provider rejected this request. Check tool support and model parameters."
    if status in (408, 504) or message.startswith(("request timed out", "connection timed out")):
        return "The provider request timed out. Check for any completed actions before retrying."
    if status and status >= 500:
        return "The provider reported a server error. Check availability before retrying."
    if message.startswith(("connection error", "fetch failed", "network error")):
        return "Pi could not reach the provider. Check the connection and endpoint."
    return FAILED_TURN


def windows_environment(root, system):
    """Give Node its OS dependencies while excluding the user's home and Pi state."""
    windows = PureWindowsPath(system)
    temp = PureWindowsPath(root)
    return {
        "SYSTEMROOT": str(windows),
        "WINDIR": str(windows),
        "COMSPEC": str(windows / "System32" / "cmd.exe"),
        "PATH": f"{windows / 'System32'};{windows}",
        "PATHEXT": ".COM;.EXE;.BAT;.CMD",
        "USERPROFILE": str(temp),
        "APPDATA": str(temp / "Roaming"),
        "LOCALAPPDATA": str(temp / "Local"),
        "TEMP": str(temp),
        "TMP": str(temp),
    }


def child_environment(root: Path, agent: Path, passed: tuple[str, ...]) -> dict[str, str]:
    child = {
        "HOME": str(root),
        "PATH": os.environ.get("PATH", os.defpath),
        "TMPDIR": str(root),
        "LANG": "en_US.UTF-8",
        "PI_OFFLINE": "1",
        "PI_CODING_AGENT_DIR": str(agent),
        "XDG_CONFIG_HOME": str(root / "config"),
        "XDG_CACHE_HOME": str(root / "cache"),
        "XDG_DATA_HOME": str(root / "data"),
        "AWS_EC2_METADATA_DISABLED": "true",
        "NO_PROXY": "127.0.0.1,localhost",
    }
    if os.name == "nt":
        child.update(windows_environment(root, os.environ["SystemRoot"]))
    for name in passed:
        if (
            name in child
            or not re.fullmatch(r"[A-Z][A-Z0-9_]*", name)
            or name.startswith(("PI_", "NODE_", "LD_", "DYLD_", "XDG_", "BASH_"))
            or name in {"ENV", "SHELL", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"}
        ):
            raise Problem("Pass only named provider configuration variables.")
        if name not in os.environ:
            raise Problem(f"Set {name} before starting the app.")
        child[name] = os.environ[name]
    return child


def private_temp(*, parent=None):
    # Deliberately avoid the user's current directory and OS profile path in <cwd>.
    return tempfile.TemporaryDirectory(
        prefix="tinyworker-", dir=parent or (None if os.name == "nt" else "/tmp")
    )


def stage_auth(source: Path, destination: Path, *, windows: bool):
    if windows:
        # Pi writes through the existing file. An NTFS hard link shares that file
        # without the privilege/Developer Mode that a Windows symlink can require.
        try:
            os.link(source, destination)
        except OSError:
            raise Problem("Use a local NTFS profile for a stored Pi login on Windows.") from None
    else:
        destination.symlink_to(source.absolute())


@dataclass(frozen=True)
class Profile:
    directory: Path | None = field(
        default_factory=lambda: Path.home().resolve() / ".config" / "tinyworker" / "pi"
    )
    passed: tuple[str, ...] = ()
    executable: str = env.PI_EXECUTABLE
    portable_name: str | None = None
    node_entry: Path | None = None
    router_key: str | None = field(default=None, repr=False, compare=False)

    def for_openrouter(self, key: str) -> Profile:
        # A dedicated tab session must never run a profile's credential commands
        # or send the supplied key to an endpoint overridden by models.json.
        if not isinstance(key, str) or not re.fullmatch(r"[!-~]{8,512}", key.strip()):
            raise Problem("Enter a valid OpenRouter API key in the model picker.")
        return replace(self, directory=None, passed=(), router_key=key.strip())

    def binary(self) -> str:
        if self.node_entry is not None:
            binary = Path(self.executable)
            if not binary.is_absolute() or not binary.is_file() or not self.node_entry.is_file():
                raise Problem("Incomplete packaged Pi. Extract a fresh copy.")
            return str(binary)
        path = shutil.which(self.executable)
        if not path:
            raise Problem(f"Pi {env.PI_VERSION} is required. See Setup and restart the app.")
        return os.path.abspath(path)

    def command(self, *args) -> list[str]:
        cmd = [self.binary()]
        if self.node_entry is not None:
            # Avoid passing model IDs, system prompts or CLI parameters to cmd.exe.
            cmd.extend(["--no-global-search-paths", str(self.node_entry)])
        return [*cmd, *args]

    def stage(self, agent: Path) -> None:
        if self.directory is None:
            return  # A fresh portable launch has no persistent Pi configuration.
        # A dedicated login profile is the sole persistent Pi state. Link auth
        # so Pi can lock and refresh its own OAuth tokens across conversations.
        for name in ("auth.json", "models.json", "models-store.json"):
            source = self.directory / name
            if source.is_symlink() or self.directory.resolve() != self.directory.absolute():
                raise Problem("Use a dedicated Pi profile without symlinks.")
            if source.is_file():
                if name == "auth.json":
                    stage_auth(source, agent / name, windows=os.name == "nt")
                else:
                    shutil.copyfile(source, agent / name)

    @asynccontextmanager
    async def process(
        self, *, model: Model | None = None, system: str = "", mcp=None, sample_config=None
    ):
        # Keep Windows login links on the volume of the user's chosen profile.
        stored = os.name == "nt" and model != SAMPLE and self.directory is not None
        parent = self.directory.parent if stored and self.directory.is_dir() else None
        with private_temp(parent=parent) as directory:
            root = Path(directory)
            cwd, agent = root / "work", root / "agent"
            cwd.mkdir()
            agent.mkdir(mode=0o700)
            child = child_environment(root, agent, () if model == SAMPLE else self.passed)
            if model == SAMPLE:
                if not sample_config:
                    raise Problem("The sample runs only on the local mock.")
                (agent / "models.json").write_text(json.dumps(sample_config))
            elif self.router_key is not None:
                if (
                    self.directory is not None
                    or self.passed
                    or (model and model.provider != "openrouter")
                ):
                    raise Problem("This temporary key is only available to OpenRouter.")
                # Pi can list its bundled models without seeing the real key.
                child["OPENROUTER_API_KEY"] = self.router_key if model else "offline-catalog"
            else:
                self.stage(agent)
            (agent / "settings.json").write_text(json.dumps(env.PI_SETTINGS))
            (agent / "mcp.json").write_text(json.dumps(mcp or {"mcpServers": {}}))
            binary = self.binary()
            if model:
                args = env.build_pi_command(model, agent, system, pi_executable=binary)
            else:
                args = [
                    binary,
                    "--mode",
                    "rpc",
                    "--agent-dir",
                    str(agent),
                    *env.PI_STATIC_FLAGS[2:],
                ]
            opening = asyncio.create_task(
                asyncio.create_subprocess_exec(
                    *self.command(*args[1:]),
                    cwd=cwd,
                    env=child,
                    limit=MAX_RECORD,
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL,
                )
            )
            try:
                # Stop can arrive while the OS has spawned Pi but before Python
                # receives the handle. Always own and reap that process.
                yield RPC(
                    await asyncio.shield(opening),
                    router_session=bool(self.router_key and model != SAMPLE),
                )
            finally:
                process = await opening
                with suppress(ProcessLookupError):
                    if process.returncode is None:
                        process.terminate()
                try:
                    await asyncio.wait_for(process.communicate(), 3)
                except TimeoutError:
                    with suppress(ProcessLookupError):
                        if process.returncode is None:
                            process.kill()
                    await process.communicate()

    async def check_version(self) -> str:
        with private_temp() as directory:
            root = Path(directory)
            proc = await asyncio.create_subprocess_exec(
                *self.command("--version"),
                cwd=root,
                env=child_environment(root, root / "agent", ()),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            try:
                output, _ = await asyncio.wait_for(proc.communicate(), STARTUP_TIMEOUT)
            except TimeoutError:
                raise Problem(
                    "Pi took too long to start. Open the model picker and choose Refresh models."
                ) from None
            finally:
                if proc.returncode is None:
                    with suppress(ProcessLookupError):
                        proc.kill()
                    await proc.wait()
            if output.decode(errors="ignore").strip() != env.PI_VERSION:
                raise Problem(f"This app requires the project Pi version {env.PI_VERSION}.")
        return env.PI_VERSION

    async def models(self) -> list[Model]:
        async with asyncio.timeout(MODEL_TIMEOUT), self.process() as rpc:
            data = await rpc.query("get_available_models")
            return sorted(
                {
                    Model(m["provider"], m["id"])
                    for m in data["models"]
                    if all(
                        isinstance(m.get(k), str)
                        and m[k]
                        and not m[k].startswith("-")
                        and len(m[k]) <= 512
                        for k in ("provider", "id")
                    )
                    and m["provider"] != SAMPLE.provider
                    and (self.router_key is None or m["provider"] == "openrouter")
                },
                key=lambda m: (m.provider, m.model_id),
            )


class RPC:
    def __init__(self, process, *, router_session=False):
        self.process = process
        self.router_session = router_session
        self.sequence = 0
        self.calls = 0

    async def send(self, command, **params):
        self.sequence += 1
        message = {"type": command, "id": str(self.sequence), **params}
        self.process.stdin.write(json.dumps(message).encode() + b"\n")
        await self.process.stdin.drain()
        return message["id"]

    async def event(self):
        line = await self.process.stdout.readline()
        if not line:
            raise Problem("Pi exited. Check the isolated profile and start a new chat.")
        event = json.loads(line)
        if event.get("type") == "extension_ui_request":
            raise Problem("Pi requested an unsupported interaction. Check provider and MCP setup.")
        return event

    async def query(self, command):
        request_id = await self.send(command)
        while True:
            event = await self.event()
            if event.get("type") == "response" and event.get("id") == request_id:
                if not event.get("success"):
                    raise Problem("Pi rejected a configuration request.")
                return event["data"]

    async def verify(self, selected: Model):
        async with asyncio.timeout(MODEL_TIMEOUT):
            state = await self.query("get_state")
            current = state.get("model") or {}
            if self.router_session and (
                current.get("provider") != "openrouter"
                or (current.get("api"), current.get("baseUrl")) not in OPENROUTER_ROUTES
            ):
                raise Problem("Pi did not select the expected OpenRouter endpoint.")
            if (current.get("provider"), current.get("id")) != (
                selected.provider,
                selected.model_id,
            ):
                raise Problem(
                    "Pi did not select that exact provider and model. Refresh the picker."
                )
            return state.get("thinkingLevel", "unknown")

    async def prompt(self, message: str, emit: Emit):
        request_id = await self.send("prompt", message=message)
        accepted = finished = False
        failure = None
        while True:
            event = await self.event()
            kind = event.get("type")
            if kind == "response" and event.get("id") == request_id:
                if (
                    not event.get("success")
                    or event.get("data", {}).get("disposition") != "started"
                ):
                    raise Problem(
                        "Pi could not start the prompt. Check provider access and model setup."
                    )
                accepted = True
            elif kind == "message_update":
                piece = event["assistantMessageEvent"]
                if piece["type"] == "text_delta":
                    await emit({"type": "delta", "text": piece["delta"]})
            elif kind == "message_end" and event["message"].get("role") == "assistant":
                item = event["message"]
                failure = (
                    provider_problem(item.get("errorMessage"))
                    if item.get("stopReason") in ("aborted", "error")
                    else None
                )
                text = "".join(
                    block["text"]
                    for block in item.get("content", [])
                    if block.get("type") == "text"
                )
                await emit({"type": "answer", "text": "" if failure else text})
                if item.get("stopReason") == "length":
                    # Keep the partial answer visible, but never count the turn as completed.
                    failure = (
                        "Incomplete response. The model reached its output limit. "
                        "Check for any completed actions before trying again."
                    )
                finished = bool(text) and not failure
            elif kind in ("tool_execution_start", "tool_execution_end"):
                if kind == "tool_execution_start":
                    self.calls += 1
                    if self.calls > env.MAX_TOOL_CALLS_PER_EPISODE:
                        raise Problem("Tool limit reached. Start a new chat.")
                status = (
                    "running"
                    if kind.endswith("_start")
                    else ("error" if event.get("isError") else "done")
                )
                await emit(
                    {
                        "type": "tool",
                        "name": event["toolName"],
                        "status": status,
                        "call": event["toolCallId"],
                    }
                )
            elif kind == "auto_retry_start":
                await emit({"type": "notice", "message": "Pi is retrying a provider request."})
            elif kind == "agent_settled":
                if failure or event.get("aborted") or not accepted:
                    raise Problem(failure or FAILED_TURN)
                if not finished:
                    raise Problem(
                        "Pi finished without a text response. Check any workspace changes."
                    )
                return
