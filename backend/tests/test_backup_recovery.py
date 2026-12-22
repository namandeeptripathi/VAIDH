"""Phase 7E.6 backup, key-inventory isolation, monitoring, and real restore-drill tests."""

from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
from unittest.mock import patch

from alembic import command
from alembic.config import Config
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from app.config import get_settings
from app.models.document import Document, DocumentBlob
from app.seed import seed_database
from app.observability.metrics import get_metrics
from app.services.backup import (
    BackupArtifact,
    BackupError,
    BackupLockedError,
    _pg_env_and_args,
    backup_encrypted_blobs,
    backup_lock,
    backup_postgres,
    check_backup_freshness,
    export_key_inventory,
    prune_backups,
    restore_blob_archive,
    restore_postgres_dump,
    run_coordinated_backup,
    send_backup_alert,
    verify_blob_archive,
    verify_restored_documents,
)
from app.services.storage import (
    EncryptedFileStorage,
    StorageBusyError,
    StorageIntegrityError,
    UnknownKeyError,
    blob_mutation_lock,
)

BACKEND_DIR = Path(__file__).resolve().parent.parent
PG_TEST_URL = os.environ.get("VAIDH_TEST_POSTGRES_URL", "").strip()


def test_backup_lock_prevents_overlapping_runs(tmp_path: Path) -> None:
    lock_dir = tmp_path / "locks"
    with backup_lock(lock_dir):
        with pytest.raises(BackupLockedError):
            with backup_lock(lock_dir):
                pass
    # After exit, lock is released cleanly.
    with backup_lock(lock_dir):
        pass


def test_blob_backup_excludes_temp_files_verifies_and_prunes(tmp_path: Path) -> None:
    src = tmp_path / "storage"
    src.mkdir()
    (src / "blob1.enc").write_bytes(b"encrypted-data-1")
    (src / "blob2.enc").write_bytes(b"encrypted-data-2")
    (src / ".tmp_partial.enc").write_bytes(b"partial-write-must-be-excluded")
    (src / ".rot_temp.enc").write_bytes(b"rotation-temp-must-be-excluded")

    dest = tmp_path / "blob_backups"
    art = backup_encrypted_blobs(storage_root=src, dest_dir=dest)
    assert art.path.is_file()
    assert art.metadata_path.is_file()
    assert verify_blob_archive(art.path) == 2

    # Restoring extracts only real blobs with mode 0600.
    restore_dir = tmp_path / "restored"
    extracted = restore_blob_archive(archive_path=art.path, target_dir=restore_dir)
    assert extracted == 2
    assert (restore_dir / "blob1.enc").read_bytes() == b"encrypted-data-1"
    assert not (restore_dir / ".tmp_partial.enc").exists()
    assert not (restore_dir / ".rot_temp.enc").exists()

    # Corrupt archive fails verification.
    bad_archive = dest / "corrupt.tar.gz"
    bad_archive.write_bytes(b"not-a-valid-gzip")
    with pytest.raises(BackupError):
        verify_blob_archive(bad_archive)

    # Retention pruning keeps newest N files and removes matching metadata.
    for i in range(3):
        p = dest / f"vaidh_blobs_2026010{i}T000000Z.tar.gz"
        m = dest / f"vaidh_blobs_2026010{i}T000000Z.meta.json"
        p.write_bytes(b"x")
        m.write_text("{}", encoding="utf-8")
    removed = prune_backups(backup_dir=dest, prefix="vaidh_blobs_", suffix=".tar.gz", keep_count=2)
    assert len(removed) == 2


