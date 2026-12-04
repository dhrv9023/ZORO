from __future__ import annotations

import logging
import platform
import socket
import sys

import uvicorn
from fastapi import FastAPI

from zoro import __version__
from zoro.app import create_app
from zoro.config import AppConfig
from zoro.logging_setup import setup_logging
from zoro.security.redaction import redactor
from zoro.security.tokens import generate_token, remove_runtime_file, write_runtime_file

log = logging.getLogger("zoro")

SHUTDOWN_TIMEOUT_S = 5


def port_available(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind((host, port))
        except OSError:
            return False
    return True


def server_config(app: FastAPI, config: AppConfig) -> uvicorn.Config:
    return uvicorn.Config(
        app,
        host=config.host,
        port=config.port,
        log_config=None,
        access_log=False,
        ws_max_size=1024 * 1024,
        lifespan="on",
        # Without a limit, shutdown can wait forever: when Windows resets a connection (the
        # desktop shell was killed), asyncio may never detach that client from the server.
        timeout_graceful_shutdown=SHUTDOWN_TIMEOUT_S,
    )


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args[:1] == ["keys"]:
        from zoro.cli import keys_command

        return keys_command(args[1:])
    if args[:1] == ["voice"]:
        from zoro.cli import voice_command

        return voice_command(args[1:])

    config = AppConfig()
    setup_logging(config)
    log.info(
        "Starting ZORO backend %s (Python %s, %s)",
        __version__,
        platform.python_version(),
        platform.platform(),
    )

    if not port_available(config.host, config.port):
        log.error("Port %d is already in use; is another ZORO backend running?", config.port)
        return 2

    token = config.api_token.get_secret_value() if config.api_token else generate_token()
    redactor.register(token)
    write_runtime_file(config.runtime_file, port=config.port, token=token)

    server: uvicorn.Server | None = None

    def request_shutdown() -> None:
        if server is not None:
            server.should_exit = True

    app = create_app(config, token, on_parent_exit=request_shutdown)
    server = uvicorn.Server(server_config(app, config))
    try:
        server.run()
    finally:
        remove_runtime_file(config.runtime_file)
    return 0


if __name__ == "__main__":
    sys.exit(main())
