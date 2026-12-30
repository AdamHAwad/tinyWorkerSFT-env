"""Start the local app. No account or provider is contacted on startup."""

import argparse
import asyncio
import logging
import secrets
import socket
import sys
from contextlib import asynccontextmanager
from pathlib import Path

# Support "python -I -B run.py", including in the unpacked source bundle.
sys.path.insert(0, str(Path(__file__).resolve().parent))

import uvicorn

from workbench.pi import Profile
from workbench.server import create_app


@asynccontextmanager
async def listening(profile, client_path=None, port=0, *, transport=None):
    """Only release the private URL after the server can accept connections."""
    key = secrets.token_urlsafe(32)
    logging.disable(logging.CRITICAL)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", port))
        origin = f"http://127.0.0.1:{sock.getsockname()[1]}"
        app = create_app(
            origin, key=key, profile=profile, client_path=client_path, transport=transport
        )
        config = uvicorn.Config(
            app,
            proxy_headers=False,
            server_header=False,
            access_log=False,
            log_config=None,
            ws_max_size=128 * 1024,
            timeout_graceful_shutdown=6,
        )
        server = uvicorn.Server(config)
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(20):
                while not server.started:
                    if task.done():
                        await task
                        raise RuntimeError("Local service could not start.")
                    await asyncio.sleep(0.02)
            yield f"{origin}/#{key}", task
        finally:
            server.should_exit = True
            await task


async def serve(profile, client_path, port, *, open_browser=None):
    async with listening(profile, client_path, port) as (url, task):
        if open_browser and await asyncio.to_thread(open_browser, url):
            print("tinyWorker is running. Keep this window open. Press Ctrl+C to stop.", flush=True)
        else:
            print(f"Open privately in your browser\n{url}\nCtrl+C to stop.", flush=True)
        await task


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--google-client", type=Path, help="Desktop OAuth JSON outside the project")
    parser.add_argument(
        "--pass-env",
        action="append",
        default=[],
        metavar="VARIABLE",
        help="Explicit provider variable to pass to configured Pi models. Repeatable.",
    )
    parser.add_argument("--port", type=int, default=0, help="Loopback port (default: random)")
    parser.add_argument("--pi", default="pi", help="Pi 1.7.0 executable")
    args = parser.parse_args()
    profile = Profile(passed=tuple(args.pass_env), executable=args.pi)
    try:
        asyncio.run(serve(profile, args.google_client, args.port))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
