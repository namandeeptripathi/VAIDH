"""Phase 3 tests: durable database encrypted blob storage, migration, and persistence."""

from __future__ import annotations

import base64
from pathlib import Path
import secrets
from unittest.mock import patch

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, event, func, inspect, select
from sqlalchemy.orm import Session, sessionmaker

from app.api.documents import get_storage
from app.config import ProductionConfigurationError, Settings, get_settings, validate_production_settings
from app.db import Base, get_db
from app.import_sources import import_sources_to_workspace
from app.main import create_app
from app.migrate_blobs_to_db import migrate_filesystem_blobs_to_db
from app.models.document import Document, DocumentBlob
from app.seed import seed_database
from app.services.storage import (
    EncryptedFileStorage,
    StorageError,
    StorageIntegrityError,
    UnknownKeyError,
)
from tests.conftest import attach_csrf_propagation, login_as

BACKEND_DIR = Path(__file__).resolve().parents[1]


def _make_db_storage(tmp_path: Path, *, key: bytes | None = None, key_id: str = "db-key-1") -> EncryptedFileStorage:
    return EncryptedFileStorage(
        root_dir=tmp_path / "unused_fs_root",
        key=key or secrets.token_bytes(32),
        key_id=key_id,
        backend="database",
    )


def _make_app_client(db_session: Session, storage: EncryptedFileStorage) -> TestClient:
    app = create_app()
    app.dependency_overrides[get_db] = lambda: db_session
    app.dependency_overrides[get_storage] = lambda: storage
    return attach_csrf_propagation(TestClient(app))


def _minimal_pdf() -> bytes:
    import io
    from pypdf import PdfWriter

    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def test_production_rejects_filesystem_storage_backend() -> None:
    bad = Settings(
        env="production",
        database_url="postgresql+psycopg://u:p@db.internal:5432/vaidh",
        frontend_origin="https://vaidh-kappa.vercel.app",
        session_cookie_secure=True,
        session_cookie_samesite="none",
        storage_backend="filesystem",
        storage_key_b64=base64.b64encode(secrets.token_bytes(32)).decode("ascii"),
        storage_key_id="prod-key-1",
    )
    with pytest.raises(ProductionConfigurationError, match="VAIDH_STORAGE_BACKEND"):
        validate_production_settings(bad)


def test_db_blob_encrypt_decrypt_integrity_and_key_errors(db_session: Session, tmp_path: Path) -> None:
    key = secrets.token_bytes(32)
    other_key = secrets.token_bytes(32)
    storage = _make_db_storage(tmp_path, key=key, key_id="k1")
    plaintext = b"CONFIDENTIAL LEGAL AGREEMENT CONTENT"

    meta = storage.put_bytes(
        plaintext,
        document_id="doc-1",
        matter_id="A-ACQ-001",
        firm_id="FIRM-A",
        db=db_session,
    )
    db_session.commit()

    # No filesystem files created.
    assert not (tmp_path / "unused_fs_root").exists()

    # Ciphertext stored in DB, never plaintext.
    blob = db_session.get(DocumentBlob, meta.storage_key)
    assert blob is not None
    assert plaintext not in blob.ciphertext

    # Happy-path decryption + checksum check.
    got = storage.get_bytes(
        meta.storage_key,
        nonce_b64=meta.nonce_b64,
        document_id="doc-1",
        matter_id="A-ACQ-001",
        firm_id="FIRM-A",
        expected_sha256=meta.sha256_checksum,
        key_id="k1",
        db=db_session,
    )
    assert got == plaintext

    # Wrong AAD (different matter_id/document_id) fails.
    with pytest.raises(StorageIntegrityError):
        storage.get_bytes(
            meta.storage_key,
            nonce_b64=meta.nonce_b64,
            document_id="doc-1",
            matter_id="B-MATTER-001",
            firm_id="FIRM-A",
            key_id="k1",
            db=db_session,
        )

    # Wrong key fails.
    wrong_key_storage = _make_db_storage(tmp_path, key=other_key, key_id="k1")
    with pytest.raises(StorageIntegrityError):
        wrong_key_storage.get_bytes(
            meta.storage_key,
            nonce_b64=meta.nonce_b64,
            document_id="doc-1",
            matter_id="A-ACQ-001",
            firm_id="FIRM-A",
            key_id="k1",
            db=db_session,
        )

    # Unknown key ID fails.
    with pytest.raises(UnknownKeyError):
        storage.get_bytes(
            meta.storage_key,
            nonce_b64=meta.nonce_b64,
            document_id="doc-1",
            matter_id="A-ACQ-001",
            firm_id="FIRM-A",
            key_id="missing-key",
            db=db_session,
        )

    # Corrupted ciphertext fails integrity check.
    original_ct = bytes(blob.ciphertext)
    blob.ciphertext = b"X" + original_ct[1:]
    db_session.commit()
    with pytest.raises(StorageIntegrityError):
        storage.get_bytes(
            meta.storage_key,
            nonce_b64=meta.nonce_b64,
            document_id="doc-1",
            matter_id="A-ACQ-001",
            firm_id="FIRM-A",
            key_id="k1",
            db=db_session,
        )

    # Missing blob fails cleanly.
    storage.delete(meta.storage_key, db=db_session)
    db_session.commit()
    with pytest.raises(StorageError, match="unavailable"):
        storage.get_bytes(
            meta.storage_key,
            nonce_b64=meta.nonce_b64,
            document_id="doc-1",
            matter_id="A-ACQ-001",
            firm_id="FIRM-A",
            key_id="k1",
            db=db_session,
        )


