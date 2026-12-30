"""Entry point inside the extracted folder. Use the platform launcher."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

APP = Path(__file__).resolve().parent
ROOT = APP.parent
ENGINE = ROOT / "engine"
SITES = ENGINE / "packages"
START = {"win32": "Start.cmd", "darwin": "Start.command", "linux": "start.sh"}[sys.platform]
PI = ENGINE / ("node.exe" if os.name == "nt" else "node")
ENTRY = ENGINE / "pi/dist/bundle/cli.js"


def verify():
    """Detect incomplete copies. The external zip digest is a separate check."""
    if not (sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode):
        raise SystemExit(f"Launch via {START} to isolate the packaged interpreter.")
    if Path(sys.base_prefix).resolve() != ENGINE / "python" or any(
        not Path(p).resolve().is_relative_to(ENGINE / "python") for p in sys.path
    ):
        raise SystemExit("Unexpected interpreter. Re-extract the complete package.")
    if not (APP / "runtime/src/tweval/contract.py").is_file():
        raise SystemExit("The packaged Workspace runtime is missing.")
    try:
        manifest = json.loads((ROOT / "CONTENTS.json").read_bytes())
        files = manifest["files"]
        for name, digest in files.items():
            path = ROOT / name
            if not path.is_relative_to(ROOT) or ".." in path.parts or path.resolve() != path:
                raise ValueError
            with path.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                    raise ValueError
        # Keep unrelated files, editor backups, and any unlisted module out of
        # the import tree. Finder can add a .DS_Store when opening the folder.
        for base in (APP, ENGINE):
            for path in base.rglob("*"):
                if path.is_symlink() or (
                    not path.is_dir()
                    and path.name not in {".DS_Store", "desktop.ini", "Thumbs.db"}
                    and path.relative_to(ROOT).as_posix() not in files
                ):
                    raise ValueError
    except (OSError, TypeError, AttributeError, ValueError, KeyError):
        raise SystemExit(
            "Package contents changed or are incomplete. Extract a fresh copy."
        ) from None
    sys.path[:0] = [str(APP), str(SITES)]
    if os.name == "nt":
        # Embedded Python deliberately ignores .pth startup code. Expose only
        # the explicit pywin32 directories plus its private DLL dependencies.
        sys.path.extend(str(SITES / rel) for rel in ("win32", "win32/lib", "pywin32_system32"))
        if (SITES / "pywin32_system32").is_dir():
            _DLL_DIRECTORIES.append(os.add_dll_directory(str(SITES / "pywin32_system32")))
    return manifest


_DLL_DIRECTORIES = []


def profile_dir(name: str) -> Path:
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,31}", name) or re.fullmatch(
        r"(?i)con|aux|nul|prn|(?:com|lpt)[0-9]", name
    ):
        raise SystemExit("Choose 1–32 letters, digits, underscores or hyphens for the profile.")
    if os.name == "nt":
        storage = Path(os.environ["LOCALAPPDATA"])
    elif sys.platform == "darwin":
        storage = Path.home() / "Library/Application Support"
    else:
        storage = Path.home() / ".local/share"
    folder = storage.resolve() / "tinyWorker/Profiles" / name / "pi"
    if folder.resolve() != folder:
        raise SystemExit("The named profile must be a private directory without symlinks.")
    return folder


def provider_command(profile, args):
    from workbench.pi import child_environment, private_temp

    provider = args.login or args.logout
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}", provider):
        raise SystemExit("Use a Pi provider ID. Do not put secrets in the command.")
    # Keep login storage separate from interactive Pi settings and sessions.
    # Run Pi's own credential prompt on the terminal, never in chat.
    with private_temp() as temp:
        work = Path(temp)
        profile.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        if any(
            (profile.directory / n).is_symlink()
            for n in ("auth.json", "models.json", "models-store.json")
        ):
            raise SystemExit("Use a dedicated profile without symlinks.")
        command = profile.command(
            "--agent-dir",
            str(profile.directory),
            "auth",
            "login" if args.login else "logout",
            provider,
        )
        if args.api_key:
            command.append("--api-key")
        return subprocess.run(
            command, env=child_environment(work, profile.directory, ()), cwd=work, check=False
        ).returncode


async def self_check(profile, manifest):
    import httpx
    import websockets

    from run import listening
    from tweval import contract
    from workbench.common import SAMPLE

    def block(_):
        raise AssertionError("The offline check cannot use Google.")

    count = sum(len(contract.served_tools(s.key)) for s in contract.servers())
    if contract.contract_hash() != manifest["toolHash"] or count != 93:
        raise RuntimeError("Tool contract mismatch.")
    async with (
        asyncio.timeout(75),
        listening(profile, transport=httpx.MockTransport(block)) as (url, _),
    ):
        origin, key = url.split("/#")
        async with websockets.connect(
            origin.replace("http:", "ws:", 1) + "/chat", origin=origin, proxy=None
        ) as socket:
            await socket.send(key)
            setup = json.loads(await socket.recv())
            if setup.get("problem") or setup.get("pi") != manifest["pi"] or setup["models"]:
                raise RuntimeError("A clean Pi session could not start.")
            await socket.send(
                json.dumps(
                    {
                        "type": "turn",
                        "model": SAMPLE.public(),
                        "mode": "mock",
                        "message": "List my tasks",
                        "zone": "America/New_York",
                    }
                )
            )
            tools, text = [], ""
            while True:
                event = json.loads(await socket.recv())
                if event["type"] == "tool" and event["status"] == "done":
                    tools.append(event["name"])
                if event["type"] == "answer":
                    text += event["text"]
                if event["type"] == "end":
                    break
            if (
                event["status"] != "completed"
                or "kiln shelf" not in text
                or tools != ["tool_search", "mcp__tasks__list_tasks"]
            ):
                raise RuntimeError("Practice chat did not finish.")
    print(
        f"Offline check passed · tinyWorker {manifest['version']} · Python {manifest['python']} · Node {manifest['node']} · "
        f"Pi {manifest['pi']} · {count} mock tools\n"
        "The bundled Pi found and called Tasks and returned the synthetic result. "
        "No provider or Google account was tested."
    )


def open_browser(url):
    try:
        if os.name == "nt":
            os.startfile(url)
            return True
        opener = "/usr/bin/open" if sys.platform == "darwin" else "/usr/bin/xdg-open"
        return (
            subprocess.run(
                [opener, url],
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=10,
            ).returncode
            == 0
        )
    except (OSError, subprocess.TimeoutExpired):
        return False


def main():
    parser = argparse.ArgumentParser(prog=START, description="tinyWorker · local chat")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--version", action="store_true", help="show the packaged app version")
    mode.add_argument(
        "--check", action="store_true", help="verify files and run a local scripted chat"
    )
    mode.add_argument(
        "--login", metavar="PROVIDER", help="use bundled Pi to log in to a named profile"
    )
    mode.add_argument("--logout", metavar="PROVIDER", help="clear that profile's provider login")
    mode.add_argument(
        "--profile-dir", action="store_true", help="print the named provider directory"
    )
    parser.add_argument(
        "--api-key", action="store_true", help="ask Pi to prompt for a key at login"
    )
    parser.add_argument(
        "--profile", metavar="NAME", help="opt into a named Pi profile (default is empty)"
    )
    parser.add_argument("--google-client", type=Path, help="external Desktop client JSON")
    parser.add_argument(
        "--pass-env",
        metavar="VARIABLE",
        action="append",
        default=[],
        help="pass a provider variable by name",
    )
    parser.add_argument("--port", type=int, default=0, help="loopback port (default is random)")
    parser.add_argument(
        "--no-open", action="store_true", help="print a private link instead of opening it"
    )
    args = parser.parse_args()
    if args.check and (args.pass_env or args.google_client or args.profile or args.port):
        parser.error("--check uses a clean profile and a random port. Run it on its own.")
    if args.api_key and not args.login:
        parser.error("--api-key is a prompt switch for --login.")
    if any(x is not None for x in (args.login, args.logout)) or args.profile_dir:
        if not args.profile or args.google_client or args.pass_env:
            parser.error("Use --profile NAME for provider setup, without chat options.")
        if args.login == "" or args.logout == "":
            parser.error("A Pi provider ID is required.")
    if not 0 <= args.port <= 65535:
        parser.error("Use a port in the range 0 to 65535.")
    if args.google_client and args.google_client.resolve().is_relative_to(ROOT):
        parser.error("Keep the Desktop client JSON outside the package.")
    manifest = verify()
    if args.version:
        print("tinyWorker " + manifest["version"])
        return 0
    from run import serve
    from workbench.pi import Profile

    profile = Profile(
        directory=profile_dir(args.profile) if args.profile else None,
        passed=tuple(args.pass_env),
        executable=str(PI),
        node_entry=ENTRY,
        portable_name=args.profile or "",
    )
    if args.profile_dir:
        print(profile.directory)
    elif args.login or args.logout:
        return provider_command(profile, args)
    elif args.check:
        try:
            asyncio.run(self_check(profile, manifest))
        except Exception:
            raise SystemExit(
                "Offline check failed. Check local execution permissions and loopback access."
            ) from None
    else:
        asyncio.run(
            serve(
                profile,
                args.google_client,
                args.port,
                open_browser=None if args.no_open else open_browser,
            )
        )
    return 0


if __name__ == "__main__":
    os.umask(0o077)
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        pass
    except OSError:
        sys.exit(
            "Check that the package can run, the port is free and temporary storage is writable."
        )