def test_key_inventory_isolation_and_validation(tmp_path: Path) -> None:
    db_dir = tmp_path / "db_backups"
    blob_dir = tmp_path / "blob_backups"
    key_dir = tmp_path / "key_backups_separate"
    key_v1 = base64.b64encode(secrets.token_bytes(32)).decode("ascii")
    key_v2 = base64.b64encode(secrets.token_bytes(32)).decode("ascii")

    # Refuses storing keys inside DB or blob backup directories.
    with pytest.raises(BackupError, match="separate"):
        export_key_inventory(
            active_key_id="k2",
            active_key_b64=key_v2,
            previous_keys_json=json.dumps({"k1": key_v1}),
            key_backup_dir=db_dir,
            disallowed_dirs=(db_dir, blob_dir),
        )
    with pytest.raises(BackupError, match="separate"):
        export_key_inventory(
            active_key_id="k2",
            active_key_b64=key_v2,
            previous_keys_json=json.dumps({"k1": key_v1}),
            key_backup_dir=blob_dir / "nested",
            disallowed_dirs=(db_dir, blob_dir),
        )

    # Missing active key fails clearly.
    with pytest.raises(BackupError, match="required"):
        export_key_inventory(
            active_key_id="k2",
            active_key_b64=None,
            previous_keys_json=None,
            key_backup_dir=key_dir,
            disallowed_dirs=(db_dir, blob_dir),
        )

    # Valid export creates mode-0600 inventory with both key IDs.
    inv_path = export_key_inventory(
        active_key_id="k2",
        active_key_b64=key_v2,
        previous_keys_json=json.dumps({"k1": key_v1}),
        key_backup_dir=key_dir,
        disallowed_dirs=(db_dir, blob_dir),
    )
    assert inv_path.is_file()
    assert (inv_path.stat().st_mode & 0o777) == 0o600
    inv = json.loads(inv_path.read_text(encoding="utf-8"))
    assert inv["active_key_id"] == "k2"
    assert inv["key_ids"] == ["k1", "k2"]


def test_backup_freshness_and_alert_boundary(tmp_path: Path) -> None:
    status_file = tmp_path / "backup_status.json"
    ok, reason = check_backup_freshness(status_file)
    assert ok is False and reason == "backup_status_missing"

    stale_ts = (datetime.now(timezone.utc) - timedelta(hours=30)).isoformat()
    status_file.write_text(json.dumps({"last_success_at": stale_ts}), encoding="utf-8")
    ok, reason = check_backup_freshness(status_file, max_age_hours=25.0)
    assert ok is False and reason.startswith("backup_stale_")

    fresh_ts = datetime.now(timezone.utc).isoformat()
    status_file.write_text(json.dumps({"last_success_at": fresh_ts}), encoding="utf-8")
    assert check_backup_freshness(status_file, max_age_hours=25.0) == (True, "ok")

    # Unconfigured webhook never claims delivery.
    delivered, alert_reason = send_backup_alert(None, event="backup_failed", detail="disk full")
    assert delivered is False
    assert alert_reason == "alert_webhook_not_configured"


def test_restore_rejects_non_test_database_name(tmp_path: Path) -> None:
    dump = tmp_path / "dummy.dump"
    dump.write_bytes(b"not-real")
    with patch("app.services.backup.verify_postgres_dump"):
        with pytest.raises(BackupError, match="Refusing to restore"):
            restore_postgres_dump(
                dump_path=dump,
                target_database_url="postgresql+psycopg://user:pw@host:5432/vaidh_prod",
            )


