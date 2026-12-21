"""Regression tests for strict production configuration and encryption-key safeguards."""

from __future__ import annotations

import base64
import json
from pathlib import Path
import secrets
from unittest.mock import patch

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import (
    DEFAULT_DEMO_PASSWORD,
    DEFAULT_STORAGE_KEY_ID,
    ProductionConfigurationError,
    Settings,
    validate_production_settings,
)
from app.db import create_db_engine
from app.main import create_app
from app.models.audit import AuditEvent
from app.models.identity import User
from app.security.passwords import hash_password
from app.seed import reset_database, seed_database
from app.services.storage import StorageError, generate_key_file, load_encryption_key


def _valid_prod_settings(**overrides) -> Settings:
    key_b64 = base64.b64encode(secrets.token_bytes(32)).decode("ascii")
    defaults = {
        "env": "production",
        "database_url": "postgresql+psycopg://vaidh_app:placeholder@db.internal:5432/vaidh",
        "frontend_origin": "https://vaidh.example.com",
        "session_cookie_name": "vaidh_session",
        "session_ttl_hours": 12,
        "session_cookie_secure": True,
        "session_cookie_samesite": "lax",
        "storage_backend": "database",
        "storage_key_b64": key_b64,
        "storage_key_id": "prod-key-2026-01",
    }
    defaults.update(overrides)
    return Settings(**defaults)


def test_valid_production_configuration_passes() -> None:
    settings = _valid_prod_settings()
    validate_production_settings(settings)
    with patch("app.main.get_settings", return_value=settings):
        app = create_app()
        assert app.title == "VAIDH API"
    with patch("app.services.storage.get_settings", return_value=settings):
        loaded = load_encryption_key()
        assert len(loaded) == 32


def test_production_rejects_insecure_cookie_configuration() -> None:
    settings = _valid_prod_settings(session_cookie_secure=False)
    with pytest.raises(ProductionConfigurationError, match="VAIDH_SESSION_COOKIE_SECURE"):
        validate_production_settings(settings)
    with patch("app.main.get_settings", return_value=settings):
        with pytest.raises(ProductionConfigurationError, match="VAIDH_SESSION_COOKIE_SECURE"):
            create_app()


@pytest.mark.parametrize(
    "bad_url",
    [
        "",
        "   ",
        "sqlite:///./vaidh.db",
        "SQLITE:///tmp/prod.db",
        "sqlite+pysqlite:///:memory:",
    ],
)
def test_production_rejects_sqlite_and_empty_database(bad_url: str) -> None:
    settings = _valid_prod_settings(database_url=bad_url)
    with pytest.raises(ProductionConfigurationError, match="VAIDH_DATABASE_URL"):
        validate_production_settings(settings)


def test_create_db_engine_rejects_sqlite_in_production() -> None:
    settings = _valid_prod_settings(database_url="sqlite:///./vaidh.db")
    with patch("app.db.get_settings", return_value=settings):
        with pytest.raises(ProductionConfigurationError, match="SQLite"):
            create_db_engine()


@pytest.mark.parametrize(
    "bad_key_b64,expected",
    [
        (None, "VAIDH_STORAGE_KEY_B64 must be explicitly configured"),
        ("", "VAIDH_STORAGE_KEY_B64 must be explicitly configured"),
        ("not-valid-base64!!!", "not valid base64"),
        (base64.b64encode(b"short-key").decode("ascii"), "exactly 32 bytes"),
    ],
)
def test_production_rejects_missing_or_invalid_encryption_keys(
    bad_key_b64: str | None,
    expected: str,
) -> None:
    settings = _valid_prod_settings(storage_key_b64=bad_key_b64)
    with pytest.raises(ProductionConfigurationError, match=expected):
        validate_production_settings(settings)
    if bad_key_b64:
        with pytest.raises(ProductionConfigurationError) as exc_info:
            validate_production_settings(settings)
        assert bad_key_b64 not in str(exc_info.value)


def test_production_rejects_default_encryption_key_id() -> None:
    settings = _valid_prod_settings(storage_key_id=DEFAULT_STORAGE_KEY_ID)
    with pytest.raises(ProductionConfigurationError, match="VAIDH_STORAGE_KEY_ID"):
        validate_production_settings(settings)


def test_production_disables_local_key_file_fallback_and_generation(tmp_path: Path) -> None:
    key_file = tmp_path / "dev_storage.key"
    key_file.write_bytes(base64.b64encode(secrets.token_bytes(32)))
    settings = _valid_prod_settings(
        storage_key_b64=None,
        storage_key_file=str(key_file),
    )
    with patch("app.services.storage.get_settings", return_value=settings):
        with pytest.raises(StorageError, match="fallback"):
            load_encryption_key()
        with pytest.raises(StorageError, match="disabled"):
            generate_key_file(tmp_path / "should_not_exist.key")
    assert not (tmp_path / "should_not_exist.key").exists()


