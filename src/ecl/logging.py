"""Structured JSON logging (structlog). Log, don't print."""

from __future__ import annotations

import logging
import sys
from pathlib import Path
from typing import Any, TextIO

import structlog


def _stderr_logger(*_: Any) -> structlog.PrintLogger:
    """Logger on the *current* stderr, so a stream closed or replaced later is never used."""
    return structlog.PrintLogger(sys.stderr)


def configure_logging(level: str = "INFO", log_file: Path | None = None) -> None:
    """Configure structlog to emit one JSON object per line to stderr (and a file)."""
    files: list[TextIO] = []
    if log_file is not None:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        files.append(log_file.open("a", encoding="utf-8"))

    def _tee(_: Any, __: str, event: Any) -> Any:  # receives the rendered JSON string
        for s in files:
            s.write(str(event) + "\n")
            s.flush()
        return event

    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            structlog.processors.JSONRenderer(sort_keys=True),
            _tee,
        ],
        wrapper_class=structlog.make_filtering_bound_logger(
            logging.getLevelNamesMapping()[level.upper()]
        ),
        logger_factory=_stderr_logger,
        cache_logger_on_first_use=False,
    )


def get_logger(name: str) -> structlog.stdlib.BoundLogger:
    logger: structlog.stdlib.BoundLogger = structlog.get_logger(name)
    return logger
