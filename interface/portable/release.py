"""Prepare an explicit set of verified GitHub release assets. No network access."""

import hashlib
import json
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from portable import build, intel, targets
from tests import artifacts
from workbench import VERSION

PLATFORMS = ("macos-arm64", "macos-x64", "windows-x64", "windows-arm64", "linux-x64", "linux-arm64")
TAG = f"interface-v{VERSION}"


def validate_source(target, manifest):
    """Reject stale app code, launchers, docs and unexpected files outside the runtime."""
    expected = build.application()
    if target != "macos-arm64":
        del expected["Start.command"]
        expected.update(targets.handoff(target))
    if target == "macos-x64":
        intel.adapt(expected)
    for name in build.NOTICES:
        expected["notices/" + name] = build.bundle.read(build.HERE, "notices/" + name)
    records = manifest["files"]
    actual = {
        name: digest
        for name, digest in records.items()
        if not name.startswith("engine/") and name != "notices/Pi-dependencies.txt"
    }
    if actual != {name: build.sha(body) for name, body in expected.items()}:
        raise ValueError(f"Unexpected files or stale source for {target}. Rebuild and verify.")
    if (
        manifest.get("version") != VERSION
        or "notices/Pi-dependencies.txt" not in records
        or manifest["node"] != build.NODE
        or manifest["python"] != build.PYTHON
    ):
        raise ValueError(f"Inconsistent version or missing notices for {target}.")


def main():
    if not __debug__:
        raise SystemExit("Run without Python optimization so all artifact checks execute.")
    destination = artifacts.OUT / TAG
    if destination.exists():
        raise SystemExit(f"{destination} exists. Keep each approved release in its own folder.")
    index = {"version": VERSION, "tag": TAG, "packages": {}}
    with tempfile.TemporaryDirectory(dir=artifacts.OUT) as temp:
        folder = Path(temp) / TAG
        folder.mkdir()
        for target in PLATFORMS:
            manifest = artifacts.verify(target)
            validate_source(target, manifest)
            suffix = ".tar.gz" if target.startswith("linux-") else ".zip"
            name = "tinyworker-" + target + suffix
            source = artifacts.OUT / name
            output = folder / name
            shutil.copyfile(source, output)
            with output.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            if digest != Path(str(source) + ".sha256").read_text().split()[0]:
                raise ValueError(f"Archive changed during staging: {target}")
            index["packages"][target] = {
                "filename": name,
                "bytes": output.stat().st_size,
                "sha256": digest,
                **{
                    key: manifest[key]
                    for key in ("pi", "python", "node", "toolHash", "mockTransport", "wheels")
                },
            }
        (folder / "release.json").write_text(
            json.dumps(index, sort_keys=True, indent=2) + "\n", encoding="utf-8"
        )
        with (folder / "SHA256SUMS").open("w", encoding="ascii", newline="\n") as sums:
            for item in sorted(folder.iterdir()):
                if item.name == "SHA256SUMS":
                    continue
                with item.open("rb") as stream:
                    digest = hashlib.file_digest(stream, "sha256").hexdigest()
                sums.write(f"{digest}  {item.name}\n")
        folder.rename(destination)
    print("Verified and staged", destination)


if __name__ == "__main__":
    main()
