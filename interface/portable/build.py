"""Make an offline Apple Silicon zip using existing runtime files only.

Run with the prepared CPython environment and an explicit standalone Node and
Pi package. This builder contains no downloader, installer or account access.
"""

from __future__ import annotations

import argparse
import ast
import base64
import hashlib
import json
import os
import platform
import re
import subprocess
import sys
import sysconfig
import tarfile
import tempfile
import zipfile
from importlib import metadata
from pathlib import Path, PurePosixPath

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import bundle
import workbench  # selects the reviewed runtime before importing tweval
from portable import fetch
from tweval import contract, env

HERE = Path(__file__).resolve().parent
PYTHON = "3.13.14"
NODE = "24.24.0"
ARCHIVE = "tinyworker-macos-arm64.zip"
LOCK = HERE / "engine.lock.json"
EXECUTABLES = {"engine/python/bin/python3.13", "engine/pi-cli", "engine/node", "Start.command"}
NOTICES = ("Node-LICENSE.txt", "Pi-LICENSE.txt")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def encoded(value):
    return (json.dumps(value, sort_keys=True, indent=2, ensure_ascii=False) + "\n").encode()


def safe_path(name):
    parts = PurePosixPath(name).parts
    if (
        not parts
        or name.startswith("/")
        or ".." in parts
        or "\\" in name
        or str(PurePosixPath(name)) != name
    ):
        raise ValueError(f"Unexpected path {name!r}")
    return parts


def dependencies():
    """Follow the declared dependencies and platform markers from the direct pins."""
    needs = [
        Requirement(r.strip())
        for r in (bundle.ROOT / "requirements.txt").read_text().splitlines()
        if r.strip() and not r.startswith("#")
    ]
    packages = {}
    seen = set()
    while needs:
        req = needs.pop()
        name = canonicalize_name(req.name)
        if req.url or name in {"tweval", "pip", "pytest", "ruff"}:
            raise ValueError(f"Unexpected dependency {name}")
        dist = metadata.distribution(name)
        if dist.version not in req.specifier:
            raise ValueError(f"{req} is required, found {dist.version}")
        packages[name] = dist
        for extra in req.extras or {""}:
            if (name, extra) in seen:
                continue
            seen.add((name, extra))
            for item in dist.requires or ():
                dep = Requirement(item)
                if dep.marker is None or dep.marker.evaluate({"extra": extra}):
                    needs.append(dep)
    return packages


def python_packages(packages):
    sites = Path(sysconfig.get_path("purelib")).resolve()
    for name, dist in sorted(packages.items()):
        if Path(dist.locate_file("")).resolve() != sites or not dist.files:
            raise ValueError(f"Expected an installed wheel for {name}")
        for entry in dist.files:
            # RECORD lists CLI shims outside the environment. Never follow them.
            if ".." in entry.parts or entry.suffix in {".pyc", ".pyo"}:
                continue
            parts = safe_path(str(entry))
            if {"tests", "test", "__pycache__"}.intersection(parts):
                continue
            if parts[0].endswith(".dist-info"):
                if parts[1] not in {
                    "METADATA",
                    "WHEEL",
                    "entry_points.txt",
                    "licenses",
                } and not re.match(r"(?i)(licen[cs]e|notice|copying|authors)", parts[1]):
                    continue
            if entry.suffix in {".pth", ".egg-link"} or entry.name in (
                "sitecustomize.py",
                "usercustomize.py",
            ):
                raise ValueError(f"Unexpected Python startup file in {name}")
            data = bundle.read(sites, str(entry))
            check = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).decode().rstrip("=")
            if not entry.hash or entry.hash.mode != "sha256" or entry.hash.value != check:
                raise ValueError(f"Wheel hash mismatch in {name} for {entry}")
            yield "engine/packages/" + str(entry), data


def stdlib():
    """Static python-build-standalone interpreter plus its relocatable library."""
    root = Path(sys.base_prefix).resolve()
    yield "engine/python/bin/python3.13", bundle.read(root, "bin/python3.13")
    lib = root / "lib/python3.13"
    yield "engine/python/lib/python3.13/LICENSE.txt", bundle.read(lib, "LICENSE.txt")
    # CPython probes for this directory before setting its relocated exec_prefix.
    # This build statically includes the native standard modules the app uses.
    yield (
        "engine/python/lib/python3.13/lib-dynload/README.txt",
        (b"Keep this directory in place for CPython runtime path detection.\n"),
    )
    omit = {
        "site-packages",
        "ensurepip",
        "venv",
        "idlelib",
        "tkinter",
        "turtledemo",
        "config-3.13-darwin",
        "lib-dynload",
        "test",
        "tests",
        "__pycache__",
    }
    for file in sorted(lib.rglob("*.py")):
        rel = file.relative_to(lib)
        if omit.intersection(rel.parts):
            continue
        data = bundle.read(lib, str(rel))
        if file.name == "_sysconfigdata__darwin_darwin.py":
            # uv has expanded this interpreter's installation prefix. Compute
            # it at runtime instead, even after moving a folder containing spaces.
            tree = ast.parse(data)
            values = ast.literal_eval(tree.body[0].value)
            values = {
                k: v.replace(str(root), "{prefix}") if isinstance(v, str) else v
                for k, v in values.items()
            }
            data = (
                "import sys\nbuild_time_vars = "
                + repr(values)
                + "\nfor k, v in build_time_vars.items():\n"
                "    if isinstance(v, str):\n"
                "        build_time_vars[k] = v.replace('{prefix}', sys.base_prefix)\n"
            ).encode()
        yield "engine/python/lib/python3.13/" + str(rel), data