@pytest.mark.skipif(
    not PG_TEST_URL,
    reason="VAIDH_TEST_POSTGRES_URL not set; skipping real PostgreSQL backup/restore drill.",
)
def test_real_postgres_end_to_end_backup_and_restore_drill(tmp_path: Path) -> None:
    """Full disposable backup & restore drill across PostgreSQL + encrypted blobs + key ring."""
    src_url = make_url(PG_TEST_URL)
    assert src_url.drivername.startswith("postgresql")
    assert "test" in (src_url.database or "").lower()

    # Optional separate restore DB URL; defaults to sibling `vaidh_pg_restore_test`.
    restore_url = os.environ.get("VAIDH_TEST_POSTGRES_RESTORE_URL", "").strip()
    if not restore_url:
        restore_url = str(src_url.set(database="vaidh_pg_restore_test"))

    # 1. Migrate source DB to head and seed.
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", PG_TEST_URL)
    with patch.dict(os.environ, {"VAIDH_DATABASE_URL": PG_TEST_URL}):
        command.upgrade(cfg, "head")

    key_v1 = secrets.token_bytes(32)
    key_v2 = secrets.token_bytes(32)
    src_storage_dir = tmp_path / "src_storage"
    s_v1 = EncryptedFileStorage(root_dir=src_storage_dir, key=key_v1, key_id="drill-key-v1")
    s_v2 = EncryptedFileStorage(
        root_dir=src_storage_dir,
        key=key_v2,
        key_id="drill-key-v2",
        key_ring={"drill-key-v1": key_v1},
    )

    blob_old = s_v1.put_bytes(b"historical legal agreement", document_id="DOC-OLD", matter_id="A-ACQ-001", firm_id="FIRM-A")
    blob_new = s_v2.put_bytes(b"active legal agreement", document_id="DOC-NEW", matter_id="A-ACQ-001", firm_id="FIRM-A")

    src_engine = create_engine(PG_TEST_URL, future=True)
    SessionMaker = sessionmaker(bind=src_engine, autoflush=False, autocommit=False)
    with SessionMaker() as db:
        seed_database(db, demo_password=get_settings().demo_password)
        db.execute(text("DELETE FROM documents WHERE id IN ('DOC-OLD', 'DOC-NEW');"))
        db.add_all(
            [
                Document(
                    id="DOC-OLD",
                    firm_id="FIRM-A",
                    matter_id="A-ACQ-001",
                    original_filename="old.pdf",
                    display_name="old.pdf",
                    storage_key=blob_old.storage_key,
                    detected_mime_type="application/pdf",
                    detected_file_type="pdf",
                    size_bytes=blob_old.size_bytes,
                    sha256_checksum=blob_old.sha256_checksum,
                    encryption_algorithm=blob_old.algorithm,
                    encryption_key_id=blob_old.key_id,
                    encryption_nonce_b64=blob_old.nonce_b64,
                    status="active",
                    extraction_status="indexed",
                    uploaded_by="A-PARTNER",
                ),
                Document(
                    id="DOC-NEW",
                    firm_id="FIRM-A",
                    matter_id="A-ACQ-001",
                    original_filename="new.pdf",
                    display_name="new.pdf",
                    storage_key=blob_new.storage_key,
                    detected_mime_type="application/pdf",
                    detected_file_type="pdf",
                    size_bytes=blob_new.size_bytes,
                    sha256_checksum=blob_new.sha256_checksum,
                    encryption_algorithm=blob_new.algorithm,
                    encryption_key_id=blob_new.key_id,
                    encryption_nonce_b64=blob_new.nonce_b64,
                    status="active",
                    extraction_status="indexed",
                    uploaded_by="A-PARTNER",
                ),
            ]
        )
        db.commit()
    src_engine.dispose()

    # 2. Backup DB, blobs, and SEPARATED key inventory.
    db_backup_dir = tmp_path / "backups_db"
    blob_backup_dir = tmp_path / "backups_blobs"
    key_backup_dir = tmp_path / "backups_keys_isolated"

    db_art = backup_postgres(database_url=PG_TEST_URL, dest_dir=db_backup_dir)
    blob_art = backup_encrypted_blobs(storage_root=src_storage_dir, dest_dir=blob_backup_dir)
    inv_path = export_key_inventory(
        active_key_id="drill-key-v2",
        active_key_b64=base64.b64encode(key_v2).decode("ascii"),
        previous_keys_json=json.dumps({"drill-key-v1": base64.b64encode(key_v1).decode("ascii")}),
        key_backup_dir=key_backup_dir,
        disallowed_dirs=(db_backup_dir, blob_backup_dir),
    )

    # 3. Restore into fresh disposable PostgreSQL DB + fresh blob dir + loaded key inventory.
    restore_storage_dir = tmp_path / "restored_storage"
    restore_postgres_dump(dump_path=db_art.path, target_database_url=restore_url)
    assert restore_blob_archive(archive_path=blob_art.path, target_dir=restore_storage_dir) == 2

    inv = json.loads(inv_path.read_text(encoding="utf-8"))
    active_kid = inv["active_key_id"]
    active_key = base64.b64decode(inv["keys_b64"][active_kid])
    prev_ring = {
        k: base64.b64decode(v) for k, v in inv["keys_b64"].items() if k != active_kid
    }
    restored_storage = EncryptedFileStorage(
        root_dir=restore_storage_dir,
        key=active_key,
        key_id=active_kid,
        key_ring=prev_ring,
    )

    # 4. Verify alembic revision + BOTH historical and active key documents decrypt & match SHA-256!
    verify_result = verify_restored_documents(
        database_url=restore_url,
        storage_root=restore_storage_dir,
        storage=restored_storage,
        expected_alembic_revision="0010_document_blobs",
    )
    assert verify_result["alembic_revision"] == "0010_document_blobs"
    assert verify_result["verified_documents"] >= 2

    # 5. Missing historical key MUST fail cleanly with UnknownKeyError (no plaintext fallback!).
    incomplete_storage = EncryptedFileStorage(
        root_dir=restore_storage_dir,
        key=active_key,
        key_id=active_kid,
    )
    with pytest.raises(UnknownKeyError, match="drill-key-v1"):
        verify_restored_documents(
            database_url=restore_url,
            storage_root=restore_storage_dir,
            storage=incomplete_storage,
            expected_alembic_revision="0010_document_blobs",
        )