def test_db_blob_key_rotation(db_session: Session, tmp_path: Path) -> None:
    old_key = secrets.token_bytes(32)
    new_key = secrets.token_bytes(32)
    old_storage = _make_db_storage(tmp_path, key=old_key, key_id="k-old")
    plaintext = b"ROTATION TEST PAYLOAD"

    meta = old_storage.put_bytes(
        plaintext,
        document_id="rot-doc",
        matter_id="A-ACQ-001",
        firm_id="FIRM-A",
        db=db_session,
    )
    db_session.commit()

    new_storage = EncryptedFileStorage(
        root_dir=tmp_path / "unused",
        key=new_key,
        key_id="k-new",
        key_ring={"k-old": old_key},
        backend="database",
    )
    rotated = new_storage.reencrypt_blob_file(
        meta.storage_key,
        nonce_b64=meta.nonce_b64,
        source_key_id="k-old",
        document_id="rot-doc",
        matter_id="A-ACQ-001",
        firm_id="FIRM-A",
        expected_sha256=meta.sha256_checksum,
        db=db_session,
    )
    db_session.commit()
    assert rotated.key_id == "k-new"

    # Decryptable with new key alone (old key removed from ring).
    new_only = _make_db_storage(tmp_path, key=new_key, key_id="k-new")
    assert (
        new_only.get_bytes(
            rotated.storage_key,
            nonce_b64=rotated.nonce_b64,
            document_id="rot-doc",
            matter_id="A-ACQ-001",
            firm_id="FIRM-A",
            expected_sha256=meta.sha256_checksum,
            key_id="k-new",
            db=db_session,
        )
        == plaintext
    )


def test_upload_restart_persistence_isolation_and_cascade_delete(
    db_session: Session,
    tmp_path: Path,
) -> None:
    key = secrets.token_bytes(32)
    storage = _make_db_storage(tmp_path, key=key, key_id="persist-k1")
    pdf_bytes = _minimal_pdf()

    # Instance 1 uploads document.
    with _make_app_client(db_session, storage) as client1:
        login_as(client1, "maya@mehtarao.example")
        up = client1.post(
            "/api/v1/matters/A-ACQ-001/documents",
            files={"file": ("persist_test.pdf", pdf_bytes, "application/pdf")},
        )
        assert up.status_code == 201, up.text
        doc_id = up.json()["id"]

    # Confirm blob exists in DB linked to document_id (no local files).
    blob = db_session.scalar(select(DocumentBlob).where(DocumentBlob.document_id == doc_id))
    assert blob is not None
    assert not (tmp_path / "unused_fs_root").exists()

    # Simulated backend restart: fresh app + fresh EncryptedFileStorage instance.
    restarted_storage = _make_db_storage(tmp_path, key=key, key_id="persist-k1")
    with _make_app_client(db_session, restarted_storage) as client2:
        login_as(client2, "maya@mehtarao.example")
        dl = client2.get(f"/api/v1/documents/{doc_id}/download")
        assert dl.status_code == 200
        assert dl.content == pdf_bytes
        client2.post("/api/v1/auth/logout")

        # Cross-firm denial.
        login_as(client2, "leena@iyermenon.example")
        assert client2.get(f"/api/v1/documents/{doc_id}/download").status_code == 404

    # Deleting owning Document cascades deletion of DocumentBlob.
    doc_row = db_session.get(Document, doc_id)
    assert doc_row is not None
    db_session.delete(doc_row)
    db_session.commit()
    assert db_session.scalar(select(DocumentBlob).where(DocumentBlob.document_id == doc_id)) is None


def test_upload_rollback_leaves_no_orphan_db_blob(db_session: Session, tmp_path: Path) -> None:
    storage = _make_db_storage(tmp_path)
    pdf_bytes = _minimal_pdf()
    initial_blobs = db_session.scalar(select(func.count()).select_from(DocumentBlob))

    with _make_app_client(db_session, storage) as client:
        login_as(client, "maya@mehtarao.example")
        with patch("app.api.documents.record_audit_event", side_effect=RuntimeError("boom")):
            with pytest.raises(RuntimeError, match="boom"):
                client.post(
                    "/api/v1/matters/A-ACQ-001/documents",
                    files={"file": ("rollback.pdf", pdf_bytes, "application/pdf")},
                )

    assert db_session.scalar(select(func.count()).select_from(DocumentBlob)) == initial_blobs


