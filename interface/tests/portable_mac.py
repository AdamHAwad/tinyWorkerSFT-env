"""Owner-side release check. The packaged app receives only the OS and its files."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
INTEL = "--intel" in sys.argv
ZIP = HERE.parent / (
    "dist/tinyworker-macos-x64.zip" if INTEL else "dist/tinyworker-macos-arm64.zip"
)


def guard(root):
    hidden = [
        Path.home(),
        HERE.parents[1],
        Path(sys.base_prefix),
        "/opt/homebrew",
        "/usr/local",
        "/Library/Frameworks/Python.framework",
    ]
    rules = " ".join(f"(subpath {json.dumps(str(path))})" for path in hidden)
    return f"""(version 1)
(allow default)
(deny network-outbound (remote ip "*:*"))
(allow network-outbound (remote ip "localhost:*"))
(deny file-read* {rules})
(deny file-write* (subpath "{root}"))
"""


def check(tmp):
    with ZIP.open("rb") as f:
        digest = hashlib.file_digest(f, "sha256").hexdigest()
    assert digest == ZIP.with_suffix(".zip.sha256").read_text().split()[0]
    with zipfile.ZipFile(ZIP) as archive:
        items = archive.infolist()
        assert len({i.filename for i in items}) == len(items)
        assert not any(
            ".." in Path(i.filename).parts or not i.filename.startswith("tinyworker/")
            for i in items
        )
        executables = {i.filename for i in items if i.external_attr >> 16 & 0o111}
        assert executables == {
            "tinyworker/" + s
            for s in (
                "Start.command",
                "engine/node",
                *(["engine/pi-cli"] if not INTEL else []),
                "engine/python/bin/python3.13",
            )
        }
        print(
            "Archive verified.",
            len(items),
            "files,",
            sum(i.file_size for i in items),
            "bytes unpacked",
            flush=True,
        )

    subprocess.run(["/usr/bin/ditto", "-x", "-k", str(ZIP), str(tmp)], check=True)
    root = tmp / "Moved workspace Ω"
    (tmp / "tinyworker").rename(root)
    home = tmp / "isolated"
    work = tmp / "unrelated"
    work.mkdir()
    home.mkdir()
    for name in [
        ".pi/agent",
        ".config/tinyworker/pi",
        "Library/Application Support/tinyWorker/Profiles/foreign/pi",
    ]:
        decoy = home / name
        decoy.mkdir(parents=True)
        (decoy / "models.json").write_text("{invalid synthetic profile}")
    snapshot = {p: p.read_bytes() for p in home.rglob("*") if p.is_file()}
    sandbox = guard(root)
    env = {
        "HOME": str(home),
        "PATH": "/no-tools",
        "TMPDIR": str(tmp),
        "PYTHONHOME": "/missing",
        "PYTHONPATH": "/bad",
        "NODE_OPTIONS": "--invalid",
        "PI_CODING_AGENT_DIR": str(home / ".pi/agent"),
        "GROQ_API_KEY": "synthetic-ignored",
    }

    def run(*args, good=True):
        p = subprocess.run(
            [
                "/usr/bin/sandbox-exec",
                "-p",
                sandbox,
                *(["/usr/bin/arch", "-x86_64", "/bin/sh"] if INTEL else []),
                str(root / "Start.command"),
                *args,
            ],
            env=env,
            cwd=work,
            text=True,
            capture_output=True,
            timeout=120,
            check=False,
        )
        if (p.returncode == 0) != good:
            raise AssertionError((args, p.returncode, p.stdout, p.stderr))
        return p.stdout + p.stderr

    print(run("--check").strip(), flush=True)
    assert str(home) in run("--profile", "test1", "--profile-dir")
    run("--profile", "../private", "--profile-dir", good=False)
    run("--check", "--profile", "test1", good=False)
    run("--google-client", str(root / "README.md"), good=False)
    assert snapshot == {p: p.read_bytes() for p in home.rglob("*") if p.is_file()}
    sample = root / "app/web/mark.svg"
    original = sample.read_bytes()
    sample.write_bytes(original + b" ")
    assert "contents changed" in run("--check", good=False)
    sample.write_bytes(original)
    print("Clean profile, path checks and damage detection passed.", flush=True)

    # Only harness files are copied into a sibling directory. They are never
    # in the package. The subprocess cannot read the actual checkout.
    harness = tmp / "harness/tests"
    harness.mkdir(parents=True)
    for name in ["browser.cjs", "browser_host.py", "fakes.py", "support.py", "__init__.py"]:
        shutil.copyfile(HERE / name, harness / name)
    variables = {**os.environ, "TW_APP_ROOT": str(root), "TW_TEST_SANDBOX": sandbox}
    if INTEL:
        variables["TW_TEST_INTEL"] = "1"
    for flags in ([], ["--fake-google"]):
        subprocess.run(
            ["node", str(harness / "browser.cjs"), *flags],
            env=variables,
            cwd=work,
            check=True,
            timeout=150,
        )


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="tinyworker-release-", dir="/private/tmp") as where:
        check(Path(where))