def test_mutation_lock_blocks_writes_during_backup_quiescence_window(tmp_path: Path) -> None:
    storage_root = tmp_path / "storage"
    with blob_mutation_lock(storage_root, exclusive=True, timeout_seconds=1.0):
        with pytest.raises(StorageBusyError):
            with blob_mutation_lock(storage_root, exclusive=False, timeout_seconds=0.15):
                pass
    with blob_mutation_lock(storage_root, exclusive=False, timeout_seconds=1.0):
        with blob_mutation_lock(storage_root, exclusive=False, timeout_seconds=1.0):
            pass


def test_blob_backup_rejects_symlinks_and_key_export_rejects_parent_overlap(tmp_path: Path) -> None:
    src = tmp_path / "storage"
    src.mkdir()
    outside = tmp_path / "outside_secret.txt"
    outside.write_bytes(b"do-not-archive")
    (src / "evil_link.enc").symlink_to(outside)

    with pytest.raises(BackupError, match="[Ss]ymlink"):
        backup_encrypted_blobs(storage_root=src, dest_dir=tmp_path / "blob_backups")

    parent = tmp_path / "parent_dir"
    db_dir = parent / "db"
    blob_dir = parent / "blobs"
    key_b64 = base64.b64encode(secrets.token_bytes(32)).decode("ascii")
    with pytest.raises(BackupError, match="separate"):
        export_key_inventory(
            active_key_id="k1",
            active_key_b64=key_b64,
            previous_keys_json=None,
            key_backup_dir=parent,
            disallowed_dirs=(db_dir, blob_dir, src),
        )


