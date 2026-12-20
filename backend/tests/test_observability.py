"""Phase 7E.5 tests: structured logging, request IDs, liveness/readiness, and internal metrics."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.config import get_settings
from app.observability.logging import JsonLogFormatter, redact_sensitive, request_id_var, sanitize_request_id
from app.observability.metrics import get_metrics


def test_request_id_sanitization_and_propagation(client: TestClient) -> None:
    get_metrics().reset()

    # Valid client-supplied request ID is echoed verbatim.
    r_ok = client.get("/api/v1/health/live", headers={"X-Request-ID": "trace-abc_123.ok"})
    assert r_ok.status_code == 200
    assert r_ok.headers["X-Request-ID"] == "trace-abc_123.ok"

    # Malformed / oversized / newline injection IDs are replaced safely.
    for bad in ("bad\nlog\ninjection", "a" * 200, "inv@lid id!", ""):
        assert sanitize_request_id(bad) != bad
        r_bad = client.get("/api/v1/health/live", headers={"X-Request-ID": bad.replace("\n", " ")})
        assert r_bad.status_code == 200
        returned = r_bad.headers["X-Request-ID"]
        assert 1 <= len(returned) <= 64
        assert "\n" not in returned

    # Error responses also preserve X-Request-ID.
    r_err = client.get("/api/v1/auth/me", headers={"X-Request-ID": "err-trace-401"})
    assert r_err.status_code == 401
    assert r_err.headers["X-Request-ID"] == "err-trace-401"


def test_json_log_formatter_and_sensitive_redaction() -> None:
    formatter = JsonLogFormatter(service="vaidh-api", env="production")
    tok = request_id_var.set("req-json-1")
    try:
        record = logging.LogRecord(
            name="vaidh.test",
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg="hello",
            args=(),
            exc_info=None,
        )
        record.method = "POST"
        record.route = "/api/v1/auth/login"
        record.status_code = 401
        record.extra_meta = {
            "password": "super-secret-password",
            "token": "raw-token-value",
            "storage_key_b64": "AAAA",
            "safe_field": "ok",
        }
        parsed = json.loads(formatter.format(record))
    finally:
        request_id_var.reset(tok)

    assert parsed["service"] == "vaidh-api"
    assert parsed["env"] == "production"
    assert parsed["request_id"] == "req-json-1"
    assert parsed["meta"]["password"] == "[REDACTED]"
    assert parsed["meta"]["token"] == "[REDACTED]"
    assert parsed["meta"]["storage_key_b64"] == "[REDACTED]"
    assert parsed["meta"]["safe_field"] == "ok"
    assert redact_sensitive({"ciphertext": "secret"})["ciphertext"] == "[REDACTED]"


def test_liveness_and_readiness_probes(client: TestClient, tmp_path: Path) -> None:
    # Liveness always returns 200 even if storage/key are missing.
    bad_settings = get_settings().model_copy(
        update={
            "storage_root": str(tmp_path / "does_not_exist"),
            "storage_key_b64": None,
            "storage_key_file": str(tmp_path / "missing.key"),
        }
    )
    with patch("app.api.health.get_settings", return_value=bad_settings):
        with patch("app.services.storage.get_settings", return_value=bad_settings):
            assert client.get("/api/v1/health/live").status_code == 200
            not_ready = client.get("/api/v1/health/ready")
            assert not_ready.status_code == 503
            body = not_ready.json()
            assert body["status"] == "not_ready"
            assert body["checks"]["storage"] == "unavailable"
            assert body["checks"]["encryption_key"] == "unavailable"
            assert str(tmp_path) not in not_ready.text

    # Ready returns 200 when DB, storage dir, and key are available.
    import base64, secrets

    store_dir = tmp_path / "ready_store"
    store_dir.mkdir()
    good_settings = get_settings().model_copy(
        update={
            "storage_root": str(store_dir),
            "storage_key_b64": base64.b64encode(secrets.token_bytes(32)).decode("ascii"),
        }
    )
    with patch("app.api.health.get_settings", return_value=good_settings):
        with patch("app.services.storage.get_settings", return_value=good_settings):
            ready = client.get("/api/v1/health/ready")
            assert ready.status_code == 200
            assert ready.json()["status"] == "ready"
            assert ready.json()["checks"] == {
                "database": "ok",
                "storage": "ok",
                "encryption_key": "ok",
            }


def test_metrics_access_control_and_low_cardinality(client: TestClient) -> None:
    metrics = get_metrics()
    metrics.reset()

    # Trigger requests using parameterized route templates (must NOT record raw IDs).
    client.get("/api/v1/matters/MATTER-SECRET-123")
    client.get("/api/v1/matters/MATTER-SECRET-456")

    # External peer without token is denied (403).
    assert client.get("/api/v1/metrics").status_code == 403

    # With VAIDH_METRICS_TOKEN configured, requires exact Bearer token.
    tok_settings = get_settings().model_copy(update={"metrics_token": "metrics-secret-token"})
    with patch("app.api.health.get_settings", return_value=tok_settings):
        assert client.get("/api/v1/metrics").status_code == 403
        assert (
            client.get(
                "/api/v1/metrics",
                headers={"Authorization": "Bearer wrong-token"},
            ).status_code
            == 403
        )
        ok = client.get(
            "/api/v1/metrics",
            headers={"Authorization": "Bearer metrics-secret-token"},
        )
        assert ok.status_code == 200
        assert "vaidh_http_requests_total" in ok.text
        assert "MATTER-SECRET-123" not in ok.text
        assert "MATTER-SECRET-456" not in ok.text
