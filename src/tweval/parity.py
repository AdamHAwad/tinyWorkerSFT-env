"""Check that a copy of the environment is still identical to the one the eval uses.

The eval repository exports its environment (the tool definitions, the mock, the Pi setup,
the grading machinery) into other repositories. Each export writes `ENVIRONMENT_MANIFEST.json`
next to the files: the SHA-256 of every mirrored file, and the environment fingerprint.

A copy has parity when every mirrored file still has the recorded hash and the fingerprint it
computes equals the recorded one. If either differs, results produced there are no longer
comparable with the eval, and traces generated there were not generated in the eval's
environment.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from tweval import env

MANIFEST_NAME = "ENVIRONMENT_MANIFEST.json"
REPO_ROOT = Path(__file__).resolve().parents[2]


def file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_manifest(root: Path = REPO_ROOT) -> dict[str, Any] | None:
    """The export manifest of this checkout, or None in the eval repository itself."""
    path = root / MANIFEST_NAME
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def check_manifest(root: Path = REPO_ROOT) -> list[str]:
    """Differences between this checkout and its export manifest. Empty means parity."""
    manifest = load_manifest(root)
    if manifest is None:
        return [f"{MANIFEST_NAME} not found in {root}"]
    problems: list[str] = []
    for rel, digest in sorted(manifest["mirrored_files"].items()):
        path = root / rel
        if not path.is_file():
            problems.append(f"missing mirrored file: {rel}")
        elif file_sha256(path) != digest:
            problems.append(f"changed mirrored file: {rel}")
    recorded = manifest["environment_fingerprint"]
    current = env.environment_fingerprint()
    if current != recorded:
        problems.append(f"environment fingerprint is {current}, the eval's is {recorded}")
    return problems
