"""Structured JSON logging: one object per line, `run_id` on every line.

Secrets never reach a log record: the only place a credential is touched is the
Authorization header built inside the provider, and it is never logged.
"""

from __future__ import annotations

import json
import logging
import sys
import time
import uuid
from pathlib import Path
from typing import Any

from .config import LOGS_DIR

_LOGGER_NAME = "alfiq"
_REDACT_KEYS = {"api_key", "authorization", "x-api-key", "token", "secret"}


class JsonLineFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(record.created)),
            "level": record.levelname,
            "event": record.getMessage(),
            "run_id": getattr(record, "run_id", None),
        }
        extra = getattr(record, "fields", None)
        if isinstance(extra, dict):
            payload.update({k: _redact(k, v) for k, v in extra.items()})
        return json.dumps(payload, ensure_ascii=False, default=str)


def _redact(key: str, value: Any) -> Any:
    return "***redacted***" if key.lower() in _REDACT_KEYS else value


def new_run_id() -> str:
    return uuid.uuid4().hex[:12]


class RunLogger:
    """Thin adapter that stamps `run_id` on every record."""

    def __init__(self, run_id: str, *, to_file: Path | None = None, level: int = logging.INFO):
        self.run_id = run_id
        self._log = logging.getLogger(f"{_LOGGER_NAME}.{run_id}")
        self._log.setLevel(level)
        self._log.propagate = False
        if not self._log.handlers:
            stream = logging.StreamHandler(sys.stderr)
            stream.setFormatter(JsonLineFormatter())
            self._log.addHandler(stream)
            if to_file is not None:
                to_file.parent.mkdir(parents=True, exist_ok=True)
                fh = logging.FileHandler(to_file, encoding="utf-8")
                fh.setFormatter(JsonLineFormatter())
                self._log.addHandler(fh)

    def _emit(self, level: int, event: str, **fields: Any) -> None:
        self._log.log(level, event, extra={"run_id": self.run_id, "fields": fields})

    def info(self, event: str, **fields: Any) -> None:
        self._emit(logging.INFO, event, **fields)

    def warning(self, event: str, **fields: Any) -> None:
        self._emit(logging.WARNING, event, **fields)

    def error(self, event: str, **fields: Any) -> None:
        self._emit(logging.ERROR, event, **fields)


def default_log_path(name: str = "run") -> Path:
    return LOGS_DIR / f"{name}.jsonl"