def pi_files(package):
    meta = json.loads(bundle.read(package, "package.json"))
    if meta["name"] != "@earendil-works/pi-coding-agent" or meta["version"] != env.PI_VERSION:
        raise ValueError("Use the project Pi version.")
    names = [
        "package.json",
        "dist/modes/interactive/theme/dark.json",
        "dist/modes/interactive/theme/light.json",
        *(str(p.relative_to(package)) for p in sorted((package / "dist/bundle").rglob("*.js"))),
    ]
    if meta["bin"]["pi"] != "dist/bundle/cli.js" or "dist/bundle/cli.js" not in names:
        raise ValueError("The Pi entry point changed.")
    # Pi's published CLI bundles its providers. The image resize worker
    # dynamically imports Photon, which in turn opens its sibling WASM file.
    photon = "node_modules/@silvia-odwyer/photon-node/"
    names.extend(
        photon + file
        for file in ("package.json", "photon_rs.js", "photon_rs_bg.wasm", "LICENSE.md")
    )
    for name in names:
        yield "engine/pi/" + name, bundle.read(package, name)
    yield "engine/pi-cli", bundle.read(HERE, "pi-cli")


def pi_notices(package):
    """Retain local dependency attribution without redistributing a node_modules tree."""
    entries = {}
    for meta in sorted((package / "node_modules").rglob("package.json")):
        parent = meta.parent
        if not (
            parent.parent.name == "node_modules"
            or (parent.parent.name.startswith("@") and parent.parent.parent.name == "node_modules")
        ):
            continue
        info = json.loads(bundle.read(package, str(meta.relative_to(package))))
        key = info["name"] + "@" + info["version"]
        notices = [key, "License: " + str(info.get("license", "see package"))]
        for p in sorted(parent.iterdir()):
            if p.is_file() and re.match(r"(?i)^(licen[cs]e|copying|notice)([.-].*)?$", p.name):
                notices.append(
                    bundle.read(package, str(p.relative_to(package))).decode(errors="replace")
                )
        entries[key] = "\n".join(notices)
    return (
        "Pi npm dependency notices\n\n" + "\n\n".join(entries[k] for k in sorted(entries)) + "\n"
    ).encode()


def native_check(path):
    """Object files must link to macOS itself, never to an installed toolchain."""

    def output(cmd, *args):
        return subprocess.check_output(["/usr/bin/" + cmd, *args, str(path)], text=True)

    if "arm64" not in output("lipo", "-archs").split():
        raise ValueError(f"Native file lacks arm64 support: {path.name}")
    commands = output("otool", "-arch", "arm64", "-l")
    minimum = (0, 0)
    for block in commands.split("Load command "):
        for line in block.splitlines():
            parts = line.strip().split()
            if len(parts) < 2:
                continue
            if parts[0] == "minos":
                minimum = tuple(map(int, parts[1].split(".")))
            if parts[0] == "name" and "LC_ID_DYLIB" not in block and "DYLIB" in block:
                if not parts[1].startswith(("/System/Library/", "/usr/lib/")):
                    raise ValueError(f"External native library in {path.name}: {parts[1]}")
            if (
                parts[0] == "path"
                and "LC_RPATH" in block
                and not parts[1].startswith(("@loader_path", "@executable_path"))
            ):
                raise ValueError(f"Absolute run path in {path.name}")
    return minimum


def runtime(pi):
    # Hash the complete official archive before extracting or running any member.
    with tarfile.open(fetch.checked(fetch.MAC_NODE)) as archive:
        package = fetch.MAC_NODE["filename"].removesuffix(".tar.xz")
        member = archive.getmember(package + "/bin/node")
        if not member.isfile() or member.size > 250 * 1024 * 1024:
            raise ValueError("Unexpected Node binary.")
        if archive.extractfile(package + "/LICENSE").read() != bundle.read(
            HERE, "notices/Node-LICENSE.txt"
        ):
            raise ValueError("Review the new Node license.")
        with tempfile.TemporaryDirectory() as tmp:
            node = Path(tmp) / "node"
            node.write_bytes(archive.extractfile(member).read())
            node.chmod(0o700)
            return collect_runtime(node, pi)


