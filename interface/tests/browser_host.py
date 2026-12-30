"""Serve the real UI against loopback provider and Google test doubles."""

import asyncio
import json
import runpy
import sys
import tempfile
from pathlib import Path

portable = (Path.cwd() / "CONTENTS.json").is_file()
if portable:
    launch = runpy.run_path(str(Path.cwd() / "app/launch.py"))
    launch["verify"]()

sys.path[:0] = [str(Path.cwd()), str(Path(__file__).resolve().parents[1])]

import httpx

from tests.fakes import CLIENT, GoogleFixture, models_config, provider
from tests.support import serving
from workbench.pi import Profile
from workbench.server import create_app


async def main():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        async with serving(lambda _: provider([])) as (model_origin, _):
            if portable:
                private = launch["profile_dir"]("browser-test")
                private.mkdir(parents=True)
                profile = Profile(
                    private,
                    executable=str(launch["PI"]),
                    portable_name="browser-test",
                    node_entry=launch.get("ENTRY"),
                )
            else:
                profile = Profile(root)
            (profile.directory / "models.json").write_text(json.dumps(models_config(model_origin)))
            (root / "client.json").write_text(json.dumps(CLIENT))

            def factory(origin):
                return create_app(
                    origin,
                    key="browser-test",
                    profile=profile,
                    client_path=root / "client.json",
                    transport=httpx.MockTransport(GoogleFixture()),
                )

            async with serving(factory) as (origin, _):
                print(f"Local test only\n{origin}/#browser-test\n", flush=True)
                await asyncio.Event().wait()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
