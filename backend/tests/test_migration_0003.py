"""Genuine revision-0002 -> 0003 Alembic migration security & preservation tests."""

from __future__ import annotations

import base64
from datetime import datetime, timezone
from pathlib import Path
import secrets
import sqlite3
import uuid

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from app.api.documents import get_storage
from app.config import get_settings
from app.db import get_db
from app.main import create_app
from app.seed import seed_database
from app.services.extraction import extract_text_from_bytes
from app.services.storage import EncryptedFileStorage
from app.services.validation import validate_upload_bytes
from tests.conftest import attach_csrf_propagation, login_as

BACKEND_DIR = Path(__file__).resolve().parents[1]
SOURCES_DIR = Path(__file__).resolve().parents[2] / "sample_data" / "sources"

SAMPLE_SOURCES = [
    ("FIRM-A", "A-ACQ-001", "SRC-AGREEMENT", "01_acquisition_agreement_v1.docx"),
    ("FIRM-A", "A-ACQ-001", "SRC-CLIENT-NOTE", "03_bilingual_client_note.docx"),
    ("FIRM-A", "A-RESTRICTED-002", "SRC-ARAVALI-BRIEF", "08_aravali_restricted_dispute.pdf"),
    ("FIRM-B", "B-MATTER-001", "SRC-MALABAR-AGREEMENT", "09_malabar_supplier_agreement.docx"),
]

CANARIES = [
    b"Kaveri Devices Private Limited",
    "ग्राहक के निर्देश".encode("utf-8"),
    b"Vindhya Analytics",
    b"18,75,000",
    b"Konkan Industrial Supplies",
]


def _make_alembic_config(db_url: str) -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    return cfg


