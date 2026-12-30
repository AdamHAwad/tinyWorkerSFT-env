"""Build other targets from verified inputs on the Mac. No target code is run."""

from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import re
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from portable import build, fetch
from tweval import contract, env

HERE = Path(__file__).resolve().parent
OUT = HERE.parent / "dist"
NATIVE = {
    "caio",
    "cffi",
    "cryptography",
    "pydantic-core",
    "pyyaml",
    "rpds-py",
    "watchfiles",
    "websockets",
}
WINDOWS_BINDINGS = {
    "win32/" + name + ".pyd"
    for name in (
        "_win32sysloader",  # Imported by pywintypes in embedded (non-frozen) CPython.
        "win32api",
        "win32console",
        "win32event",
        "win32file",
        "win32job",
        "win32pipe",
        "win32process",
        "win32security",
    )
} | {
    "win32/lib/pywintypes.py",
    "win32/lib/win32con.py",
    "win32/lib/winerror.py",
    "win32/lib/ntsecuritycon.py",
    "pywin32_system32/pywintypes313.dll",
}


def common(pi, *, lean=False):
    """Only reviewed, pure-Python wheel files and bundled Pi scripts cross platforms."""
    expected = json.loads(build.LOCK.read_bytes())
    packages = build.dependencies()
    if {n: d.version for n, d in packages.items()} != expected["wheels"]:
        raise ValueError("Local Python wheel versions changed.")
    if lean:
        from portable.intel import RUNTIME_PACKAGES

        packages = {k: v for k, v in packages.items() if k in RUNTIME_PACKAGES}
    selected = {k: d for k, d in packages.items() if k not in NATIVE}
    for name, dist in selected.items():
        if "root-is-purelib: true" not in dist.read_text("WHEEL").lower():
            raise ValueError(f"Missing native build rule for {name}")
    records = dict(build.python_packages(selected))
    records.update(build.pi_files(pi))
    del records["engine/pi-cli"]
    records.update(
        {"notices/" + name: build.bundle.read(HERE, "notices/" + name) for name in build.NOTICES}
    )
    records["notices/Pi-dependencies.txt"] = build.pi_notices(pi)
    return records, {n: d.version for n, d in selected.items()}


def wheel_files(name, record):
    with zipfile.ZipFile(fetch.checked(record)) as archive:
        for member in archive.infolist():
            if member.is_dir():
                continue
            path = member.filename
            parts = build.safe_path(path)
            if {"test", "tests", "__pycache__"}.intersection(parts) or path.endswith(
                (".pyc", ".pth")
            ):
                continue
            if parts[0].endswith(".dist-info"):
                if parts[1] not in {
                    "METADATA",
                    "WHEEL",
                    "entry_points.txt",
                    "licenses",
                } and not re.match(r"(?i)(license|notice|copying|authors)", parts[1]):
                    continue
            elif name == "pywin32" and path not in WINDOWS_BINDINGS:
                # This is not a desktop Python install. Exclude installers,
                # registry hooks, COM services, PythonWin, demos and CLI scripts.
                continue
            if parts[0].endswith(".data"):
                raise ValueError(f"Unmapped wheel data: {path}")
            yield "engine/packages/" + path, archive.read(member)


def embedded_python(record):
    with zipfile.ZipFile(fetch.checked(record)) as archive:
        for member in archive.infolist():
            name = member.filename
            if len(build.safe_path(name)) != 1:
                raise ValueError("Unexpected embedded CPython layout.")
            if name in ("pythonw.exe", "python.cat", "winsound.pyd"):
                continue
            # The ARM64 embed zip also includes an x64-tagged runtime file.
            # None of our native ARM64 modules imports that DLL.
            if record["filename"].endswith("-arm64.zip") and name == "vcruntime140_1.dll":
                continue
            body = archive.read(member)
            if name == "python313._pth":
                if [
                    r.strip() for r in body.splitlines() if r.strip() and not r.startswith(b"#")
                ] != [b"python313.zip", b"."]:
                    raise ValueError("Review the embedded interpreter search path.")
            yield "engine/python/" + name, body


def standalone_python(record):
    with tarfile.open(fetch.checked(record)) as archive:
        for m in archive:
            if not m.isfile():
                continue
            filename = m.name
            if filename == "python/bin/python3.13":
                yield "engine/" + filename, archive.extractfile(m).read()
                continue
            if not filename.startswith("python/lib/python3.13/"):
                continue
            parts = build.safe_path(filename)
            if set(parts).intersection(
                {
                    "tests",
                    "test",
                    "__pycache__",
                    "site-packages",
                    "venv",
                    "ensurepip",
                    "turtledemo",
                    "idlelib",
                    "tkinter",
                }
            ):
                continue
            if not filename.endswith(".py") and filename != "python/lib/python3.13/LICENSE.txt":
                continue
            body = archive.extractfile(m).read()
            if parts[-1].startswith("_sysconfigdata_"):
                body += (
                    b"\nimport sys\nfor k,v in build_time_vars.items():\n"
                    b"    if isinstance(v,str): build_time_vars[k]=v.replace('/install/', sys.base_prefix + '/')\n"
                )
            yield "engine/" + filename, body
    yield (
        "engine/python/lib/python3.13/lib-dynload/README.txt",
        b"Keep this directory for CPython's relative path discovery.\n",
    )


