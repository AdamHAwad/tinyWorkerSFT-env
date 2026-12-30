"""Offline cross-build inspection. No downloaded executable runs in this check."""

from __future__ import annotations

import hashlib
import io
import json
import re
import struct
import sys
import tarfile
import zipfile
from email import message_from_bytes
from pathlib import Path

from packaging.markers import default_environment
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "dist"


def u16(data, offset):
    return struct.unpack_from("<H", data, offset)[0]


def u32(data, offset):
    return struct.unpack_from("<I", data, offset)[0]


def pe_imports(data, arm):
    pe = u32(data, 0x3C)
    assert data[:2] == b"MZ" and data[pe : pe + 4] == b"PE\0\0"
    assert u16(data, pe + 4) == (0xAA64 if arm else 0x8664)
    opt = pe + 24
    assert u16(data, opt) == 0x20B
    sections = opt + u16(data, pe + 20)

    def offset(address):
        for index in range(u16(data, pe + 6)):
            p = sections + 40 * index
            start = u32(data, p + 12)
            if start <= address < start + u32(data, p + 16):
                return u32(data, p + 20) + address - start
        raise ValueError("Invalid import address")

    table = u32(data, opt + 120)
    if not table:
        return
    p = offset(table)
    while addr := u32(data, p + 12):
        pos = offset(addr)
        yield data[pos : data.index(b"\0", pos)].decode("ascii").lower()
        p += 20


def elf_imports(data, arm):
    assert data[:6] == b"\x7fELF\x02\x01"
    assert u16(data, 18) == (183 if arm else 62)
    table = struct.unpack_from("<Q", data, 40)[0]
    sections = [
        struct.unpack_from("<IIQQQQIIQQ", data, table + i * u16(data, 58))
        for i in range(u16(data, 60))
    ]
    for entry in sections:
        if entry[1] != 6:
            continue
        strings = sections[entry[6]][4]
        for p in range(entry[4], entry[4] + entry[5], entry[9]):
            tag, index = struct.unpack_from("<QQ", data, p)
            if tag == 1:
                start = strings + index
                yield data[start : data.index(b"\x00", start)].decode("ascii")


def contents(path):
    if path.suffix == ".zip":
        with zipfile.ZipFile(path) as f:
            for item in f.infolist():
                assert item.external_attr >> 28 != 10
                yield item.filename, f.read(item), (item.external_attr >> 16) & 0o777
    else:
        with tarfile.open(path) as f:
            for item in f:
                assert item.isfile()
                yield item.name, f.extractfile(item).read(), item.mode


def check_dependencies(target, metadata, manifest):
    # Wheel requirements can differ even when a package has the same version.
    # Resolve platform markers for the recipient, independently from the build Mac.
    system, cpu = target.split("-")
    os_name, platform, family, x64, arm = {
        "windows": ("nt", "win32", "Windows", "AMD64", "ARM64"),
        "linux": ("posix", "linux", "Linux", "x86_64", "aarch64"),
        "macos": ("posix", "darwin", "Darwin", "x86_64", "arm64"),
    }[system]
    marker = {
        **default_environment(),
        "extra": "",
        "os_name": os_name,
        "sys_platform": platform,
        "platform_system": family,
        "platform_machine": arm if cpu == "arm64" else x64,
        "python_full_version": manifest["python"],
        "python_version": manifest["python"].rsplit(".", 1)[0],
    }
    versions = {name: msg["Version"] for name, msg in metadata.items()}
    assert versions == manifest["wheels"], target
    for name, msg in metadata.items():
        for dependency in msg.get_all("Requires-Dist", []):
            req = Requirement(dependency)
            if req.marker and not req.marker.evaluate(marker):
                continue
            version = versions.get(canonicalize_name(req.name))
            assert version and version in req.specifier, (target, name, req, version)


