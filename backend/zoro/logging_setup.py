from __future__ import annotations

import logging
import sys
from logging.handlers import RotatingFileHandler

from zoro.config import AppConfig
from zoro.security.redaction import redactor

_FORMAT = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"


def setup_logging(config: AppConfig) -> None:
    config.ensure_dirs()
    root = logging.getLogger()
    root.setLevel(config.log_level)
    for handler in list(root.handlers):
        root.removeHandler(handler)

    formatter = logging.Formatter(_FORMAT)
    file_handler = RotatingFileHandler(
        config.logs_dir / "zoro.log", maxBytes=5 * 1024 * 1024, backupCount=5, encoding="utf-8"
    )
    handlers: list[logging.Handler] = [file_handler]
    # Under pythonw / CREATE_NO_WINDOW there may be no usable stderr.
    if sys.stderr is not None:
        handlers.append(logging.StreamHandler(sys.stderr))

    for handler in handlers:
        handler.setFormatter(formatter)
        handler.addFilter(redactor)
        root.addHandler(handler)

    if config.anthropic_api_key:
        redactor.register(config.anthropic_api_key.get_secret_value())

    logging.getLogger("uvicorn.access").disabled = True