def test_genuine_0002_to_0003_upgrade_removes_plaintext_and_preserves_search_and_preview(
    tmp_path: Path,
    monkeypatch,
) -> None:
    db_file = tmp_path / "legacy_0002.db"
    db_url = f"sqlite:///{db_file}"
    key = secrets.token_bytes(32)
    key_b64 = base64.b64encode(key).decode("ascii")
    storage_dir = tmp_path / "migrated_store"
    storage = EncryptedFileStorage(root_dir=storage_dir, key=key, key_id="mig-key-1")

    monkeypatch.setenv("VAIDH_DATABASE_URL", db_url)
    monkeypatch.setenv("VAIDH_STORAGE_KEY_B64", key_b64)
    monkeypatch.setenv("VAIDH_STORAGE_KEY_ID", "mig-key-1")
    monkeypatch.setenv("VAIDH_STORAGE_ROOT", str(storage_dir))

    # 1. Create a genuine revision-0002 database in WAL mode.
    cfg = _make_alembic_config(db_url)
    command.upgrade(cfg, "0002_documents_and_folders")

    conn = sqlite3.connect(db_file)
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.commit()
    conn.close()

    engine = create_engine(db_url, connect_args={"check_same_thread": False}, future=True)

    @event.listens_for(engine, "connect")
    def _fk(dbapi_conn, _record) -> None:
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA foreign_keys = ON;")
        cur.close()

    SessionCls = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    doc_ids: dict[str, str] = {}
    with SessionCls() as db:
        seed_database(db, demo_password=get_settings().demo_password)

    # Insert genuine revision-0002 document rows WITH plaintext extracted_text.
    now = datetime.now(timezone.utc).isoformat()
    conn = sqlite3.connect(db_file)
    conn.execute("PRAGMA foreign_keys = ON;")
    for firm_id, matter_id, source_id, filename in SAMPLE_SOURCES:
        raw_bytes = (SOURCES_DIR / filename).read_bytes()
        validated = validate_upload_bytes(
            raw_bytes,
            filename=filename,
            max_upload_bytes=10 * 1024 * 1024,
        )
        extraction = extract_text_from_bytes(raw_bytes, validated.detected_file_type)
        doc_id = str(uuid.uuid4())
        doc_ids[source_id] = doc_id
        stored = storage.put_bytes(
            raw_bytes,
            document_id=doc_id,
            matter_id=matter_id,
            firm_id=firm_id,
        )
        conn.execute(
            """
            INSERT INTO documents (
                id, firm_id, matter_id, folder_id,
                original_filename, display_name, storage_key,
                declared_mime_type, detected_mime_type, detected_file_type,
                size_bytes, sha256_checksum,
                encryption_algorithm, encryption_key_id, encryption_nonce_b64,
                status, source_id, source_revision, replaces_source_revision, source_relative_path,
                extraction_status, extracted_text, extraction_error,
                uploaded_by, created_at, updated_at
            ) VALUES (?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, 1, NULL, ?, ?, ?, NULL, NULL, ?, ?)
            """,
            (
                doc_id,
                firm_id,
                matter_id,
                validated.normalized_filename,
                validated.normalized_filename,
                stored.storage_key,
                validated.detected_mime_type,
                validated.detected_mime_type,
                validated.detected_file_type,
                stored.size_bytes,
                stored.sha256_checksum,
                stored.algorithm,
                stored.key_id,
                stored.nonce_b64,
                source_id,
                f"sources/{filename}",
                extraction.status,
                extraction.text,
                now,
                now,
            ),
        )
    conn.commit()
    conn.execute("PRAGMA wal_checkpoint(FULL);")
    conn.close()

    # Confirm plaintext canaries REALLY existed in the revision-0002 database before upgrade.
    pre_raw = db_file.read_bytes()
    assert all(c in pre_raw for c in CANARIES), "Expected plaintext canaries in legacy 0002 DB"

    # 2. Upgrade through actual Alembic migration path (0002 -> 0003).
    command.upgrade(cfg, "0003_encrypt_extracted_text")

    # 3. Verify schema has no legacy plaintext column.
    conn = sqlite3.connect(db_file)
    version = conn.execute("SELECT version_num FROM alembic_version").fetchall()
    cols = [r[1] for r in conn.execute("PRAGMA table_info(documents)")]
    conn.close()
    assert version == [("0003_encrypt_extracted_text",)]
    assert "extracted_text" not in cols
    assert "extracted_text_ciphertext_b64" in cols
    assert "extracted_text_nonce_b64" in cols
    assert "extracted_text_key_id" in cols

    # 4. Verify zero plaintext canaries remain in DB, WAL, SHM, or journal files.
    for suffix in ("", "-wal", "-shm", "-journal"):
        artifact = Path(f"{db_file}{suffix}")
        if not artifact.exists():
            continue
        raw = artifact.read_bytes()
        for canary in CANARIES:
            assert canary not in raw, f"Canary leaked in {artifact.name} after upgrade: {canary!r}"

    # 5 & 6. Verify authorized search/preview still work AND unauthorized users stay blocked.
    app = create_app()
    with SessionCls() as db:
        app.dependency_overrides[get_db] = lambda: db
        app.dependency_overrides[get_storage] = lambda: storage
        with TestClient(app) as client:
            attach_csrf_propagation(client)
            # Maya: finds Aravali content & previews PDF; blocked from Malabar.
            login_as(client, "maya@mehtarao.example")
            r_aravali = client.get("/api/v1/search?q=Vindhya Analytics")
            assert r_aravali.status_code == 200
            assert len(r_aravali.json()["results"]) == 1
            assert client.get(f"/api/v1/documents/{doc_ids['SRC-ARAVALI-BRIEF']}/preview").status_code == 200
            assert client.get("/api/v1/search?q=Konkan Industrial Supplies").json()["results"] == []
            client.post("/api/v1/auth/logout")

            # Nisha: finds migrated Hindi content & previews DOCX; blocked from Aravali & Malabar.
            login_as(client, "nisha@mehtarao.example")
            r_hindi = client.get("/api/v1/search?q=ग्राहक के निर्देश")
            assert r_hindi.status_code == 200
            assert len(r_hindi.json()["results"]) == 1
            assert client.get(f"/api/v1/documents/{doc_ids['SRC-CLIENT-NOTE']}/preview").status_code == 200
            assert client.get("/api/v1/search?q=Vindhya Analytics").json()["results"] == []
            assert client.get(f"/api/v1/documents/{doc_ids['SRC-ARAVALI-BRIEF']}/preview").status_code == 404
            client.post("/api/v1/auth/logout")

            # Leena: finds Malabar content; blocked from Sahyadri & Aravali.
            login_as(client, "leena@iyermenon.example")
            r_malabar = client.get("/api/v1/search?q=Konkan Industrial Supplies")
            assert r_malabar.status_code == 200
            assert len(r_malabar.json()["results"]) == 1
            assert client.get("/api/v1/search?q=Vindhya Analytics").json()["results"] == []
            assert client.get("/api/v1/search?q=ग्राहक के निर्देश").json()["results"] == []
        app.dependency_overrides.clear()

    engine.dispose()
