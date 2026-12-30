"""Owner-only retrieval of pinned runtime files after explicit download approval."""

import argparse
import hashlib
import json
import re
import tempfile
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
CACHE = HERE.parent / "dist/build-cache/artifacts"
TARGETS = json.loads((HERE / "targets.lock.json").read_bytes())
MAC_NODE = {
    "filename": "node-v24.24.0-darwin-arm64.tar.xz",
    "url": "https://nodejs.org/dist/v24.24.0/node-v24.24.0-darwin-arm64.tar.xz",
    "sha256": "b44dda7ea8b483f634fc68905757ce3f75f20a52467d748a12dfc364eb605960",
}
HOSTS = {
    "www.python.org",
    "nodejs.org",
    "github.com",
    "files.pythonhosted.org",
    "release-assets.githubusercontent.com",
}


def check_url(url):
    location = urlsplit(url)
    if location.scheme != "https" or location.netloc not in HOSTS:
        raise ValueError("Unexpected download origin.")


class Redirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        check_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def artifact_path(item):
    name = item["filename"]
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._+-]+", name):
        raise ValueError("Unexpected artifact name.")
    return CACHE / name


def checked(item):
    path = artifact_path(item)
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"Missing {path.name}. Supply the approved input before building.")
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != item["sha256"]:
            raise ValueError(f"Digest mismatch for {path.name}.")
    return path


def fetch(item):
    dest = artifact_path(item)
    check_url(item["url"])
    if dest.exists():
        checked(item)
        return
    opener = urllib.request.build_opener(Redirect())
    with tempfile.TemporaryDirectory(dir=CACHE) as tmp:
        path = Path(tmp) / dest.name
        digest = hashlib.sha256()
        with opener.open(item["url"], timeout=90) as source, path.open("wb") as out:
            while block := source.read(1024 * 1024):
                out.write(block)
                digest.update(block)
                if out.tell() > 250 * 1024 * 1024:
                    raise ValueError("Unexpected size.")
        if digest.hexdigest() != item["sha256"]:
            raise ValueError(f"Digest mismatch for {dest.name}.")
        path.replace(dest)
    print("Verified", dest.name, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--approved", action="store_true", required=True)
    parser.add_argument("target", choices=[*sorted(TARGETS), "macos-arm64"], nargs="+")
    args = parser.parse_args()
    CACHE.mkdir(parents=True, exist_ok=True)
    artifacts = {}
    for target in args.target:
        if target == "macos-arm64":
            artifacts[MAC_NODE["filename"]] = MAC_NODE
            continue
        record = TARGETS[target]
        for item in (record["python"], record["node"], *record["wheels"].values()):
            if artifacts.setdefault(item["filename"], item) != item:
                raise ValueError("Conflicting artifact definitions.")
    failed = []
    with ThreadPoolExecutor(5) as pool:
        transfers = {key: pool.submit(fetch, item) for key, item in artifacts.items()}
        for key, transfer in transfers.items():
            try:
                transfer.result()
            except Exception as exc:
                failed.append((key, type(exc).__name__, getattr(exc, "code", None)))
    if failed:
        raise SystemExit(f"Could not verify all artifacts: {failed}")
    print("All", len(artifacts), "pinned files verified.")