def target_node(record):
    path = fetch.checked(record)
    if path.suffix == ".exe":
        return "engine/node.exe", path.read_bytes()
    with tarfile.open(path) as archive:
        item = archive.getmember(path.name.removesuffix(".tar.xz") + "/bin/node")
        if not item.isfile():
            raise ValueError("No standalone Node binary.")
        return "engine/node", archive.extractfile(item).read()


def merge(files, items):
    for key, body in items:
        if key in files:
            raise ValueError(f"Conflicting release file {key}")
        files[key] = body


def handoff(target):
    system, cpu = target.split("-")
    win = system == "windows"
    mac = system == "macos"
    bits = "Intel/AMD x64" if cpu == "x64" else "ARM64"
    command = r".\Start.cmd" if win else "./Start.command" if mac else "./start.sh"
    shell = "powershell" if win else "sh"
    if win:
        name = f"Windows {bits}"
        steps = "Use **Extract All** in File Explorer to a short local path. Double-click **Start.cmd**."
        support = (
            "Use the package that matches Settings → System → About → System type. "
            "The target is Windows 11. Do not launch from inside the zip. "
            "Named logins use NTFS hard links and should be used by one server at a time. "
            "Windows temporary paths can contain a local username, which Pi may include in model context."
        )
        storage = r"%LOCALAPPDATA%\tinyWorker\Profiles\NAME\pi"
        example = r"C:\Private\desktop-client.json"
        agent = r'From PowerShell run `Start-Process -FilePath "$PWD\Start.cmd" -WorkingDirectory "$PWD"` to leave a console open for the participant.'
        loader = {"Start.cmd": (HERE / "Start.cmd").read_text().replace("\n", "\r\n").encode()}
    elif mac:
        name = "Intel Mac"
        steps = (
            "**Experimental Mac package.** This package is not notarized. macOS may block a browser "
            "download, including the launcher and bundled runtimes. Leave security controls on. "
            "Extract the **whole zip** with Archive Utility. Double-click **Start.command**."
        )
        support = (
            "This is an x86_64 build targeting macOS 13.5 or newer. It uses a smaller in-process mock "
            "transport for Intel with the shared handlers, schemas and validation rules. "
            "The package is not notarized."
        )
        storage = "~/Library/Application Support/tinyWorker/Profiles/NAME/pi"
        example = "/absolute/path/to/desktop-client.json"
        agent = 'Run `/usr/bin/open "$PWD/Start.command"` to leave a Terminal window open for the participant.'
        shim = (HERE / "Start.command").read_text().replace("an Apple Silicon Mac", "an Intel Mac")
        shim = (
            shim.replace("= arm64", "= x86_64")
            .replace(
                "Use a native Apple Silicon terminal. Intel and Rosetta are unsupported.",
                "Use the Apple Silicon build on this processor.",
            )
            .replace('[ -x "$root/engine/pi-cli" ]', '[ -f "$root/engine/pi/dist/bundle/cli.js" ]')
        )
        loader = {"Start.command": shim.encode()}
    else:
        name = f"Linux {bits}"
        steps = f"Extract the entire archive with `tar -xzf tinyworker-{target}.tar.gz`. Open a terminal in the extracted folder and run `./start.sh`."
        support = (
            "Target a desktop Linux system with glibc 2.28 or newer, libstdc++, a standard shell "
            "and an executable temporary filesystem. Alpine/musl and 32-bit systems are unsupported. "
            "If xdg-open is unavailable, open the printed link locally in a browser on this machine."
        )
        storage = "~/.local/share/tinyWorker/Profiles/NAME/pi"
        example = "/absolute/path/to/desktop-client.json"
        agent = "Run `./start.sh` in a persistent terminal and keep the session running for the participant."
        arch = "x86_64" if cpu == "x64" else "aarch64"
        loader = {"start.sh": (HERE / "start.sh").read_text().replace("@ARCH@", arch).encode()}

    source = (HERE / "README.md").read_text()
    try_it = source.split("## Try it offline")[1].split("## Compatibility")[0]
    optional = source[source.index("## Choose a provider") :]
    optional = optional.replace(
        "~/Library/Application Support/tinyWorker/Profiles/NAME/pi", storage
    )
    optional = optional.replace("/absolute/path/to/desktop-client.json", example)
    optional = optional.replace(
        "The packaged agent path has been exercised with synthetic HTTP peers.",
        "This target needs its own offline check on the destination machine.",
    )
    common_guide = (HERE.parent / "README.md").read_text()
    optional += "\n" + common_guide[common_guide.index("## Authorize Google") :]
    optional = optional.replace("/absolute/path/to/desktop-client.json", example)
    if win:
        optional = optional.replace(
            "`/tmp/tinyworker-*`", "the user's local temporary or named profile directory"
        )
    readme = f"""# tinyWorker for {name}

{steps} Keep the terminal open. Press Ctrl+C there to stop. The supplied Python, Node and Pi need no installation or checkout. You need a modern browser on the same device.

> Ask your agent to read AGENTS.md in this folder, run the offline check and start mock chat. Leave the terminal open. Do not log in or install anything.

## Try it offline{try_it}## Compatibility and trust

{support}

Run the offline check on your machine before connecting accounts. Keep the folder intact and store personal files elsewhere. An OS warning or a failed check is a reason to stop and inspect the source and digest with the owner. Do not disable security settings. The separate SHA-256 digest can help check your download. The included CONTENTS.json checks for damaged files and cannot identify the sender.

{optional}"""
    readme = readme.replace("./Start.command", command).replace("```sh\n", "```" + shell + "\n")
    guide = f"""# Start tinyWorker for {name}

Work in this extracted folder. {steps} For an agent-assisted launch, use the steps below instead of launching twice. The folder contains all app runtimes. No installation, checkout, login, global profile, network service or model download is needed.

1. Run `{command} --check` here. It uses only the bundled Pi and synthetic Workspace. Stop on errors and report them without changing security settings.
2. After a successful check, start the app once. {agent} If you launched a separate window, distinguish requesting the launch from observing that the UI opened.
3. The default is a fresh profile and fictional workspace. Keep the private local URL out of chat and logs. Tell the participant to try **List my tasks** and press Ctrl+C in the app terminal to stop.

The participant can choose Use OpenRouter in the model picker and enter their own key privately. Never ask them to share a key with an agent. Google consent is separate. Starting chat requires neither. See README.md for profile options and troubleshooting.
"""
    return {**loader, "AGENTS.md": guide.encode(), "README.md": readme.encode()}


