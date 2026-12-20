"""Document-level security tests using the ACTUAL imported assignment documents."""

import hashlib
import io
from unittest.mock import patch

import docx
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.import_sources import import_sources_to_workspace
from app.models.document import Document
from app.services.storage import EncryptedFileStorage, StorageError
from tests.conftest import login_as


def _import_all(db_session: Session, test_storage: EncryptedFileStorage) -> dict[str, Document]:
    import_sources_to_workspace(db_session, test_storage)
    docs = db_session.scalars(select(Document)).all()
    return {f"{d.source_id}:v{d.source_revision}": d for d in docs}


def test_allowed_and_blocked_document_access_by_id_preview_download_and_search(
    client: TestClient,
    db_session: Session,
    test_storage: EncryptedFileStorage,
) -> None:
    by_key = _import_all(db_session, test_storage)
    sahyadri_v1 = by_key["SRC-AGREEMENT:v1"]
    sahyadri_note = by_key["SRC-CLIENT-NOTE:v1"]
    aravali_brief = by_key["SRC-ARAVALI-BRIEF:v1"]
    malabar_doc = by_key["SRC-MALABAR-AGREEMENT:v1"]

    # 1. Maya reads Aravali brief (PDF preview + download checksum match).
    login_as(client, "maya@mehtarao.example")
    assert client.get(f"/api/v1/documents/{aravali_brief.id}").status_code == 200
    aravali_preview = client.get(f"/api/v1/documents/{aravali_brief.id}/preview")
    assert aravali_preview.status_code == 200
    assert aravali_preview.headers["content-type"].startswith("application/pdf")
    aravali_dl = client.get(f"/api/v1/documents/{aravali_brief.id}/download")
    assert aravali_dl.status_code == 200
    assert hashlib.sha256(aravali_dl.content).hexdigest() == aravali_brief.sha256_checksum
    # Maya cannot access Malabar.
    assert client.get(f"/api/v1/documents/{malabar_doc.id}").status_code == 404
    assert client.get(f"/api/v1/documents/{malabar_doc.id}/preview").status_code == 404
    assert client.get(f"/api/v1/documents/{malabar_doc.id}/download").status_code == 404
    assert client.get("/api/v1/search?q=Malabar").json()["results"] == []
    client.post("/api/v1/auth/logout")

    # 2. Leena reads Malabar agreement (DOCX safe structured preview + download), blocked from Sahyadri & Aravali.
    login_as(client, "leena@iyermenon.example")
    malabar_preview = client.get(f"/api/v1/documents/{malabar_doc.id}/preview")
    assert malabar_preview.status_code == 200
    assert len(malabar_preview.json()["blocks"]) > 0
    malabar_dl = client.get(f"/api/v1/documents/{malabar_doc.id}/download")
    assert malabar_dl.status_code == 200
    assert hashlib.sha256(malabar_dl.content).hexdigest() == malabar_doc.sha256_checksum
    for blocked in (sahyadri_v1, sahyadri_note, aravali_brief):
        assert client.get(f"/api/v1/documents/{blocked.id}").status_code == 404
        assert client.get(f"/api/v1/documents/{blocked.id}/preview").status_code == 404
        assert client.get(f"/api/v1/documents/{blocked.id}/download").status_code == 404
    assert client.get("/api/v1/search?q=Sahyadri").json()["results"] == []
    assert client.get("/api/v1/search?q=Aravali").json()["results"] == []
    client.post("/api/v1/auth/logout")

    # 3. Nisha reads Sahyadri (including bilingual DOCX preview), blocked from Aravali & Malabar.
    login_as(client, "nisha@mehtarao.example")
    assert client.get(f"/api/v1/documents/{sahyadri_v1.id}").status_code == 200
    note_preview = client.get(f"/api/v1/documents/{sahyadri_note.id}/preview")
    assert note_preview.status_code == 200
    assert note_preview.json()["detected_file_type"] == "docx"
    for blocked in (aravali_brief, malabar_doc):
        r = client.get(f"/api/v1/documents/{blocked.id}")
        assert r.status_code == 404
        assert "Aravali" not in r.text and "Malabar" not in r.text
        assert client.get(f"/api/v1/documents/{blocked.id}/preview").status_code == 404
        assert client.get(f"/api/v1/documents/{blocked.id}/download").status_code == 404
    assert client.get("/api/v1/search?q=Aravali").json()["results"] == []
    assert client.get("/api/v1/search?q=Malabar").json()["results"] == []
    client.post("/api/v1/auth/logout")

    # 4. Kabir (invited_reviewer) can read/preview/download/search Sahyadri, cannot upload/mutate or access Aravali/Malabar.
    login_as(client, "kabir@reviewer.example")
    assert client.get(f"/api/v1/documents/{sahyadri_v1.id}/preview").status_code == 200
    assert client.get("/api/v1/matters/A-ACQ-001/search?q=liability").status_code == 200
    assert (
        client.post("/api/v1/matters/A-ACQ-001/folders", json={"name": "Nope"}).status_code == 403
    )
    assert (
        client.patch(f"/api/v1/documents/{sahyadri_v1.id}/rename", json={"display_name": "hack.docx"}).status_code
        == 403
    )
    assert client.get(f"/api/v1/documents/{aravali_brief.id}").status_code == 404
    assert client.get(f"/api/v1/documents/{malabar_doc.id}").status_code == 404


