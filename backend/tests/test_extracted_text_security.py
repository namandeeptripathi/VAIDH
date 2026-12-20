"""Security audit tests: encrypted extracted text in SQLite, WAL/SHM, search, and logs."""

from __future__ import annotations

import logging
from pathlib import Path
import secrets

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, select, text
from sqlalchemy.orm import Session, sessionmaker

from app.api.documents import get_storage
from app.config import get_settings
from app.db import Base, get_db
from app.import_sources import import_sources_to_workspace
from app.main import create_app
import app.models  # noqa: F401
from app.models.document import Document
from app.seed import seed_database
from app.services.storage import EncryptedFileStorage, StorageIntegrityError
from tests.conftest import login_as

CANARIES = [
    b"Kaveri Devices Private Limited",
    "ग्राहक के निर्देश".encode("utf-8"),
    b"Vindhya Analytics",
    b"18,75,000",
    b"12,50,000",
    b"Konkan Industrial Supplies",
    b"1,80,000",
]


def _make_wal_db(tmp_path: Path):
    db_file = tmp_path / "wal_audit.db"
    engine = create_engine(
        f"sqlite:///{db_file}",
        connect_args={"check_same_thread": False},
        future=True,
    )

    @event.listens_for(engine, "connect")
    def _pragmas(conn, _record) -> None:
        cur = conn.cursor()
        cur.execute("PRAGMA foreign_keys = ON;")
        cur.execute("PRAGMA journal_mode = WAL;")
        cur.close()

    Base.metadata.create_all(bind=engine)
    SessionCls = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    storage = EncryptedFileStorage(
        root_dir=tmp_path / "wal_store",
        key=secrets.token_bytes(32),
        key_id="wal-audit-key",
    )
    return db_file, engine, SessionCls, storage


def test_extracted_text_not_readable_in_sqlite_or_wal_shm(tmp_path: Path) -> None:
    db_file, engine, SessionCls, storage = _make_wal_db(tmp_path)
    try:
        with SessionCls() as db:
            seed_database(db, demo_password=get_settings().demo_password)
            res = import_sources_to_workspace(db, storage)
            assert res["imported_active"] == 8
            assert res["imported_staged"] == 1

            # Check raw DB + WAL + SHM BEFORE checkpointing.
            for suffix in ("", "-wal", "-shm"):
                p = Path(f"{db_file}{suffix}")
                if not p.exists():
                    continue
                raw = p.read_bytes()
                for canary in CANARIES:
                    assert canary not in raw, f"Plaintext canary leaked in {p.name}: {canary!r}"

            # Checkpoint WAL and check again.
            db.execute(text("PRAGMA wal_checkpoint(TRUNCATE);"))
            db.commit()

        for suffix in ("", "-wal", "-shm"):
            p = Path(f"{db_file}{suffix}")
            if not p.exists():
                continue
            raw = p.read_bytes()
            for canary in CANARIES:
                assert canary not in raw, f"Plaintext canary leaked after checkpoint in {p.name}"
    finally:
        engine.dispose()


def test_authorized_search_works_for_english_and_hindi_and_isolates_snippets(
    client: TestClient,
    db_session: Session,
    test_storage: EncryptedFileStorage,
) -> None:
    import_sources_to_workspace(db_session, test_storage)

    # Maya finds Aravali restricted brief content.
    login_as(client, "maya@mehtarao.example")
    r_aravali = client.get("/api/v1/search?q=Vindhya Analytics")
    assert r_aravali.status_code == 200
    assert len(r_aravali.json()["results"]) == 1
    assert "18,75,000" in (r_aravali.json()["results"][0]["snippet"] or "")
    # Maya cannot find Malabar supplier content.
    assert client.get("/api/v1/search?q=Konkan Industrial Supplies").json()["results"] == []
    client.post("/api/v1/auth/logout")

    # Nisha finds Hindi content in Sahyadri bilingual note, but NOT Aravali or Malabar.
    login_as(client, "nisha@mehtarao.example")
    r_hindi = client.get("/api/v1/search?q=ग्राहक के निर्देश")
    assert r_hindi.status_code == 200
    assert len(r_hindi.json()["results"]) == 1
    assert r_hindi.json()["results"][0]["matter_id"] == "A-ACQ-001"
    assert client.get("/api/v1/search?q=Vindhya Analytics").json()["results"] == []
    assert client.get("/api/v1/search?q=Konkan Industrial Supplies").json()["results"] == []
    client.post("/api/v1/auth/logout")

    # Leena finds Malabar content, but NOT Sahyadri Hindi or Aravali.
    login_as(client, "leena@iyermenon.example")
    r_malabar = client.get("/api/v1/search?q=Konkan Industrial Supplies")
    assert r_malabar.status_code == 200
    assert len(r_malabar.json()["results"]) == 1
    assert r_malabar.json()["results"][0]["matter_id"] == "B-MATTER-001"
    assert client.get("/api/v1/search?q=Vindhya Analytics").json()["results"] == []
    assert client.get("/api/v1/search?q=ग्राहक के निर्देश").json()["results"] == []