def collect_runtime(node, pi):
    if (platform.system(), platform.machine(), platform.python_version()) != (
        "Darwin",
        "arm64",
        PYTHON,
    ):
        raise ValueError(f"Build on Apple Silicon with CPython {PYTHON}.")
    node = node.resolve(strict=True)
    pi = pi.resolve(strict=True)
    version = subprocess.check_output(
        [str(node), "--version"], env={"PATH": "/usr/bin:/bin", "HOME": "/var/empty"}, text=True
    ).strip()
    if version != "v" + NODE:
        raise ValueError(f"Use a standalone Node {NODE}.")
    packages = dependencies()
    native = [node, Path(sys.base_prefix).resolve() / "bin/python3.13"]
    native += [
        Path(f.locate())
        for d in packages.values()
        for f in d.files
        if f.suffix in {".so", ".dylib"}
    ]
    minimum = max(native_check(p) for p in native)
    files = {
        "engine/node": node.read_bytes(),
        "notices/Pi-dependencies.txt": pi_notices(pi),
        **{"notices/" + file: bundle.read(HERE, "notices/" + file) for file in NOTICES},
    }
    for add in (stdlib(), python_packages(packages), pi_files(pi)):
        for name, data in add:
            if name in files:
                raise ValueError(f"Repeated runtime path {name}")
            files[name] = data
    lock = {
        "platform": "darwin-arm64",
        "minimumNativeTarget": ".".join(map(str, minimum)),
        "python": PYTHON,
        "node": NODE,
        "pi": env.PI_VERSION,
        "pythonBuild": (Path(sys.base_prefix) / "BUILD").read_text().strip(),
        "wheels": {name: pkg.version for name, pkg in packages.items()},
        "nodeArchive": fetch.MAC_NODE,
        "nodeSha256": sha(files["engine/node"]),
        "pythonSha256": sha(files["engine/python/bin/python3.13"]),
        "engineSha256": sha(encoded({k: sha(v) for k, v in files.items() if k != "engine/pi-cli"})),
    }
    return files, lock


def application():
    app = bundle.app_files()
    guide = app.pop("README.md").decode()
    del app["requirements.txt"]
    section = "## Authorize Google and validate one read"
    if guide.count(section) != 1:
        raise ValueError("Review participant setup instructions.")
    return {
        **{"app/" + name: data for name, data in app.items()},
        "app/launch.py": bundle.read(HERE, "launch.py"),
        "Start.command": bundle.read(HERE, "Start.command"),
        "AGENTS.md": bundle.read(HERE, "agent-guide.md"),
        "README.md": bundle.read(HERE, "README.md")
        + b"\n"
        + (section + guide.split(section)[1]).encode(),
    }


def validate(files):
    forbidden = [
        str(Path.home()).encode(),
        str(workbench.ROOT.parent).encode(),
        str(sys.prefix).encode(),
    ]
    names = set()
    for name, data in files.items():
        parts = safe_path(name)
        if (
            name.casefold() in names
            or any(
                x.startswith(".") or x in {"__pycache__", "tests", "site-packages"} for x in parts
            )
            or name.endswith((".pyc", ".pth", ".egg-link", ".xlsx", ".xls", ".sqlite", ".log"))
            or parts[-1]
            in {
                "auth.json",
                "models.json",
                "models-store.json",
                "settings.json",
                "mcp.json",
                "client.json",
                "direct_url.json",
            }
            or any(marker in data for marker in forbidden)
        ):
            raise ValueError(f"Refusing unexpected or machine-specific content in {name}")
        names.add(name.casefold())


def write_archive(target, files):
    with zipfile.ZipFile(target, "w") as archive:
        for name, data in sorted(files.items()):
            info = zipfile.ZipInfo("tinyworker/" + name)
            info.create_system = 3
            info.external_attr = (0o100755 if name in EXECUTABLES else 0o100644) << 16
            archive.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=6)
    with zipfile.ZipFile(target) as archive:
        if archive.testzip() is not None:
            raise ValueError("Zip verification failed.")
    with target.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pi-root", type=Path, required=True)
    parser.add_argument(
        "--record-lock", action="store_true", help="record reviewed binary and wheel inputs only"
    )
    args = parser.parse_args()
    files, lock = runtime(args.pi_root)
    validate(files)
    if args.record_lock:
        LOCK.write_bytes(encoded(lock))
        print("Recorded", len(files), "runtime files. Review", LOCK)
        return
    if encoded(lock) != LOCK.read_bytes():
        raise SystemExit("The engine differs from the reviewed lock. Check local runtime inputs.")
    files.update(application())
    validate(files)
    manifest = {
        **lock,
        "version": workbench.VERSION,
        "mockTransport": "fastmcp",
        "toolHash": contract.contract_hash(),
        "files": {k: sha(v) for k, v in files.items()},
    }
    files["CONTENTS.json"] = encoded(manifest)
    out = bundle.ROOT / "dist"
    out.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        archive = Path(tmp) / ARCHIVE
        digest = write_archive(archive, files)
        alias = archive.with_name("tinyworker.zip")
        os.link(archive, alias)
        archive.replace(out / ARCHIVE)
        alias.replace(out / alias.name)
        (out / (ARCHIVE + ".sha256")).write_text(digest + "  " + ARCHIVE + "\n")
    print(out / ARCHIVE, digest, len(files), "files")


if __name__ == "__main__":
    main()
