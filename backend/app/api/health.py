"""Health, liveness, readiness, and internal metrics endpoints."""

from __future__ import annotations

import hmac
import os
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.observability.metrics import get_metrics
from app.realtime.hub import get_realtime_hub
from app.schemas.common import HealthResponse
from app.services.storage import StorageError, load_encryption_key

router = APIRouter(tags=["health"])


def _check_storage_ready(db: Session) -> tuple[bool, bool]:
    """Return `(storage_ready, encryption_key_ready)` without scanning blobs or leaking paths."""
    settings = get_settings()
    key_ok = False
    try:
        load_encryption_key()
        key_ok = True
    except StorageError:
        key_ok = False

    storage_ok = False
    if settings.storage_backend == "database":
        try:
            db.execute(text("SELECT 1 FROM document_blobs LIMIT 1"))
            storage_ok = True
        except Exception:
            try:
                db.rollback()
            except Exception:
                pass
            storage_ok = False
    else:
        try:
            root = Path(settings.storage_root).expanduser()
            storage_ok = root.is_dir() and os.access(root, os.R_OK | os.W_OK)
        except OSError:
            storage_ok = False

    return storage_ok, key_ok


@router.get("/health", response_model=HealthResponse)
def health_check(db: Session = Depends(get_db)) -> HealthResponse:
    """Backwards-compatible health check verifying database connectivity."""
    settings = get_settings()
    try:
        db.execute(text("SELECT 1"))
        get_metrics().set_db_ready(True)
    except Exception as exc:
        get_metrics().set_db_ready(False)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database connectivity check failed.",
        ) from exc
    return HealthResponse(status="ok", database="ok", environment=settings.env)


@router.get("/health/live")
def liveness_check() -> dict[str, str]:
    """Liveness probe: confirms the process can serve HTTP without checking external deps."""
    return {"status": "ok"}


@router.get("/health/ready")
def readiness_check(response: Response, db: Session = Depends(get_db)) -> dict[str, object]:
    """Readiness probe verifying DB connectivity, storage directory access, and key config."""
    db_ok = False
    try:
        db.execute(text("SELECT 1"))
        db_ok = True
    except Exception:
        try:
            db.rollback()
        except Exception:
            pass
        db_ok = False
    get_metrics().set_db_ready(db_ok)

    storage_ok, key_ok = _check_storage_ready(db)
    all_ok = db_ok and storage_ok and key_ok
    if not all_ok:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE

    return {
        "status": "ready" if all_ok else "not_ready",
        "checks": {
            "database": "ok" if db_ok else "unavailable",
            "storage": "ok" if storage_ok else "unavailable",
            "encryption_key": "ok" if key_ok else "unavailable",
        },
    }


@router.get("/metrics", include_in_schema=False)
def metrics_endpoint(request: Request) -> Response:
    """Internal-only Prometheus-format metrics endpoint.

    When `VAIDH_METRICS_TOKEN` is configured, requires `Authorization: Bearer <token>`.
    Otherwise permits loopback peers (`127.0.0.1`, `::1`, `testclient`) only.
    """
    settings = get_settings()
    configured_token = (settings.metrics_token or "").strip()
    if configured_token:
        auth_header = request.headers.get("authorization", "")
        expected = f"Bearer {configured_token}"
        if not hmac.compare_digest(auth_header, expected):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Metrics access denied.",
            )
    else:
        peer = request.client.host if request.client and request.client.host else ""
        if peer not in {"127.0.0.1", "::1"}:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Metrics access denied.",
            )

    body = get_metrics().render_prometheus(
        ws_connections=get_realtime_hub().connection_count(),
    )
    return Response(content=body, media_type="text/plain; version=0.0.4; charset=utf-8")
