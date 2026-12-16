"""Structured logging: one JSON object per line on stdout.

Cloud Run forwards stdout to Cloud Logging, which reads `severity` and `message` and keeps every other key as
searchable `jsonPayload` fields. Log-based metrics (see docs/monitoring.md) are built on these fields.

Privacy rule: never log question text, SQL text, sample values or result rows. Log sizes, kinds, ids and timings.
A short hash of the question lets you find repeats without storing what the person typed.
"""
from __future__ import annotations

import contextvars
import hashlib
import json
import sys
import time
from typing import Any

from . import config

SERVICE = "datachat-api"
request_id: contextvars.ContextVar[str] = contextvars.ContextVar("request_id", default="-")


def new_request_id() -> str:
    return hashlib.sha256(f"{time.time_ns()}".encode()).hexdigest()[:12]


def short_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:10]


def log(message: str, severity: str = "INFO", **fields: Any) -> None:
    """Write one structured line. Never raises: logging must not break a request."""
    if config.LOG_FORMAT == "off":
        return
    try:
        record = {"severity": severity, "message": message, "service": SERVICE,
                  "request_id": request_id.get(), "ts": round(time.time(), 3), **fields}
        sys.stdout.write(json.dumps(record, default=str, separators=(",", ":")) + "\n")
        sys.stdout.flush()
    except Exception:   # pragma: no cover - logging must never take the app down
        pass