def test_coordinated_backup_orchestrator_manifest_retention_metrics_and_webhook(
    tmp_path: Path,
) -> None:
    import http.server
    import threading
    import time

    received_alerts: list[dict] = []

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            received_alerts.append(json.loads(self.rfile.read(length).decode("utf-8")))
            self.send_response(200)
            self.end_headers()

        def log_message(self, format, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        storage_root = tmp_path / "storage"
        storage_root.mkdir()
        (storage_root / "doc1.enc").write_bytes(b"enc1")
        backup_dir = tmp_path / "backups"
        get_metrics().reset()

        def _fake_pg(*, database_url: str, dest_dir: Path) -> BackupArtifact:
            dest_dir.mkdir(parents=True, exist_ok=True)
            dump = dest_dir / f"vaidh_pg_{secrets.token_hex(3)}.dump"
            meta = dump.with_suffix(".meta.json")
            dump.write_bytes(b"fake-pg-dump")
            meta.write_text(
                json.dumps({"db_version": "17.11", "alembic_revision": "0009_password_reset_tokens"}),
                encoding="utf-8",
            )
            return BackupArtifact("postgresql", dump, meta, "a" * 64, 12, 1.0, "2026-12-20T00:00:00+00:00")

        with patch("app.services.backup.backup_postgres", side_effect=_fake_pg):
            res1 = run_coordinated_backup(
                database_url="postgresql+psycopg://u:p@localhost/vaidh_test",
                storage_root=storage_root,
                backup_dir=backup_dir,
                keep_count=1,
            )
            time.sleep(1.05)  # Distinct second timestamp slug for deterministic retention order.
            res2 = run_coordinated_backup(
                database_url="postgresql+psycopg://u:p@localhost/vaidh_test",
                storage_root=storage_root,
                backup_dir=backup_dir,
                keep_count=1,
            )

        assert res1["status"] == "complete"
        assert res2["status"] == "complete"
        assert len(res2["pruned_sets"]) == 1
        manifests = list(backup_dir.glob("vaidh_set_*.manifest.json"))
        assert len(manifests) == 1
        manifest = json.loads(manifests[0].read_text(encoding="utf-8"))
        assert manifest["status"] == "complete"
        assert manifest["alembic_revision"] == "0009_password_reset_tokens"

        with patch.dict(os.environ, {"VAIDH_BACKUP_DIR": str(backup_dir)}):
            prom = get_metrics().render_prometheus()
            assert "vaidh_backup_last_success_timestamp_seconds " in prom
            assert "vaidh_backup_last_success_timestamp_seconds 0\n" not in prom

        with patch("app.services.backup.backup_postgres", side_effect=BackupError("simulated pg failure")):
            with pytest.raises(BackupError, match="simulated pg failure"):
                run_coordinated_backup(
                    database_url="postgresql+psycopg://u:p@localhost/vaidh_test",
                    storage_root=storage_root,
                    backup_dir=backup_dir,
                    alert_webhook_url=f"http://127.0.0.1:{port}/alert",
                )

        assert len(received_alerts) == 1
        assert received_alerts[0]["event"] == "backup_failed"
        with patch.dict(os.environ, {"VAIDH_BACKUP_DIR": str(backup_dir)}):
            prom_fail = get_metrics().render_prometheus()
            assert "vaidh_backup_failures_total 1\n" in prom_fail
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize(
    "raw_url",
    [
        "postgres://u%5F1:p%40ss%2Fword%25@db.example:5432/vaidh_db?connect_timeout=10&sslmode=require",
        "postgresql://u%5F1:p%40ss%2Fword%25@db.example:5432/vaidh_db?connect_timeout=10&sslmode=require",
        "postgresql+psycopg://u%5F1:p%40ss%2Fword%25@db.example:5432/vaidh_db?connect_timeout=10&sslmode=require",
    ],
)
def test_pg_env_and_args_normalizes_schemes_preserves_credentials_and_forwards_sslmode(
    raw_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("PGSSLMODE", raising=False)
    monkeypatch.delenv("PGPASSWORD", raising=False)

    env, args = _pg_env_and_args(raw_url)
    assert env["PGPASSWORD"] == "p@ss/word%"
    assert env["PGSSLMODE"] == "require"
    assert args == ["-h", "db.example", "-p", "5432", "-U", "u_1", "-d", "vaidh_db"]
    # Credentials must never appear in CLI args.
    joined_args = " ".join(args)
    assert "p@ss/word%" not in joined_args
    assert "p%40ss" not in joined_args


@pytest.mark.parametrize("sslmode", ["require", "verify-full", "prefer", "disable"])
def test_pg_env_and_args_forwards_all_supported_sslmodes(
    sslmode: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("PGSSLMODE", raising=False)
    env, _args = _pg_env_and_args(
        f"postgres://user:secretpw@db.example:5432/vaidh_db?sslmode={sslmode}&application_name=vaidh"
    )
    assert env["PGSSLMODE"] == sslmode
    assert env["PGPASSWORD"] == "secretpw"


def test_pg_env_and_args_preserves_behavior_when_sslmode_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("PGSSLMODE", raising=False)
    env, args = _pg_env_and_args("postgresql://user:secretpw@db.example:5432/vaidh_db?connect_timeout=10")
    assert "PGSSLMODE" not in env
    assert env["PGPASSWORD"] == "secretpw"
    assert args == ["-h", "db.example", "-p", "5432", "-U", "user", "-d", "vaidh_db"]


@pytest.mark.parametrize(
    "bad_url",
    [
        "sqlite:///tmp/local_secret.db",
        "mysql://user:super-secret-pw@db.example:3306/vaidh",
        "not-a-valid-url-super-secret-pw",
        "",
    ],
)
def test_pg_env_and_args_rejects_unsupported_schemes_without_leaking_credentials(
    bad_url: str,
) -> None:
    with pytest.raises(BackupError) as exc_info:
        _pg_env_and_args(bad_url)
    msg = str(exc_info.value)
    assert "super-secret-pw" not in msg
    assert "user" not in msg


@pytest.mark.skipif(
    not PG_TEST_URL,
    reason="VAIDH_TEST_POSTGRES_URL not set; skipping real PostgreSQL database-mode backup/restore drill.",
)
def test_real_postgres_database_mode_backup_and_restore_drill(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Full disposable backup & restore drill in production VAIDH_STORAGE_BACKEND=database mode."""
    src_url = make_url(PG_TEST_URL)
    assert src_url.drivername.startswith("postgresql")
    assert "test" in (src_url.database or "").lower()

    restore_url = os.environ.get("VAIDH_TEST_POSTGRES_RESTORE_URL", "").strip()
    if not restore_url:
        restore_url = str(src_url.set(database="vaidh_pg_restore_test"))

    monkeypatch.setenv("VAIDH_STORAGE_BACKEND", "database")

    # 1. Migrate source DB to head and ensure clean documents/document_blobs state in test DB.
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", PG_TEST_URL)
    with patch.dict(os.environ, {"VAIDH_DATABASE_URL": PG_TEST_URL}):
        command.upgrade(cfg, "head")

    key_v1 = secrets.token_bytes(32)
    key_v2 = secrets.token_bytes(32)
    wrong_key = secrets.token_bytes(32)
    unused_root = tmp_path / "unused_storage_root"
    old_plaintext = b"historical confidential agreement in document_blobs"
    new_plaintext = b"active confidential agreement in document_blobs"

    src_engine = create_engine(PG_TEST_URL, future=True)
    SessionMaker = sessionmaker(bind=src_engine, autoflush=False, autocommit=False)
    try:
        with SessionMaker() as db:
            seed_database(db, demo_password=get_settings().demo_password)
            db.execute(text("DELETE FROM document_blobs;"))
            db.execute(text("DELETE FROM documents;"))
            db.commit()

            s_v1 = EncryptedFileStorage(
                root_dir=unused_root,
                key=key_v1,
                key_id="db-drill-key-v1",
                backend="database",
            )
            s_v2 = EncryptedFileStorage(
                root_dir=unused_root,
                key=key_v2,
                key_id="db-drill-key-v2",
                key_ring={"db-drill-key-v1": key_v1},
                backend="database",
            )

            blob_old = s_v1.put_bytes(
                old_plaintext,
                document_id="DOC-DB-OLD",
                matter_id="A-ACQ-001",
                firm_id="FIRM-A",
                db=db,
            )
            blob_new = s_v2.put_bytes(
                new_plaintext,
                document_id="DOC-DB-NEW",
                matter_id="A-ACQ-001",
                firm_id="FIRM-A",
                db=db,
            )

            db.add_all(
                [
                    Document(
                        id="DOC-DB-OLD",
                        firm_id="FIRM-A",
                        matter_id="A-ACQ-001",
                        original_filename="db_old.pdf",
                        display_name="db_old.pdf",
                        storage_key=blob_old.storage_key,
                        detected_mime_type="application/pdf",
                        detected_file_type="pdf",
                        size_bytes=blob_old.size_bytes,
                        sha256_checksum=blob_old.sha256_checksum,
                        encryption_algorithm=blob_old.algorithm,
                        encryption_key_id=blob_old.key_id,
                        encryption_nonce_b64=blob_old.nonce_b64,
                        status="active",
                        extraction_status="indexed",
                        uploaded_by="A-PARTNER",
                    ),
                    Document(
                        id="DOC-DB-NEW",
                        firm_id="FIRM-A",
                        matter_id="A-ACQ-001",
                        original_filename="db_new.pdf",
                        display_name="db_new.pdf",
                        storage_key=blob_new.storage_key,
                        detected_mime_type="application/pdf",
                        detected_file_type="pdf",
                        size_bytes=blob_new.size_bytes,
                        sha256_checksum=blob_new.sha256_checksum,
                        encryption_algorithm=blob_new.algorithm,
                        encryption_key_id=blob_new.key_id,
                        encryption_nonce_b64=blob_new.nonce_b64,
                        status="active",
                        extraction_status="indexed",
                        uploaded_by="A-PARTNER",
                    ),
                ]
            )
            db.flush()
            s_v1.attach_document(blob_old.storage_key, "DOC-DB-OLD", db)
            s_v2.attach_document(blob_new.storage_key, "DOC-DB-NEW", db)
            db.commit()

            stored_old = db.get(DocumentBlob, blob_old.storage_key)
            assert stored_old is not None
            assert old_plaintext not in bytes(stored_old.ciphertext)
            assert not unused_root.exists()

        # 2. Execute real coordinated backup in database mode (no pg_dump/storage mocks).
        backup_dir = tmp_path / "coordinated_db_backups"
        key_backup_dir = tmp_path / "keys_isolated"
        coord = run_coordinated_backup(
            database_url=PG_TEST_URL,
            storage_root=unused_root,
            backup_dir=backup_dir,
            storage_backend="database",
        )
        assert coord["status"] == "complete"
        manifest = json.loads(Path(coord["manifest_path"]).read_text(encoding="utf-8"))
        assert manifest["storage_backend"] == "database"
        assert manifest["blob_storage"] == "included_in_database_dump"
        assert manifest["blob_filename"] is None
        dump_path = backup_dir / manifest["db_filename"]
        assert dump_path.is_file()

        # Verify dump TOC includes document_blobs table data.
        pg_restore_bin = shutil.which("pg_restore")
        assert pg_restore_bin is not None
        toc = subprocess.run(
            [pg_restore_bin, "--list", str(dump_path)],
            capture_output=True,
            text=True,
            check=True,
        )
        assert "document_blobs" in toc.stdout

        inv_path = export_key_inventory(
            active_key_id="db-drill-key-v2",
            active_key_b64=base64.b64encode(key_v2).decode("ascii"),
            previous_keys_json=json.dumps({"db-drill-key-v1": base64.b64encode(key_v1).decode("ascii")}),
            key_backup_dir=key_backup_dir,
            disallowed_dirs=(backup_dir,),
        )

        # 3. Restore dump into separate disposable restore PostgreSQL DB.
        restore_postgres_dump(dump_path=dump_path, target_database_url=restore_url)

        inv = json.loads(inv_path.read_text(encoding="utf-8"))
        active_kid = inv["active_key_id"]
        active_key = base64.b64decode(inv["keys_b64"][active_kid])
        prev_ring = {k: base64.b64decode(v) for k, v in inv["keys_b64"].items() if k != active_kid}
        restored_storage = EncryptedFileStorage(
            root_dir=unused_root,
            key=active_key,
            key_id=active_kid,
            key_ring=prev_ring,
            backend="database",
        )

        # 4. Verify alembic revision, blob integrity, key-ring decryption, and exact plaintext.
        verify_result = verify_restored_documents(
            database_url=restore_url,
            storage_root=unused_root,
            storage=restored_storage,
            expected_alembic_revision="0010_document_blobs",
        )
        assert verify_result["alembic_revision"] == "0010_document_blobs"
        assert verify_result["verified_documents"] == 2

        restore_engine = create_engine(restore_url, future=True)
        RestoreSession = sessionmaker(bind=restore_engine, autoflush=False, autocommit=False)
        try:
            with RestoreSession() as rdb:
                restored_old = rdb.get(Document, "DOC-DB-OLD")
                restored_new = rdb.get(Document, "DOC-DB-NEW")
                assert restored_old is not None and restored_new is not None
                assert (
                    restored_storage.get_bytes(
                        restored_old.storage_key,
                        nonce_b64=restored_old.encryption_nonce_b64,
                        document_id=restored_old.id,
                        matter_id=restored_old.matter_id,
                        firm_id=restored_old.firm_id,
                        expected_sha256=restored_old.sha256_checksum,
                        key_id=restored_old.encryption_key_id,
                        db=rdb,
                    )
                    == old_plaintext
                )
                assert (
                    restored_storage.get_bytes(
                        restored_new.storage_key,
                        nonce_b64=restored_new.encryption_nonce_b64,
                        document_id=restored_new.id,
                        matter_id=restored_new.matter_id,
                        firm_id=restored_new.firm_id,
                        expected_sha256=restored_new.sha256_checksum,
                        key_id=restored_new.encryption_key_id,
                        db=rdb,
                    )
                    == new_plaintext
                )

            # 5. Missing historical key and wrong active key must fail closed.
            missing_hist_storage = EncryptedFileStorage(
                root_dir=unused_root,
                key=active_key,
                key_id=active_kid,
                backend="database",
            )
            with pytest.raises(UnknownKeyError, match="db-drill-key-v1"):
                verify_restored_documents(
                    database_url=restore_url,
                    storage_root=unused_root,
                    storage=missing_hist_storage,
                    expected_alembic_revision="0010_document_blobs",
                )

            wrong_key_storage = EncryptedFileStorage(
                root_dir=unused_root,
                key=wrong_key,
                key_id=active_kid,
                key_ring=prev_ring,
                backend="database",
            )
            with pytest.raises(StorageIntegrityError, match="decryption"):
                verify_restored_documents(
                    database_url=restore_url,
                    storage_root=unused_root,
                    storage=wrong_key_storage,
                    expected_alembic_revision="0010_document_blobs",
                )

            # 6. Checksum mismatch on restored DB row must fail closed.
            with RestoreSession() as rdb:
                rdb.execute(
                    text("UPDATE documents SET sha256_checksum = :bad WHERE id = 'DOC-DB-NEW';"),
                    {"bad": "0" * 64},
                )
                rdb.commit()
            with pytest.raises(StorageIntegrityError, match="checksum"):
                verify_restored_documents(
                    database_url=restore_url,
                    storage_root=unused_root,
                    storage=restored_storage,
                    expected_alembic_revision="0010_document_blobs",
                )
        finally:
            restore_engine.dispose()
    finally:
        with SessionMaker() as cleanup_db:
            cleanup_db.execute(text("DELETE FROM document_blobs;"))
            cleanup_db.execute(text("DELETE FROM documents;"))
            cleanup_db.commit()
        src_engine.dispose()
