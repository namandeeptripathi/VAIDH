"""Health and readiness endpoint tests."""

import base64
from pathlib import Path
import secrets
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.config import get_settings


def test_health_endpoint(client: TestClient) -> None:
    resp = client.get("/api/v1/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["database"] == "ok"


def test_readiness_database_backend_ignores_missing_storage_root(
    client: TestClient,
    tmp_path: Path,
) -> None:
    missing_dir = tmp_path / "does_not_exist_at_all"
    settings = get_settings().model_copy(
        update={
            "storage_backend": "database",
            "storage_root": str(missing_dir),
            "storage_key_b64": base64.b64encode(secrets.token_bytes(32)).decode("ascii"),
        }
    )
    with (
        patch("app.api.health.get_settings", return_value=settings),
        patch("app.services.storage.get_settings", return_value=settings),
    ):
        resp = client.get("/api/v1/health/ready")
    assert resp.status_code == 200
    body = resp.json()
    assert body == {
        "status": "ready",
        "checks": {
            "database": "ok",
            "storage": "ok",
            "encryption_key": "ok",
        },
    }


def test_readiness_database_backend_fails_safely_when_blob_table_unavailable(
    client: TestClient,
    db_session: Session,
) -> None:
    settings = get_settings().model_copy(
        update={
            "storage_backend": "database",
            "storage_key_b64": base64.b64encode(secrets.token_bytes(32)).decode("ascii"),
        }
    )
    db_session.execute(text("DROP TABLE document_blobs"))
    db_session.commit()

    with (
        patch("app.api.health.get_settings", return_value=settings),
        patch("app.services.storage.get_settings", return_value=settings),
    ):
        resp = client.get("/api/v1/health/ready")
    assert resp.status_code == 503
    body = resp.json()
    assert body["status"] == "not_ready"
    assert body["checks"]["database"] == "ok"
    assert body["checks"]["storage"] == "unavailable"
    assert body["checks"]["encryption_key"] == "ok"
    # Never leak table/SQL details in health response.
    assert "document_blobs" not in resp.text
    assert "sqlite" not in resp.text.lower()


def test_readiness_filesystem_backend_requires_storage_root(
    client: TestClient,
    tmp_path: Path,
) -> None:
    missing_dir = tmp_path / "missing_fs_root"
    settings = get_settings().model_copy(
        update={
            "storage_backend": "filesystem",
            "storage_root": str(missing_dir),
            "storage_key_b64": base64.b64encode(secrets.token_bytes(32)).decode("ascii"),
        }
    )
    with (
        patch("app.api.health.get_settings", return_value=settings),
        patch("app.services.storage.get_settings", return_value=settings),
    ):
        resp = client.get("/api/v1/health/ready")
    assert resp.status_code == 503
    body = resp.json()
    assert body["status"] == "not_ready"
    assert body["checks"]["storage"] == "unavailable"