@pytest.mark.parametrize(
    "explicit_demo_password",
    [
        DEFAULT_DEMO_PASSWORD,
        "password",
        "demo",
        "custom-demo-credential-99",
    ],
)
def test_production_rejects_explicit_demo_password(explicit_demo_password: str) -> None:
    settings = _valid_prod_settings(demo_password=explicit_demo_password)
    with pytest.raises(ProductionConfigurationError, match="VAIDH_DEMO_PASSWORD") as exc_info:
        validate_production_settings(settings)
    if explicit_demo_password != "demo":
        assert explicit_demo_password not in str(exc_info.value)


@pytest.mark.parametrize("disabled_value", [None, "", "   "])
def test_production_allows_omitted_or_disabled_demo_password(disabled_value: str | None) -> None:
    settings = _valid_prod_settings(demo_password=disabled_value)
    validate_production_settings(settings)


def test_production_rejects_demo_seeding_and_reset(db_session: Session) -> None:
    settings = _valid_prod_settings()
    with patch("app.seed.get_settings", return_value=settings):
        with pytest.raises(ProductionConfigurationError, match="seeding is disabled"):
            seed_database(db_session, demo_password="should-not-seed-in-prod")
        with pytest.raises(ProductionConfigurationError, match="reset is disabled"):
            reset_database(db_session)


def test_production_rejects_demo_account_authentication(
    client: TestClient,
    db_session: Session,
) -> None:
    settings = _valid_prod_settings()
    with patch("app.api.auth.get_settings", return_value=settings):
        resp = client.post(
            "/api/v1/auth/login",
            json={
                "email": "arjun@mehtarao.example",
                "password": DEFAULT_DEMO_PASSWORD,
            },
        )
    assert resp.status_code == 401
    assert resp.json()["error"]["message"] == "Invalid email or password."
    last_event = db_session.scalars(
        select(AuditEvent)
        .where(AuditEvent.action == "auth.login", AuditEvent.outcome == "failed")
        .order_by(AuditEvent.id.desc())
    ).first()
    assert last_event is not None
    parsed_meta = json.loads(last_event.metadata_json)
    assert parsed_meta.get("reason") == "demo_account_blocked"
    assert DEFAULT_DEMO_PASSWORD not in last_event.metadata_json


def test_production_allows_legitimate_non_demo_account_even_with_matching_demo_password(
    client: TestClient,
    db_session: Session,
) -> None:
    legit_email = "real.counsel@independent-firm.com"
    db_session.add(
        User(
            id="PROD-REAL-USER-1",
            email=legit_email,
            full_name="Real Counsel",
            password_hash=hash_password(DEFAULT_DEMO_PASSWORD),
            is_active=True,
        )
    )
    db_session.commit()

    settings = _valid_prod_settings()
    with patch("app.api.auth.get_settings", return_value=settings):
        resp = client.post(
            "/api/v1/auth/login",
            json={"email": legit_email, "password": DEFAULT_DEMO_PASSWORD},
        )
    assert resp.status_code == 200, resp.text
    assert resp.json()["user"]["email"] == legit_email
    assert resp.json()["user"]["id"] == "PROD-REAL-USER-1"


@pytest.mark.parametrize(
    "bad_origin",
    [
        "http://vaidh.example.com",
        "http://localhost:3000",
        "https://*",
        "",
    ],
)
def test_production_requires_explicit_https_frontend_origin(bad_origin: str) -> None:
    settings = _valid_prod_settings(frontend_origin=bad_origin)
    with pytest.raises(ProductionConfigurationError, match="VAIDH_FRONTEND_ORIGIN"):
        validate_production_settings(settings)


def test_production_rejects_invalid_session_metadata() -> None:
    settings = _valid_prod_settings(session_cookie_name="  ", session_ttl_hours=0)
    with pytest.raises(ProductionConfigurationError) as exc_info:
        validate_production_settings(settings)
    msg = str(exc_info.value)
    assert "VAIDH_SESSION_COOKIE_NAME" in msg
    assert "VAIDH_SESSION_TTL_HOURS" in msg


@pytest.mark.parametrize("env_name", ["development", "test"])
def test_development_and_test_configurations_remain_unaffected(env_name: str) -> None:
    settings = Settings(
        env=env_name,
        database_url="sqlite:///./local_dev.db",
        frontend_origin="http://localhost:3000",
        session_cookie_secure=False,
        demo_password=DEFAULT_DEMO_PASSWORD,
        storage_key_b64=None,
        storage_key_id=DEFAULT_STORAGE_KEY_ID,
    )
    validate_production_settings(settings)
    with patch("app.main.get_settings", return_value=settings):
        app = create_app()
        assert app.title == "VAIDH API"
