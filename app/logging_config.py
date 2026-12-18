from __future__ import annotations

import logging
import sys

APP_LOGGER_NAME = "lyrics_syncer"


def configure_logging(level: int = logging.INFO) -> None:
    """Configure the dedicated application logger for console output.

    Uvicorn configures its own loggers but leaves application INFO records
    largely invisible.  The sync service writes job progress to the same
    stdout stream captured by ``docker compose logs``.
    """

    logger = logging.getLogger(APP_LOGGER_NAME)
    logger.setLevel(level)
    logger.propagate = False
    if any(getattr(handler, "_lyrics_syncer", False) for handler in logger.handlers):
        return
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(
        logging.Formatter(
            "%(asctime)s %(levelname)s %(message)s",
            datefmt="%Y-%m-%dT%H:%M:%S%z",
        )
    )
    handler._lyrics_syncer = True  # type: ignore[attr-defined]
    logger.addHandler(handler)


def get_logger(component: str | None = None) -> logging.Logger:
    name = (
        APP_LOGGER_NAME
        if component is None
        else f"{APP_LOGGER_NAME}.{component}"
    )
    return logging.getLogger(name)
