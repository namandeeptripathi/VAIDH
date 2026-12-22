"""Phase 6 Pass A regression tests: D-01 PostgreSQL URL normalization & D-02 Alembic % escaping."""

from __future__ import annotations

from alembic.config import Config
import pytest

from app.db import normalize_database_url


@pytest.mark.parametrize(
    ("raw_url", "expected"),
    [
        (
            "postgres://user:pass@db.example:5432/vaidh?sslmode=require",
            "postgresql+psycopg://user:pass@db.example:5432/vaidh?sslmode=require",
        ),
        (
            "postgresql://user:p%40ss%2Fword%25@db.example:5432/vaidh?sslmode=require&connect_timeout=10",
            "postgresql+psycopg://user:p%40ss%2Fword%25@db.example:5432/vaidh?sslmode=require&connect_timeout=10",
        ),
        (
            "postgresql+psycopg://user:pass@db.example:5432/vaidh?sslmode=require",
            "postgresql+psycopg://user:pass@db.example:5432/vaidh?sslmode=require",
        ),
        (
            "POSTGRES://user:pass@db.example:5432/vaidh",
            "postgresql+psycopg://user:pass@db.example:5432/vaidh",
        ),
        (
            "sqlite:///./vaidh.db",
            "sqlite:///./vaidh.db",
        ),
        (
            "  postgresql://user:pass@db.example/vaidh  ",
            "postgresql+psycopg://user:pass@db.example/vaidh",
        ),
    ],
)
def test_d01_normalize_database_url(raw_url: str, expected: str) -> None:
    normalized = normalize_database_url(raw_url)
    assert normalized == expected
    # Idempotent: normalizing twice must never double-prefix.
    assert normalize_database_url(normalized) == expected


def test_d02_alembic_config_preserves_percent_encoded_credentials() -> None:
    raw_url = "postgresql://synth_user:p%40ss%2Fword%25123@db.internal:5432/synth_db?sslmode=require"
    normalized = normalize_database_url(raw_url)

    cfg = Config()
    cfg.set_main_option("sqlalchemy.url", normalized.replace("%", "%%"))

    # configparser must return the exact normalized URL with percent-encoding intact.
    assert cfg.get_main_option("sqlalchemy.url") == normalized
    assert "%40" in (cfg.get_main_option("sqlalchemy.url") or "")
    assert "%2F" in (cfg.get_main_option("sqlalchemy.url") or "")
    assert "%25" in (cfg.get_main_option("sqlalchemy.url") or "")