def archive_linux(path, files):
    with (
        path.open("wb") as raw,
        gzip.GzipFile(fileobj=raw, mode="wb", filename="", mtime=0, compresslevel=6) as compressed,
        tarfile.open(fileobj=compressed, mode="w") as archive,
    ):
        for name, data in sorted(files.items()):
            item = tarfile.TarInfo("tinyworker/" + name)
            item.mode = 0o755 if name in build.EXECUTABLES or name == "start.sh" else 0o644
            item.size = len(data)
            archive.addfile(item, io.BytesIO(data))
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def assemble(target, pi):
    windows = target.startswith("windows")
    intel = target == "macos-x64"
    inputs = fetch.TARGETS[target]
    files, wheels = common(pi, lean=intel)
    merge(files, [target_node(inputs["node"])])
    source = embedded_python if windows else standalone_python
    merge(files, source(inputs["python"]))
    for name, record in inputs["wheels"].items():
        if intel and name not in {"rpds-py", "websockets", "tzdata"}:
            continue
        merge(files, wheel_files(name, record))
        wheels[name] = record["filename"].split("-")[1]
    app = build.application()
    for discard in ("AGENTS.md", "README.md", "Start.command"):
        del app[discard]
    if intel:
        from portable.intel import adapt

        adapt(app)
    merge(files, app.items())
    merge(files, handoff(target).items())
    build.validate(files)
    manifest = {
        "platform": target,
        "version": build.workbench.VERSION,
        "python": build.PYTHON,
        "pi": env.PI_VERSION,
        "node": build.NODE,
        "wheels": wheels,
        "mockTransport": "local-handler" if intel else "fastmcp",
        "toolHash": contract.contract_hash(),
        "files": {k: build.sha(v) for k, v in files.items()},
    }
    files["CONTENTS.json"] = build.encoded(manifest)
    return files


def package(target, pi):
    files = assemble(target, pi)
    linux = target.startswith("linux")
    filename = "tinyworker-" + target + (".tar.gz" if linux else ".zip")
    out = OUT / filename
    with tempfile.TemporaryDirectory(dir=OUT) as directory:
        temp = Path(directory) / filename
        digest = (archive_linux if linux else build.write_archive)(temp, files)
        temp.replace(out)
        (OUT / (filename + ".sha256")).write_text(digest + "  " + filename + "\n")
    print(filename, digest, len(files), "files", out.stat().st_size, "bytes", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pi-root", type=Path, required=True)
    parser.add_argument("target", choices=sorted(fetch.TARGETS), nargs="+")
    args = parser.parse_args()
    for target in args.target:
        package(target, args.pi_root.resolve())
