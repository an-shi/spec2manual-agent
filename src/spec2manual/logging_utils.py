"""Console/file logging plus a structured JSONL event stream."""

from __future__ import annotations

import json
import logging
import sys
from pathlib import Path
from typing import Any

from rich.console import Console
from rich.logging import RichHandler

from spec2manual.utils import atomic_write_json, ensure_dir, utc_now_iso

_LOGGER_NAME = "spec2manual"


def setup_logging(
    *,
    level: str = "INFO",
    log_file: Path | None = None,
    quiet: bool = False,
    json_console: bool = False,
) -> logging.Logger:
    logger = logging.getLogger(_LOGGER_NAME)
    logger.setLevel(getattr(logging, level.upper(), logging.INFO))
    logger.handlers.clear()
    logger.propagate = False

    if json_console:
        handler: logging.Handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
    else:
        console = Console(
            stderr=True,
            quiet=quiet,
            force_terminal=sys.stderr.isatty(),
        )
        handler = RichHandler(
            console=console,
            rich_tracebacks=True,
            markup=False,
            show_path=False,
            show_time=True,
        )
        handler.setFormatter(logging.Formatter("%(message)s"))
    handler.setLevel(logger.level)
    logger.addHandler(handler)

    if log_file:
        ensure_dir(log_file.parent)
        file_handler = logging.FileHandler(log_file, encoding="utf-8")
        file_handler.setLevel(logging.DEBUG)
        file_handler.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s")
        )
        logger.addHandler(file_handler)
    return logger


def get_logger(name: str | None = None) -> logging.Logger:
    base = logging.getLogger(_LOGGER_NAME)
    return base.getChild(name) if name else base


class EventLog:
    """Append-only JSONL audit trail for a run."""

    def __init__(self, path: Path) -> None:
        self.path = path
        ensure_dir(path.parent)

    def emit(self, event: str, **fields: Any) -> None:
        record = {"ts": utc_now_iso(), "event": event, **fields}
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")

    def summary(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        rows = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return rows

    def write_snapshot(self, path: Path) -> None:
        atomic_write_json(path, self.summary())
