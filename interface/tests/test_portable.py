"""Behavioral checks of the portable runtime from synthetic inputs only."""

import asyncio
import json
import subprocess
import sys
import sysconfig
import tempfile
import threading
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import patch

import bundle
import run
from portable import intel
from workbench.pi import Profile, stage_auth, windows_environment

PROBE = r"""
import sys, asyncio, json
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

sys.path[:0] = [str(Path.cwd()),sys.argv[1]]
from workbench import sample
from tweval import contract
from tweval.mock import create_mock_app
import httpx

async def main():
    app,store=create_mock_app()
    with patch.object(sample.secrets, "token_hex", return_value="fictional-workspace"):
        fictional=sample.practice_account(datetime(2026,2,10,10,15,tzinfo=timezone.utc),"UTC")
    key=store.register(fictional)
    headers={"Authorization":"Bearer "+key, "Accept":"application/json, text/event-stream"}
    evidence = []
    async with (app.router.lifespan_context(app),
                httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost",
                    trust_env=False, headers=headers) as client):
        async def rpc(s, method, **params):
            result=await client.post("/"+s+"/mcp", json={
                "id":42,"jsonrpc":"2.0","method":method,"params":params})
            assert result.status_code == 200
            return result.json()["result"]
        count=0
        for server in contract.servers():
            listing = (await rpc(server.key, "tools/list"))["tools"]
            assert not contract.diff_tools(contract.served_tools(server.key),listing)
            count += len(listing)
        assert count==93
        for server, name, args in [
            ("tasks","list_task_lists",{}), ("tasks","list_tasks",{}),
            ("calendar","list_events",{}), ("gmail","list_labels",{}),
            ("tasks","create_task",{"title":"Check the studio paint samples"}),
            ("tasks","list_tasks",{}), ("tasks","get_task",{}),
            ("tasks","list_tasks",{"notARealField":True}),
        ]:
            result=await rpc(server,"tools/call",name=name,arguments=args)
            evidence.append([result.get("isError",False),result.get("content"),result.get("structuredContent")])
        assert not any(x[0] for x in evidence[:-2])
        assert all(x[0] for x in evidence[-2:])
        assert "studio paint samples" in str(evidence[5])
        print(json.dumps(evidence,sort_keys=True))
asyncio.run(main())
"""


class BrowserLaunchTest(unittest.IsolatedAsyncioTestCase):
    async def test_slow_opener_can_wait_for_running_server(self):
        @asynccontextmanager
        async def local(*args):
            yield "local-example", asyncio.create_task(asyncio.sleep(0))

        loop = asyncio.get_running_loop()
        responded = threading.Event()

        def open_browser(url):
            self.assertEqual(url, "local-example")
            loop.call_soon_threadsafe(responded.set)
            self.assertTrue(responded.wait(2), "Browser launch blocked the event loop")
            return True

        with patch.object(run, "listening", local), patch("builtins.print"):
            await run.serve(None, None, 0, open_browser=open_browser)


class PortableTest(unittest.TestCase):
    def test_intel_transport_matches_standard_definitions_and_results(self):
        app = {"app/" + k: v for k, v in bundle.app_files().items()}
        outputs = []
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "app"
            for lightweight in (False, True):
                if lightweight:
                    intel.adapt(app)
                for name, body in app.items():
                    file = Path(tmp) / name
                    file.parent.mkdir(exist_ok=True, parents=True)
                    file.write_bytes(body)
                result = subprocess.run(
                    [sys.executable, "-I", "-S", "-B", "-c", PROBE, sysconfig.get_path("purelib")],
                    check=True,
                    cwd=folder,
                    text=True,
                    stdout=subprocess.PIPE,
                    timeout=30,
                )
                outputs.append(json.loads(result.stdout))
        self.assertEqual(outputs[0], outputs[1])

    def test_windows_paths_are_private(self):
        profile = windows_environment(r"C:\Temp\Mock Profile", r"C:\Windows")
        self.assertEqual(profile["USERPROFILE"], profile["TEMP"])
        self.assertEqual(profile["LOCALAPPDATA"], r"C:\Temp\Mock Profile\Local")
        self.assertEqual(profile["COMSPEC"], r"C:\Windows\System32\cmd.exe")
        self.assertEqual(profile["PATH"], r"C:\Windows\System32;C:\Windows")

    def test_non_admin_link_and_direct_node_arguments(self):
        with tempfile.TemporaryDirectory(prefix="test & space ") as tmp:
            root = Path(tmp)
            sample = root / "synthetic.txt"
            sample.write_text("initial")
            staged = root / "temporary.txt"
            stage_auth(sample, staged, windows=True)
            self.assertFalse(staged.is_symlink())
            self.assertTrue(staged.samefile(sample))
            staged.write_text("updated")
            staged.unlink()
            self.assertEqual(sample.read_text(), "updated")
            node, script = root / "node.exe", root / "cli.js"
            node.touch()
            script.touch()
            profile = Profile(None, executable=str(node), node_entry=script)
            actual = profile.command("--model", "custom / id", "--system-prompt", "a & b\nline %")
            self.assertEqual(
                actual,
                [
                    str(node),
                    "--no-global-search-paths",
                    str(script),
                    "--model",
                    "custom / id",
                    "--system-prompt",
                    "a & b\nline %",
                ],
            )
