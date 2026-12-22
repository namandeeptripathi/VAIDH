"""Phase 6 Pass B regression tests: D-04 render.yaml, D-07 readiness rollback, D-08 DB-mode backup."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
import pytest
from sqlalchemy.orm import Session

from app.services.backup import BackupArtifact, BackupError, run_coordinated_backup

REPO_ROOT = Path(__file__).resolve().parent.parent.parent


def test_d04_render_yaml_has_free_single_worker_config_and_no_paid_db_or_secrets() -> None:
    render_yaml = REPO_ROOT / "render.yaml"
    assert render_yaml.is_file()
    content = render_yaml.read_text(encoding="utf-8")

    assert "plan: free" in content
    assert "rootDir: backend" in content
    assert "dockerfilePath: ./Dockerfile" in content
    assert "healthCheckPath: /api/v1/health/ready" in content
    assert "numInstances: 1" in content
    assert "VAIDH_STORAGE_BACKEND" in content
    assert "value: database" in content
    assert "VAIDH_SESSION_COOKIE_SAMESITE" in content
    assert "value: none" in content
    assert "VAIDH_DEMO_MODE_ENABLED" in content
    assert 'value: "false"' in content
    assert "sync: false" in content
    # Must not auto-provision a Render database resource.
    assert "\ndatabases:" not in content


def test_d07_readiness_check_rolls_back_before_storage_check_and_hides_db_errors(
    client: TestClient,
    db_session: Session,
) -> None:
    orig_execute = db_session.execute
    rolled_back = {"called": False}
    orig_rollback = db_session.rollback

    def _fail_select_1(statement, *args, **kwargs):
        if str(statement).strip() == "SELECT 1":
            raise RuntimeError("secret-db-credentials-and-host")
        return orig_execute(statement, *args, **kwargs)

    def _track_rollback():
        rolled_back["called"] = True
        return orig_rollback()

    with (
        patch.object(db_session, "execute", side_effect=_fail_select_1),
        patch.object(db_session, "rollback", side_effect=_track_rollback),
    ):
        resp = client.get("/api/v1/health/ready")

    assert resp.status_code == 503
    assert rolled_back["called"] is True
    assert "secret-db-credentials-and-host" not in resp.text
    body = resp.json()
    assert body["status"] == "not_ready"
    assert body["checks"]["database"] == "unavailable"


def test_d07_readiness_check_missing_blob_table_returns_503_in_database_mode(
    client: TestClient,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("VAIDH_STORAGE_BACKEND", "database")
    orig_execute = db_session.execute

    def _fail_blob_table(statement, *args, **kwargs):
        if "document_blobs" in str(statement):
            raise RuntimeError("relation document_blobs does not exist")
        return orig_execute(statement, *args, **kwargs)

    with patch.object(db_session, "execute", side_effect=_fail_blob_table):
        resp = client.get("/api/v1/health/ready")

    assert resp.status_code == 503
    assert "does not exist" not in resp.text
    body = resp.json()
    assert body["status"] == "not_ready"
    assert body["checks"]["storage"] == "unavailable"


def test_d08_run_coordinated_backup_database_mode_skips_missing_storage_root(
    tmp_path: Path,
) -> None:
    backup_dir = tmp_path / "backups"
    nonexistent_storage = tmp_path / "does_not_exist_storage"
    dump_path = backup_dir / "vaidh_db_test.dump"
    dump_meta = backup_dir / "vaidh_db_test.meta.json"

    def _fake_pg_backup(*, database_url: str, dest_dir: Path) -> BackupArtifact:
        dest_dir.mkdir(parents=True, exist_ok=True)
        dump_path.write_bytes(b"PGDMP-synthetic")
        dump_meta.write_text(
            json.dumps({"db_version": "16", "alembic_revision": "0010_document_blobs"}),
            encoding="utf-8",
        )
        return BackupArtifact(
            artifact_type="postgres_db",
            path=dump_path,
            metadata_path=dump_meta,
            sha256="a" * 64,
            size_bytes=dump_path.stat().st_size,
            duration_ms=1.0,
            created_at="2026-12-22T00:00:00Z",
        )

    with patch("app.services.backup.backup_postgres", side_effect=_fake_pg_backup):
        result = run_coordinated_backup(
            database_url="postgresql+psycopg://synth:synth@db.example:5432/vaidh",
            storage_root=nonexistent_storage,
            backup_dir=backup_dir,
            storage_backend="database",
        )

    assert result["status"] == "complete"
    manifest = json.loads(Path(result["manifest_path"]).read_text(encoding="utf-8"))
    assert manifest["storage_backend"] == "database"
    assert manifest["blob_storage"] == "included_in_database_dump"
    assert manifest["blob_filename"] is None
    assert manifest["blob_size_bytes"] == 0
    assert not nonexistent_storage.exists()


def test_d08_run_coordinated_backup_filesystem_mode_still_archives_blobs(
    tmp_path: Path,
) -> None:
    backup_dir = tmp_path / "backups"
    storage_root = tmp_path / "storage"
    storage_root.mkdir()
    (storage_root / "blob1.enc").write_bytes(b"encrypted-blob-bytes")
    dump_path = backup_dir / "vaidh_db_fs.dump"
    dump_meta = backup_dir / "vaidh_db_fs.meta.json"

    def _fake_pg_backup(*, database_url: str, dest_dir: Path) -> BackupArtifact:
        dest_dir.mkdir(parents=True, exist_ok=True)
        dump_path.write_bytes(b"PGDMP-synthetic-fs")
        dump_meta.write_text(
            json.dumps({"db_version": "16", "alembic_revision": "0010_document_blobs"}),
            encoding="utf-8",
        )
        return BackupArtifact(
            artifact_type="postgres_db",
            path=dump_path,
            metadata_path=dump_meta,
            sha256="b" * 64,
            size_bytes=dump_path.stat().st_size,
            duration_ms=1.0,
            created_at="2026-12-22T00:00:00Z",
        )

    with patch("app.services.backup.backup_postgres", side_effect=_fake_pg_backup):
        result = run_coordinated_backup(
            database_url="postgresql+psycopg://synth:synth@db.example:5432/vaidh",
            storage_root=storage_root,
            backup_dir=backup_dir,
            storage_backend="filesystem",
        )

    assert result["status"] == "complete"
    manifest = json.loads(Path(result["manifest_path"]).read_text(encoding="utf-8"))
    assert manifest["storage_backend"] == "filesystem"
    assert manifest["blob_storage"] == "filesystem_archive"
    assert isinstance(manifest["blob_filename"], str) and manifest["blob_filename"].endswith(".tar.gz")
    assert manifest["blob_size_bytes"] > 0


def test_d08_run_coordinated_backup_rejects_invalid_backend(tmp_path: Path) -> None:
    with pytest.raises(BackupError, match="Unsupported storage backend"):
        run_coordinated_backup(
            database_url="postgresql+psycopg://synth:synth@db.example:5432/vaidh",
            storage_root=tmp_path / "storage",
            backup_dir=tmp_path / "backups",
            storage_backend="s3-invalid",
        )
