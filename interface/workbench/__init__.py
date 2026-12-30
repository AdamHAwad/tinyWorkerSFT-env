"""Local participant app. Only the Workspace runtime is shared with evaluation."""

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VERSION = "0.1.0"
# FastMCP otherwise looks for a .env in the launcher's working directory.
os.environ.update(
    FASTMCP_ENV_FILE=os.devnull,
    FASTMCP_TELEMETRY_MODE="off",
    FASTMCP_CHECK_FOR_UPDATES="off",
    FASTMCP_ENABLE_RICH_TRACEBACKS="false",
)
RUNTIME = ROOT / "runtime" if (ROOT / "runtime").is_dir() else ROOT.parent
SOURCE = RUNTIME / "src"
if not (SOURCE / "tweval" / "contract.py").is_file():
    raise SystemExit("Missing Workspace runtime. Use the complete release or environment checkout.")
sys.path.insert(0, str(SOURCE))
# Never silently import another repo's editable installation.
if "tweval" in sys.modules and Path(sys.modules["tweval"].__file__).parent != SOURCE / "tweval":
    raise SystemExit("Another tweval is loaded. Start the app in a fresh Python process.")