def test_revoked_access_blocks_previously_known_document_urls(
    client: TestClient,
    db_session: Session,
    test_storage: EncryptedFileStorage,
) -> None:
    by_key = _import_all(db_session, test_storage)
    sahyadri_v1 = by_key["SRC-AGREEMENT:v1"]

    # Nisha reads document before revocation.
    login_as(client, "nisha@mehtarao.example")
    assert client.get(f"/api/v1/documents/{sahyadri_v1.id}/preview").status_code == 200
    client.post("/api/v1/auth/logout")

    # Maya revokes Nisha's access to A-ACQ-001.
    login_as(client, "maya@mehtarao.example")
    assert client.delete("/api/v1/matters/A-ACQ-001/members/A-EDITOR-2").status_code == 200
    client.post("/api/v1/auth/logout")

    # Nisha's subsequent reads/preview/download/search are immediately blocked.
    login_as(client, "nisha@mehtarao.example")
    assert client.get(f"/api/v1/documents/{sahyadri_v1.id}").status_code == 404
    assert client.get(f"/api/v1/documents/{sahyadri_v1.id}/preview").status_code == 404
    assert client.get(f"/api/v1/documents/{sahyadri_v1.id}/download").status_code == 404
    assert client.get("/api/v1/search?q=Sahyadri").json()["results"] == []


def test_upload_cleans_up_blob_when_extracted_text_encryption_fails(
    client: TestClient,
    db_session: Session,
    test_storage: EncryptedFileStorage,
) -> None:
    login_as(client, "maya@mehtarao.example")

    buf = io.BytesIO()
    document = docx.Document()
    document.add_paragraph("Confidential clause that must never be stored in plaintext.")
    document.save(buf)
    docx_bytes = buf.getvalue()

    existing_blobs = set(test_storage.root_dir.glob("*.enc"))
    with patch.object(
        test_storage,
        "encrypt_text",
        side_effect=StorageError("simulated encryption failure"),
    ):
        resp = client.post(
            "/api/v1/matters/A-ACQ-001/documents",
            files={
                "file": (
                    "orphan_check.docx",
                    docx_bytes,
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                )
            },
        )

    assert resp.status_code == 500
    assert "Confidential clause" not in resp.text
    assert set(test_storage.root_dir.glob("*.enc")) == existing_blobs
    assert db_session.scalars(select(Document)).all() == []


def _make_docx_bytes(text: str = "Upload cleanup safety test text.") -> bytes:
    buf = io.BytesIO()
    document = docx.Document()
    document.add_paragraph(text)
    document.save(buf)
    return buf.getvalue()