def test_sample_documents_persist_in_db_and_survive_restart(
    db_session: Session,
    tmp_path: Path,
) -> None:
    key = secrets.token_bytes(32)
    storage = _make_db_storage(tmp_path, key=key, key_id="sample-k1")

    res1 = import_sources_to_workspace(db_session, storage)
    assert res1 == {"imported_active": 8, "imported_staged": 1, "skipped": 0, "total_manifest": 9}
    assert db_session.scalar(select(func.count()).select_from(DocumentBlob)) == 9
    assert not (tmp_path / "unused_fs_root").exists()

    # Idempotent re-run.
    res2 = import_sources_to_workspace(db_session, storage)
    assert res2 == {"imported_active": 0, "imported_staged": 0, "skipped": 9, "total_manifest": 9}

    # Fresh app instance retrieves documents with proper RBAC.
    restarted_storage = _make_db_storage(tmp_path, key=key, key_id="sample-k1")
    aravali = db_session.scalar(select(Document).where(Document.source_id == "SRC-ARAVALI-BRIEF"))
    malabar = db_session.scalar(select(Document).where(Document.source_id == "SRC-MALABAR-AGREEMENT"))
    assert aravali is not None and malabar is not None

    with _make_app_client(db_session, restarted_storage) as client:
        login_as(client, "maya@mehtarao.example")
        assert client.get(f"/api/v1/documents/{aravali.id}/preview").status_code == 200
        assert client.get(f"/api/v1/documents/{malabar.id}/preview").status_code == 404
        client.post("/api/v1/auth/logout")

        login_as(client, "leena@iyermenon.example")
        assert client.get(f"/api/v1/documents/{malabar.id}/preview").status_code == 200
        assert client.get(f"/api/v1/documents/{aravali.id}/preview").status_code == 404


def test_filesystem_to_db_blob_migration(db_session: Session, tmp_path: Path) -> None:
    key = secrets.token_bytes(32)
    fs_root = tmp_path / "fs_blobs"
    fs_storage = EncryptedFileStorage(root_dir=fs_root, key=key, key_id="mig-k1", backend="filesystem")

    res = import_sources_to_workspace(db_session, fs_storage)
    assert res["imported_active"] == 8 and res["imported_staged"] == 1
    assert db_session.scalar(select(func.count()).select_from(DocumentBlob)) == 0
    assert len(list(fs_root.glob("*.enc"))) == 9

    # Remove 1 source file to confirm missing sources are reported (never silently skipped).
    first_doc = db_session.scalars(select(Document).order_by(Document.created_at.asc())).first()
    assert first_doc is not None
    (fs_root / first_doc.storage_key).unlink()

    # Dry run writes nothing.
    dry = migrate_filesystem_blobs_to_db(db_session, storage_root=fs_root, dry_run=True)
    assert dry["migrated"] == 8
    assert dry["missing_count"] == 1
    assert first_doc.id in dry["missing_document_ids"]
    assert db_session.scalar(select(func.count()).select_from(DocumentBlob)) == 0

    # Real run migrates 8, reports 1 missing, preserves original .enc files.
    real = migrate_filesystem_blobs_to_db(db_session, storage_root=fs_root, dry_run=False)
    assert real["migrated"] == 8
    assert real["missing_count"] == 1
    assert len(list(fs_root.glob("*.enc"))) == 8

    # Idempotent re-run.
    rerun = migrate_filesystem_blobs_to_db(db_session, storage_root=fs_root, dry_run=False)
    assert rerun["migrated"] == 0
    assert rerun["already_present"] == 8
    assert rerun["missing_count"] == 1

    # Migrated blobs decrypt cleanly via database storage backend without touching files.
    db_storage = _make_db_storage(tmp_path, key=key, key_id="mig-k1")
    for doc in db_session.scalars(select(Document)).all():
        if doc.id == first_doc.id:
            continue
        plaintext = db_storage.get_bytes(
            doc.storage_key,
            nonce_b64=doc.encryption_nonce_b64,
            document_id=doc.id,
            matter_id=doc.matter_id,
            firm_id=doc.firm_id,
            expected_sha256=doc.sha256_checksum,
            key_id=doc.encryption_key_id,
            db=db_session,
        )
        assert len(plaintext) == doc.size_bytes


def test_alembic_migration_0010_upgrade_and_downgrade(tmp_path: Path) -> None:
    db_file = tmp_path / "mig0010.db"
    db_url = f"sqlite:///{db_file}"
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)

    with patch.dict("os.environ", {"VAIDH_DATABASE_URL": db_url}):
        command.upgrade(cfg, "0009_password_reset_tokens")
        eng = create_engine(db_url)
        assert "document_blobs" not in inspect(eng).get_table_names()

        command.upgrade(cfg, "0010_document_blobs")
        assert "document_blobs" in inspect(eng).get_table_names()

        command.downgrade(cfg, "0009_password_reset_tokens")
        assert "document_blobs" not in inspect(eng).get_table_names()
        eng.dispose()