def verify(target):
    linux, win = target.startswith("linux"), target.startswith("windows")
    arm = target.endswith("arm64")
    path = OUT / ("tinyworker-" + target + (".tar.gz" if linux else ".zip"))
    with path.open("rb") as stream:
        assert (
            hashlib.file_digest(stream, "sha256").hexdigest()
            == Path(str(path) + ".sha256").read_text().split()[0]
        )
    records, imports, installed, native, required, permissions = {}, set(), set(), [], set(), {}
    launcher = "start.sh" if linux else "Start.cmd" if win else "Start.command"
    needed = {
        launcher,
        "README.md",
        "AGENTS.md",
        "app/launch.py",
        "app/web/app.js",
        "app/web/index.html",
        "engine/pi/dist/bundle/cli.js",
        "engine/python/python.exe" if win else "engine/python/bin/python3.13",
        "engine/node.exe" if win else "engine/node",
    }
    if win:
        needed |= {
            "engine/python/python313.zip",
            "engine/python/python313._pth",
            "engine/packages/tzdata/zoneinfo/America/New_York",
            # MCP imports pywintypes on startup. Embedded CPython requires its
            # Python-level loader even though it is absent from DLL import tables.
            "engine/packages/win32/lib/pywintypes.py",
            "engine/packages/win32/_win32sysloader.pyd",
            "engine/packages/pywin32_system32/pywintypes313.dll",
            "engine/packages/win32/win32api.pyd",
            "engine/packages/win32/lib/win32con.py",
            "engine/packages/win32/win32job.pyd",
        }
    manifest = None
    metadata = {}
    folded = set()
    for outer, data, mode in contents(path):
        assert (
            outer.startswith("tinyworker/") and ".." not in Path(outer).parts and "\\" not in outer
        )
        name = outer.removeprefix("tinyworker/")
        assert name.casefold() not in folded and not name.startswith("/")
        folded.add(name.casefold())
        if name == "CONTENTS.json":
            manifest = json.loads(data)
            continue
        if name.endswith(".dist-info/METADATA"):
            info = message_from_bytes(data)
            package = canonicalize_name(info["Name"])
            assert package not in metadata, package
            metadata[package] = info
        if win:
            assert len(outer) < 200, outer
            assert not any(
                re.fullmatch(r"(?i)con|prn|nul|aux|(?:lpt|com)\d", p.split(".")[0])
                for p in Path(outer).parts
            )
        for marker in (
            str(Path.home()).encode(),
            str(ROOT.parent).encode(),
            b"_editable_impl_tweval",
        ):
            assert marker not in data, name
        assert not name.endswith((".pyc", ".pth", ".xlsx", ".xls", ".sqlite", ".log", ".egg-link"))
        assert Path(name).name not in {
            "auth.json",
            "models.json",
            "settings.json",
            "mcp.json",
            "client.json",
            "direct_url.json",
        }
        assert name.startswith("engine/packages/") or "v1" not in name.split("/")
        assert not any(
            x in name.split("/")
            for x in ("tests", ".git", "__pycache__", "episodes", "worlds", "results")
        )
        records[name] = hashlib.sha256(data).hexdigest()
        permissions[name] = mode
        installed.add(Path(name).name.lower())
        if name == "engine/python/python313.zip":
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                assert z.testzip() is None and "os.pyc" in z.namelist()
        if name == "README.md" or name == "AGENTS.md":
            assert (launcher + " --check").encode() in data and b"pip install" not in data
        if win and name.lower().endswith((".exe", ".pyd", ".dll")):
            native.append(name)
            imports.update(pe_imports(data, arm))
        if linux and (
            name in {"engine/node", "engine/python/bin/python3.13"} or ".so" in name.split("/")[-1]
        ):
            native.append(name)
            imports.update(elf_imports(data, arm))
            required.update(
                tuple(map(int, m.split(b"."))) for m in re.findall(rb"GLIBC_(\d+\.\d+)", data)
            )
    assert manifest and manifest["files"] == records and needed <= set(records)
    check_dependencies(target, metadata, manifest)
    assert manifest["platform"] in {target, target.replace("macos-", "darwin-")}
    assert (
        manifest["pi"] == "1.7.0"
        and manifest["toolHash"]
        == "5b01403ab4c9a25b286fc7375c92c68225eae80b50011f8a1071d8370129e7f4"
    )
    if not win:
        for name in (launcher, "engine/python/bin/python3.13", "engine/node"):
            assert permissions[name] & 0o111
    if win:
        assert "engine/packages/win32/_win32sysloader.pyd" in native
        missing = imports - installed
        print(
            target,
            "Windows library imports",
            sorted(i for i in missing if not i.startswith(("api-ms-", "ext-ms-"))),
        )
        assert not any(
            n.startswith(
                (
                    "python",
                    "vcruntime",
                    "msvcp",
                    "libssl",
                    "libcrypto",
                    "pywintypes",
                    "libffi",
                    "sqlite",
                )
            )
            for n in missing
        )
    if linux:
        print(
            target,
            "Required libraries",
            sorted(imports - installed),
            "highest glibc symbol",
            max(required),
        )
    print(
        target,
        len(records) + 1,
        "files checked,",
        len(native),
        "PE/ELF files,",
        max(len(n) for n in records),
        "max path",
        flush=True,
    )
    return manifest


if __name__ == "__main__":
    for platform in sys.argv[1:]:
        verify(platform)
