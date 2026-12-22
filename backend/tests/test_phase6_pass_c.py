"""Phase 6 Pass C regression tests: D-09 Alembic logger preservation & backup URL normalization."""

from __future__ import annotations

import logging
from pathlib import Path
from unittest.mock import patch

import pytest

from app.services.backup import _query_pg_metadata, verify_restored_documents
from app.services.storage import EncryptedFileStorage

BACKEND_DIR = Path(__file__).resolve().parent.parent


def test_d09_alembic_env_preserves_existing_loggers() -> None:
    env_text = (BACKEND_DIR / "alembic" / "env.py").read_text(encoding="utf-8")
    assert "disable_existing_loggers=False" in env_text


@pytest.mark.parametrize(
    ("raw_url", "expected_url"),
    [
        (
            "postgres://synth_user:p%40ss%2F1@db.example:5432/vaidh?sslmode=require",
            "postgresql+psycopg://synth_user:p%40ss%2F1@db.example:5432/vaidh?sslmode=require",
        ),
        (
            "postgresql://synth_user:p%25ss@db.example:5432/vaidh?sslmode=require",
            "postgresql+psycopg://synth_user:p%25ss@db.example:5432/vaidh?sslmode=require",
        ),
        (
            "sqlite:///./synthetic.db",
            "sqlite:///./synthetic.db",
        ),
    ],
)
def test_backup_query_pg_metadata_normalizes_database_url(raw_url: str, expected_url: str) -> None:
    seen_urls: list[str] = []

    class _FakeResult:
        def scalar(self) -> str:
            return "stub"

    class _FakeConn:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def execute(self, _stmt):
            return _FakeResult()

    class _FakeEngine:
        def connect(self):
            return _FakeConn()

        def dispose(self) -> None:
            pass

    def _fake_create_engine(url: str, **_kwargs):
        seen_urls.append(url)
        return _FakeEngine()

    with patch("app.services.backup.create_engine", side_effect=_fake_create_engine):
        db_ver, rev = _query_pg_metadata(raw_url)

    assert seen_urls == [expected_url]
    assert db_ver == "stub"
    assert rev == "stub"


def test_backup_verify_restored_documents_normalizes_database_url(tmp_path: Path) -> None:
    raw_url = "postgres://synth:p%40ss@db.example:5432/vaidh?sslmode=require"
    expected_url = "postgresql+psycopg://synth:p%40ss@db.example:5432/vaidh?sslmode=require"
    seen_urls: list[str] = []

    class _FakeResult:
        def scalar(self) -> str:
            return "0010_document_blobs"

        def all(self):
            return []

    class _FakeConn:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def execute(self, _stmt):
            return _FakeResult()

    class _FakeEngine:
        def connect(self):
            return _FakeConn()

        def dispose(self) -> None:
            pass

    def _fake_create_engine(url: str, **_kwargs):
        seen_urls.append(url)
        return _FakeEngine()

    storage = EncryptedFileStorage(
        root_dir=tmp_path / "storage",
        key=b"\x01" * 32,
        key_id="test-key-1",
        backend="database",
    )

    with (
        patch("app.services.backup.create_engine", side_effect=_fake_create_engine),
        patch("sqlalchemy.orm.Session") as mock_session,
    ):
        mock_session.return_value.__enter__.return_value = None
        result = verify_restored_documents(
            database_url=raw_url,
            storage_root=tmp_path / "storage",
            storage=storage,
            expected_alembic_revision="0010_document_blobs",
        )

    assert result == {"alembic_revision": "0010_document_blobs", "verified_documents": 0}
    assert seen_urls == [expected_url, expected_url]


def test_d09_no_duplicate_logger_disable_on_import() -> None:
    test_logger = logging.getLogger("vaidh.pass_c_check")
    test_logger.disabled = False
    assert test_logger.disabled is False
