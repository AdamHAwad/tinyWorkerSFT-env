import json
import subprocess
import sys
import sysconfig
import tempfile
import unittest
import zipfile
from pathlib import Path

import bundle
from tweval import contract, env


class PortableTest(unittest.TestCase):
    def test_reproducible_closed_file_list_and_standalone_runtime(self):
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / "app.zip"
            self.assertEqual(bundle.build(archive), bundle.build(Path(tmp) / "again.zip"))
            with zipfile.ZipFile(archive) as z:
                names = {name.removeprefix("tinyworker/") for name in z.namelist()}
                self.assertEqual(
                    names,
                    {
                        *bundle.APP_FILES,
                        "runtime/src/tweval/env.py",
                        *("runtime/" + n for n in bundle.RUNTIME_FILES),
                    },
                )
                self.assertEqual(len(names), 50)
                for name in names:
                    self.assertNotRegex(
                        name,
                        r"(?:^|/)(?:auth|models|results|worlds|suite|export|[.]env|tests|manifest)(?:[./]|$)",
                    )
                helper = z.read("tinyworker/runtime/src/tweval/env.py").decode()
                self.assertNotIn("TRIAL_", helper)
                self.assertNotIn("MODEL_SPECS", helper)
                self.assertNotIn("seed", helper.lower())
                z.extractall(tmp)
            # Ignore site startup (including the repo's editable install) and add
            # only third-party packages plus the extracted directory.
            isolated = """
import json, sys
from pathlib import Path
sys.path[:0] = [str(Path.cwd()), sys.argv[1]]
from workbench import server
from tweval import contract, env, mock
assert all(Path(m.__file__).is_relative_to(Path.cwd()) for m in (contract, env, mock))
print(json.dumps([contract.contract_hash(), env.PI_VERSION, env.PI_STATIC_FLAGS,
    env.PI_SETTINGS, env.build_mcp_json('http://127.0.0.1:3456', 'placeholder'),
    env.render_system_prompt(now_iso='2026-04-23T03:20:00Z', timezone='Asia/Tokyo')]))
"""
            cmd = [sys.executable, "-I", "-S", "-B", "-c", isolated, sysconfig.get_path("purelib")]
            actual = json.loads(
                subprocess.check_output(cmd, cwd=Path(tmp) / "tinyworker", timeout=20)
            )
            expected = [
                contract.contract_hash(),
                env.PI_VERSION,
                list(env.PI_STATIC_FLAGS),
                env.PI_SETTINGS,
                env.build_mcp_json("http://127.0.0.1:3456", "placeholder"),
                env.render_system_prompt(now_iso="2026-04-23T03:20:00Z", timezone="Asia/Tokyo"),
            ]
            self.assertEqual(actual, expected)
