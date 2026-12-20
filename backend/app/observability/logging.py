"""Structured JSON logging, sensitive-field redaction, and request-ID context."""

from __future__ import annotations

from contextvars import ContextVar
from datetime import datetime, timezone
import json
import logging
import re
import sys
from typing import Any
import uuid

request_id_var: ContextVar[str] = ContextVar("vaidh_request_id", default="")

_SAFE_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")

_SENSITIVE_KEY_MARKERS = frozenset(
    {
        "password",
        "passwd",
        "secret",
        "token",
        "authorization",
        "cookie",
        "set-cookie",
        "key_b64",
        "storage_key_b64",
        "previous_keys",
        "ciphertext",
        "plaintext",
        "content",
    }
)


def sanitize_request_id(raw: str | None) -> str:
    """Accept a short, safe incoming X-Request-ID; otherwise generate a UUIDv4."""
    if raw:
        candidate = raw.strip()
        if _SAFE_REQUEST_ID_RE.fullmatch(candidate):
            return candidate
    return str(uuid.uuid4())


def redact_sensitive(value: Any, *, _depth: int = 0) -> Any:
    """Recursively redact sensitive dictionary keys without raising on arbitrary types."""
    if _depth > 4:
        return "[REDACTED_DEPTH]"
    if isinstance(value, dict):
        sanitized: dict[str, Any] = {}
        for k, v in value.items():
            key_lower = str(k).lower()
            if any(marker in key_lower for marker in _SENSITIVE_KEY_MARKERS):
                sanitized[str(k)] = "[REDACTED]"
            else:
                sanitized[str(k)] = redact_sensitive(v, _depth=_depth + 1)
        return sanitized
    if isinstance(value, (list, tuple)):
        return [redact_sensitive(item, _depth=_depth + 1) for item in value[:50]]
    return value


class JsonLogFormatter(logging.Formatter):
    """Structured JSON formatter with timestamp, service, env, and request_id."""

    def __init__(self, *, service: str = "vaidh-api", env: str = "development") -> None:
        super().__init__()
        self.service = service
        self.env = env

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "severity": record.levelname,
            "service": self.service,
            "env": self.env,
            "logger": record.name,
            "message": record.getMessage(),
        }
        req_id = request_id_var.get()
        if req_id:
            payload["request_id"] = req_id
        for field_name in ("method", "route", "status_code", "duration_ms"):
            if hasattr(record, field_name):
                payload[field_name] = getattr(record, field_name)
        extra_meta = getattr(record, "extra_meta", None)
        if isinstance(extra_meta, dict):
            payload["meta"] = redact_sensitive(extra_meta)
        if record.exc_info and record.exc_info[0] is not None:
            payload["exception_type"] = record.exc_info[0].__name__
        return json.dumps(payload, ensure_ascii=False)


def configure_logging(*, env: str, log_level: str = "INFO") -> None:
    """Configure root/app logging once; use JSON logs in production."""
    level = getattr(logging, log_level.upper(), logging.INFO)
    logger = logging.getLogger("vaidh")
    logger.setLevel(level)
    if any(getattr(h, "_vaidh_configured", False) for h in logger.handlers):
        return
    handler = logging.StreamHandler(sys.stdout)
    handler._vaidh_configured = True  # type: ignore[attr-defined]
    if env == "production":
        handler.setFormatter(JsonLogFormatter(service="vaidh-api", env=env))
    else:
        handler.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)s [%(name)s] %(message)s")
        )
    logger.addHandler(handler)
    logger.propagate = False
