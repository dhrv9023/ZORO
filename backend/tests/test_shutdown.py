"""The backend must finish shutting down even if asyncio loses track of a client.

On Windows, a connection reset (the desktop shell being killed) can raise inside asyncio's
`_call_connection_lost` before the client is detached from the server. `Server.wait_closed()` then
never returns, which left an orphaned backend running.
"""

from __future__ import annotations

import asyncio
import inspect
import socket

import uvicorn

from zoro.__main__ import server_config
from zoro.app import create_app
from zoro.config import AppConfig


class _LostClient:
    pass


def test_shutdown_completes_with_a_client_that_was_never_detached(
    config: AppConfig, keyring: object
) -> None:
    async def scenario() -> None:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        app = create_app(config, "t" * 32, keyring_backend=keyring)  # type: ignore[arg-type]
        server = uvicorn.Server(server_config(app, config.model_copy(update={"port": port})))
        serving = asyncio.create_task(server.serve())
        while not server.started:
            await asyncio.sleep(0.05)
        lost = _LostClient()  # asyncio holds it weakly, so it has to stay referenced here
        for listener in server.servers:  # what the failed connection_lost leaves behind
            attach = listener._attach  # type: ignore[attr-defined]
            attach(*[lost] * len(inspect.signature(attach).parameters))  # none before 3.13
        server.should_exit = True
        done, _ = await asyncio.wait({serving}, timeout=15)
        if not done:
            serving.cancel()
        assert done, "the backend never finished shutting down"

    asyncio.run(scenario())