def test_wrong_key_and_tampered_extracted_text_fail_safely(
    tmp_path: Path,
    caplog,
) -> None:
    db_file, engine, SessionCls, storage = _make_wal_db(tmp_path)
    wrong_storage = EncryptedFileStorage(
        root_dir=tmp_path / "wrong_store",
        key=secrets.token_bytes(32),
        key_id="wrong-key",
    )
    try:
        with SessionCls() as db:
            seed_database(db, demo_password=get_settings().demo_password)
            import_sources_to_workspace(db, storage)

            aravali = db.scalar(
                select(Document).where(Document.source_id == "SRC-ARAVALI-BRIEF")
            )
            assert aravali is not None
            assert aravali.extracted_text_ciphertext_b64 is not None
            assert aravali.extracted_text_nonce_b64 is not None

            # Wrong key rejected at storage layer.
            try:
                wrong_storage.decrypt_text(
                    aravali.extracted_text_ciphertext_b64,
                    nonce_b64=aravali.extracted_text_nonce_b64,
                    document_id=aravali.id,
                    matter_id=aravali.matter_id,
                    firm_id=aravali.firm_id,
                )
                raise AssertionError("Expected StorageIntegrityError for wrong key")
            except StorageIntegrityError:
                pass

            # Wrong AAD (matter swap) rejected.
            try:
                storage.decrypt_text(
                    aravali.extracted_text_ciphertext_b64,
                    nonce_b64=aravali.extracted_text_nonce_b64,
                    document_id=aravali.id,
                    matter_id="A-ACQ-001",
                    firm_id=aravali.firm_id,
                )
                raise AssertionError("Expected StorageIntegrityError for swapped AAD")
            except StorageIntegrityError:
                pass

            # Search with wrong key fails safely (no crash, no leak, increments unindexed_count).
            app = create_app()
            app.dependency_overrides[get_db] = lambda: db
            app.dependency_overrides[get_storage] = lambda: wrong_storage
            with TestClient(app) as tc:
                caplog.set_level(logging.DEBUG)
                login_as(tc, "maya@mehtarao.example")
                resp = tc.get("/api/v1/search?q=Vindhya Analytics")
                assert resp.status_code == 200
                body = resp.json()
                assert body["results"] == []
                assert body["unindexed_count"] >= 1

                # Verify no plaintext extracted content appears in logs.
                log_text = caplog.text
                for canary in (b"Vindhya Analytics", b"18,75,000", b"Konkan Industrial Supplies"):
                    assert canary.decode("utf-8") not in log_text
            app.dependency_overrides.clear()
    finally:
        engine.dispose()


def test_revocation_prevents_subsequent_extracted_text_decryption(
    client: TestClient,
    db_session: Session,
    test_storage: EncryptedFileStorage,
    caplog,
) -> None:
    import_sources_to_workspace(db_session, test_storage)
    caplog.set_level(logging.DEBUG)

    login_as(client, "nisha@mehtarao.example")
    assert len(client.get("/api/v1/search?q=ग्राहक के निर्देश").json()["results"]) == 1
    client.post("/api/v1/auth/logout")

    # Maya removes Nisha from Sahyadri.
    login_as(client, "maya@mehtarao.example")
    assert client.delete("/api/v1/matters/A-ACQ-001/members/A-EDITOR-2").status_code == 200
    client.post("/api/v1/auth/logout")

    # Nisha can no longer retrieve decrypted content via global or matter search.
    login_as(client, "nisha@mehtarao.example")
    assert client.get("/api/v1/search?q=ग्राहक के निर्देश").json()["results"] == []
    assert client.get("/api/v1/matters/A-ACQ-001/search?q=ग्राहक के निर्देश").status_code == 404

    assert "ग्राहक के निर्देश" not in caplog.text
    assert "Vindhya Analytics" not in caplog.text
    assert "Konkan Industrial Supplies" not in caplog.text
