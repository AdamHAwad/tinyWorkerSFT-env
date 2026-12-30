"""Isolated loopback HTTP fixtures. No network services or real profiles."""

import asyncio
import socket
from contextlib import asynccontextmanager

import uvicorn


@asynccontextmanager
async def serving(factory):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        origin = "http://127.0.0.1:" + str(sock.getsockname()[1])
        app = factory(origin)
        server = uvicorn.Server(
            uvicorn.Config(
                app, access_log=False, log_level="error", proxy_headers=False, loop="asyncio"
            )
        )
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(8):
                while not server.started:
                    if task.done():
                        await task
                        raise RuntimeError("Test server did not start")
                    await asyncio.sleep(0.01)
            yield origin, app
        finally:
            server.should_exit = True
            await asyncio.wait_for(task, 6)