def test_upload_definite_rollback_deletes_blob_and_preserves_original_error(
    client: TestClient,
    db_session: Session,
    test_storage: EncryptedFileStorage,
) -> None:
    login_as(client, "maya@mehtarao.example")
    existing_blobs = set(test_storage.root_dir.glob("*.enc"))

    with patch.object(db_session, "commit", side_effect=RuntimeError("db commit failed")):
        with pytest.raises(RuntimeError, match="db commit failed"):
            client.post(
                "/api/v1/matters/A-ACQ-001/documents",
                files={
                    "file": (
                        "rollback_check.docx",
                        _make_docx_bytes(),
                        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    )
                },
            )
    assert set(test_storage.root_dir.glob("*.enc")) == existing_blobs
    assert db_session.scalars(select(Document)).all() == []


def test_upload_ambiguous_commit_preserves_blob_when_probe_fails(
    client: TestClient,
    db_session: Session,
    test_storage: EncryptedFileStorage,
) -> None:
    login_as(client, "maya@mehtarao.example")
    existing_blobs = set(test_storage.root_dir.glob("*.enc"))
    orig_get = db_session.get

    def _fail_only_document_probe(entity, ident, *args, **kwargs):
        if entity is Document:
            raise RuntimeError("probe unavailable")
        return orig_get(entity, ident, *args, **kwargs)

    with (
        patch.object(db_session, "commit", side_effect=RuntimeError("connection lost during commit")),
        patch.object(db_session, "get", side_effect=_fail_only_document_probe),
    ):
        with pytest.raises(RuntimeError, match="connection lost during commit"):
            client.post(
                "/api/v1/matters/A-ACQ-001/documents",
                files={
                    "file": (
                        "ambiguous_commit.docx",
                        _make_docx_bytes(),
                        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    )
                },
            )

    # Blob MUST be preserved when commit outcome cannot be disproved.
    new_blobs = set(test_storage.root_dir.glob("*.enc")) - existing_blobs
    assert len(new_blobs) == 1


def test_upload_post_commit_refresh_failure_preserves_blob(
    client: TestClient,
    db_session: Session,
    test_storage: EncryptedFileStorage,
) -> None:
    login_as(client, "maya@mehtarao.example")
    existing_blobs = set(test_storage.root_dir.glob("*.enc"))

    with patch.object(db_session, "refresh", side_effect=RuntimeError("post-commit refresh failed")):
        with pytest.raises(RuntimeError, match="post-commit refresh failed"):
            client.post(
                "/api/v1/matters/A-ACQ-001/documents",
                files={
                    "file": (
                        "post_commit.docx",
                        _make_docx_bytes(),
                        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    )
                },
            )

    docs = db_session.scalars(select(Document)).all()
    assert len(docs) == 1
    assert (test_storage.root_dir / docs[0].storage_key).is_file()
    assert len(set(test_storage.root_dir.glob("*.enc")) - existing_blobs) == 1


def test_backup_exclusive_lock_is_blocked_during_upload_cleanup(
    client: TestClient,
    test_storage: EncryptedFileStorage,
) -> None:
    from app.services.storage import StorageBusyError, blob_mutation_lock

    login_as(client, "maya@mehtarao.example")
    observed_blocked: list[bool] = []
    orig_delete = test_storage.delete

    def _delete_checking_lock(storage_key: str) -> None:
        try:
            with blob_mutation_lock(test_storage.root_dir, exclusive=True, timeout_seconds=0.05):
                observed_blocked.append(False)
        except StorageBusyError:
            observed_blocked.append(True)
        orig_delete(storage_key)

    with (
        patch.object(test_storage, "encrypt_text", side_effect=StorageError("simulated encrypt failure")),
        patch.object(test_storage, "delete", side_effect=_delete_checking_lock),
    ):
        resp = client.post(
            "/api/v1/matters/A-ACQ-001/documents",
            files={
                "file": (
                    "lock_during_cleanup.docx",
                    _make_docx_bytes(),
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                )
            },
        )

    assert resp.status_code == 500
    assert observed_blocked == [True]
