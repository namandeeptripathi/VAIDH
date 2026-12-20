"""Milestone 3 tests: structured editor, immutable revisions, concurrency, authz, encryption."""

from __future__ import annotations

from pathlib import Path
import sqlite3
import uuid

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.models.document import Document
from app.models.editor import DocumentComment, DocumentReference, DocumentRevision, EditableDocument
from app.services.storage import EncryptedFileStorage, StorageIntegrityError
from app.services.editor import revision_aad
from tests.conftest import login_as

SOURCES_DIR = Path(__file__).resolve().parents[2] / "sample_data" / "sources"
BACKEND_DIR = Path(__file__).resolve().parents[1]

MAYA = "maya@mehtarao.example"
ARJUN = "arjun@mehtarao.example"
NISHA = "nisha@mehtarao.example"
KABIR = "kabir@reviewer.example"
LEENA = "leena@iyermenon.example"

SAHYADRI = "A-ACQ-001"
ARAVALI = "A-RESTRICTED-002"
MALABAR = "B-MATTER-001"


def _upload_sample(client: TestClient, matter_id: str, filename: str) -> dict:
    data = (SOURCES_DIR / filename).read_bytes()
    resp = client.post(
        f"/api/v1/matters/{matter_id}/documents",
        files={"file": (filename, data, "application/octet-stream")},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def test_import_source_edit_preserves_original_and_hindi(
    client: TestClient,
    db_session: Session,
) -> None:
    login_as(client, ARJUN)
    src_agmt = _upload_sample(client, SAHYADRI, "01_acquisition_agreement_v1.docx")
    src_note = _upload_sample(client, SAHYADRI, "03_bilingual_client_note.docx")
    original_sha = src_agmt["sha256_checksum"]

    # Create separate editable copy from the acquisition agreement
    copy_resp = client.post(
        f"/api/v1/documents/{src_agmt['id']}/editable-copy",
        json={"title": "Acquisition Agreement Working Draft"},
    )
    assert copy_resp.status_code == 201, copy_resp.text
    editable = copy_resp.json()
    assert editable["source_document_id"] == src_agmt["id"]
    rev1 = editable["current_revision"]
    assert rev1["revision_number"] == 1
    assert any(b["kind"] == "heading" for b in rev1["content"]["blocks"])

    # Edit a block and save rev 2
    blocks_v2 = list(rev1["content"]["blocks"])
    marker = "UNIQUE_EDIT_MARKER_INR_4000000"
    blocks_v2[4] = {**blocks_v2[4], "text": f"Effective date updated: {marker}."}
    save_resp = client.post(
        f"/api/v1/editable-documents/{editable['id']}/revisions",
        json={
            "base_revision_id": rev1["id"],
            "content": {"blocks": blocks_v2},
            "change_summary": "Updated effective date wording",
            "idempotency_key": str(uuid.uuid4()),
        },
    )
    assert save_resp.status_code == 201, save_resp.text
    rev2 = save_resp.json()["revision"]
    assert rev2["revision_number"] == 2
    assert rev2["parent_revision_id"] == rev1["id"]

    # Earlier revision 1 remains immutable and intact
    r1_again = client.get(f"/api/v1/editable-documents/{editable['id']}/revisions/{rev1['id']}")
    assert r1_again.status_code == 200
    assert marker not in str(r1_again.json()["content"])
    assert r1_again.json()["is_current"] is False

    # Original uploaded source file is completely unchanged (and preview/search still work)
    db_doc = db_session.get(Document, src_agmt["id"])
    assert db_doc is not None
    assert db_doc.sha256_checksum == original_sha
    prev = client.get(f"/api/v1/documents/{src_agmt['id']}/preview")
    assert prev.status_code == 200
    assert marker not in prev.text
    search = client.get(f"/api/v1/matters/{SAHYADRI}/search?q=15%20June%202027")
    assert search.status_code == 200
    assert any(h["document_id"] == src_agmt["id"] for h in search.json()["results"])

    # Bilingual Hindi note round-trips through editable copy preserving lists & Devanagari
    note_copy = client.post(f"/api/v1/documents/{src_note['id']}/editable-copy", json={})
    assert note_copy.status_code == 201
    note_blocks = note_copy.json()["current_revision"]["content"]["blocks"]
    assert any(b["kind"] == "bullet_item" for b in note_blocks)
    assert any(b["kind"] == "numbered_item" for b in note_blocks)
    assert any("सूचना की अवधि अभी तय नहीं हुई है।" in b["text"] for b in note_blocks)


def test_optimistic_concurrency_and_idempotent_retry(client: TestClient) -> None:
    login_as(client, ARJUN)
    created = client.post(
        f"/api/v1/matters/{SAHYADRI}/editable-documents",
        json={"title": "Concurrency Check Draft"},
    )
    assert created.status_code == 201
    doc_id = created.json()["id"]
    rev1_id = created.json()["current_revision"]["id"]
    base_blocks = created.json()["current_revision"]["content"]["blocks"]

    # Arjun saves rev2 with an idempotency key
    idem_key = str(uuid.uuid4())
    arjun_blocks = [
        {**base_blocks[0]},
        {**base_blocks[1], "text": "Arjun clause text — confidential"},
    ]
    save_payload = {
        "base_revision_id": rev1_id,
        "content": {"blocks": arjun_blocks},
        "change_summary": "Arjun update",
        "idempotency_key": idem_key,
    }
    first = client.post(f"/api/v1/editable-documents/{doc_id}/revisions", json=save_payload)
    assert first.status_code == 201
    assert first.json()["replayed"] is False
    rev2_id = first.json()["revision"]["id"]

    # Retrying the exact same save returns existing rev2 without creating a duplicate
    retry = client.post(f"/api/v1/editable-documents/{doc_id}/revisions", json=save_payload)
    assert retry.status_code == 200
    assert retry.json()["replayed"] is True
    assert retry.json()["revision"]["id"] == rev2_id

    # Reusing the same idempotency key with DIFFERENT content is rejected
    mismatch = client.post(
        f"/api/v1/editable-documents/{doc_id}/revisions",
        json={
            **save_payload,
            "content": {"blocks": [base_blocks[0], {**base_blocks[1], "text": "Tampered"}]},
        },
    )
    assert mismatch.status_code == 409
    assert mismatch.json()["error"]["code"] == "idempotency_key_mismatch"

    # Nisha (another user) tries to save from the stale base revision rev1_id
    login_as(client, NISHA)
    nisha_blocks = [
        {**base_blocks[0]},
        {**base_blocks[1], "text": "Nisha competing clause text"},
    ]
    stale = client.post(
        f"/api/v1/editable-documents/{doc_id}/revisions",
        json={
            "base_revision_id": rev1_id,
            "content": {"blocks": nisha_blocks},
            "change_summary": "Nisha update from stale base",
            "idempotency_key": str(uuid.uuid4()),
        },
    )
    assert stale.status_code == 409
    err = stale.json()["error"]
    assert err["code"] == "revision_conflict"
    assert err["conflict"]["current_revision_id"] == rev2_id
    assert err["conflict"]["current_revision_number"] == 2
    assert err["conflict"]["current_author_name"] == "Arjun Rao"
    # Must NOT leak confidential document content in conflict response
    assert "Arjun clause text" not in stale.text

    # Only 2 revisions exist (rev1 + rev2)
    revs = client.get(f"/api/v1/editable-documents/{doc_id}/revisions").json()
    assert [r["revision_number"] for r in revs] == [2, 1]


def test_authorization_and_cross_firm_isolation(client: TestClient) -> None:
    login_as(client, MAYA)
    aravali_src = _upload_sample(client, ARAVALI, "08_aravali_restricted_dispute.pdf")
    sahyadri_doc = client.post(
        f"/api/v1/matters/{SAHYADRI}/editable-documents",
        json={"title": "Sahyadri Shared Draft"},
    ).json()
    aravali_doc = client.post(
        f"/api/v1/matters/{ARAVALI}/editable-documents",
        json={"title": "Aravali Restricted Draft"},
    ).json()

    doc_id = sahyadri_doc["id"]
    rev1_id = sahyadri_doc["current_revision"]["id"]
    blocks = sahyadri_doc["current_revision"]["content"]["blocks"]

    # Invited reviewer (Kabir) can READ & COMMENT on Sahyadri, but CANNOT EDIT
    login_as(client, KABIR)
    assert client.get(f"/api/v1/editable-documents/{doc_id}").status_code == 200
    assert client.get(f"/api/v1/editable-documents/{doc_id}/revisions").status_code == 200
    denied_edit = client.post(
        f"/api/v1/editable-documents/{doc_id}/revisions",
        json={"base_revision_id": rev1_id, "content": {"blocks": blocks}, "change_summary": "No"},
    )
    assert denied_edit.status_code == 403

    # Kabir can post a comment
    comment_resp = client.post(
        f"/api/v1/editable-documents/{doc_id}/comments",
        json={"revision_id": rev1_id, "block_id": blocks[0]["block_id"], "body": "Please clarify."},
    )
    assert comment_resp.status_code == 201
    comment_id = comment_resp.json()["id"]

    # Same-firm unassigned user (Nisha) cannot access Aravali draft or revisions (404 non-leaking)
    login_as(client, NISHA)
    assert client.get(f"/api/v1/editable-documents/{aravali_doc['id']}").status_code == 404
    assert client.get(f"/api/v1/editable-documents/{aravali_doc['id']}/revisions").status_code == 404

    # Cross-matter source reference linking is blocked (404)
    cross_ref = client.post(
        f"/api/v1/editable-documents/{doc_id}/references",
        json={
            "revision_id": rev1_id,
            "source_document_id": aravali_src["id"],
            "source_location": "Page 1",
        },
    )
    assert cross_ref.status_code == 404

    # Cross-firm user (Leena from Firm B) cannot read, edit, list revisions, or touch comments
    login_as(client, LEENA)
    assert client.get(f"/api/v1/editable-documents/{doc_id}").status_code == 404
    assert client.get(f"/api/v1/editable-documents/{doc_id}/revisions").status_code == 404
    assert (
        client.get(f"/api/v1/editable-documents/{doc_id}/revisions/{rev1_id}").status_code == 404
    )
    assert client.get(f"/api/v1/editable-documents/{doc_id}/comments").status_code == 404
    assert client.patch(f"/api/v1/comments/{comment_id}/resolve").status_code == 404
    assert client.get(f"/api/v1/editable-documents/{doc_id}/references").status_code == 404


def test_encryption_at_rest_and_aad_integrity(
    client: TestClient,
    db_session: Session,
    test_storage: EncryptedFileStorage,
) -> None:
    login_as(client, ARJUN)
    src = _upload_sample(client, SAHYADRI, "02_commercial_terms.pdf")
    secret_body = "ULTRA_SECRET_CLAUSE_TERM_998877"
    secret_comment = "ULTRA_SECRET_COMMENT_665544"
    secret_note = "ULTRA_SECRET_REF_NOTE_332211"

    created = client.post(
        f"/api/v1/matters/{SAHYADRI}/editable-documents",
        json={
            "title": "Confidential Encryption Check",
            "content": {
                "blocks": [
                    {"block_id": "blk_1", "kind": "heading", "level": 1, "text": "Heading"},
                    {"block_id": "blk_2", "kind": "paragraph", "text": secret_body},
                ]
            },
        },
    ).json()
    doc_id = created["id"]
    rev1_id = created["current_revision"]["id"]

    comment = client.post(
        f"/api/v1/editable-documents/{doc_id}/comments",
        json={"revision_id": rev1_id, "block_id": "blk_2", "body": secret_comment},
    ).json()
    ref = client.post(
        f"/api/v1/editable-documents/{doc_id}/references",
        json={
            "revision_id": rev1_id,
            "block_id": "blk_2",
            "source_document_id": src["id"],
            "source_location": "Page 1",
            "note": secret_note,
        },
    ).json()

    # Raw SQLite tables must NOT contain any plaintext legal content, comment, or ref note
    rev_row = db_session.execute(
        text("SELECT content_ciphertext_b64, metadata_json FROM document_revisions WHERE id = :id"),
        {"id": rev1_id},
    ).one()
    assert secret_body not in rev_row.content_ciphertext_b64
    assert secret_body not in rev_row.metadata_json

    c_row = db_session.execute(
        text("SELECT body_ciphertext_b64 FROM document_comments WHERE id = :id"),
        {"id": comment["id"]},
    ).one()
    assert secret_comment not in c_row.body_ciphertext_b64

    r_row = db_session.execute(
        text("SELECT note_ciphertext_b64 FROM document_references WHERE id = :id"),
        {"id": ref["id"]},
    ).one()
    assert secret_note not in r_row.note_ciphertext_b64

    # ORM update on DocumentRevision is blocked
    rev_obj = db_session.get(DocumentRevision, rev1_id)
    assert rev_obj is not None
    rev_obj.change_summary = "mutated"
    with pytest.raises(ValueError, match="immutable"):
        db_session.flush()
    db_session.rollback()

    # Wrong AAD fails AES-256-GCM authenticated decryption
    rev_obj = db_session.get(DocumentRevision, rev1_id)
    assert rev_obj is not None
    with pytest.raises(StorageIntegrityError):
        test_storage.decrypt_scoped_text(
            rev_obj.content_ciphertext_b64,
            nonce_b64=rev_obj.content_nonce_b64,
            aad=revision_aad(rev_obj.id, rev_obj.editable_document_id, MALABAR, "FIRM-B"),
        )


def test_comments_anchor_removal_and_references_lifecycle(client: TestClient) -> None:
    login_as(client, ARJUN)
    src = _upload_sample(client, SAHYADRI, "02_commercial_terms.pdf")
    created = client.post(
        f"/api/v1/matters/{SAHYADRI}/editable-documents",
        json={
            "title": "Comments & Refs Draft",
            "content": {
                "blocks": [
                    {"block_id": "blk_h", "kind": "heading", "level": 1, "text": "Title"},
                    {"block_id": "blk_del", "kind": "paragraph", "text": "To be removed"},
                ]
            },
        },
    ).json()
    doc_id = created["id"]
    rev1_id = created["current_revision"]["id"]

    c = client.post(
        f"/api/v1/editable-documents/{doc_id}/comments",
        json={"revision_id": rev1_id, "block_id": "blk_del", "body": "Check this clause"},
    ).json()
    assert c["anchor_present_in_current"] is True
    assert c["status"] == "open"

    # Resolve & reopen
    resolved = client.patch(f"/api/v1/comments/{c['id']}/resolve").json()
    assert resolved["status"] == "resolved"
    reopened = client.patch(f"/api/v1/comments/{c['id']}/reopen").json()
    assert reopened["status"] == "open"

    # Delete the commented block in rev2 -> comment stays, marked anchor_present_in_current=False
    save = client.post(
        f"/api/v1/editable-documents/{doc_id}/revisions",
        json={
            "base_revision_id": rev1_id,
            "content": {
                "blocks": [{"block_id": "blk_h", "kind": "heading", "level": 1, "text": "Title"}]
            },
            "change_summary": "Removed second block",
        },
    )
    assert save.status_code == 201
    comments_after = client.get(f"/api/v1/editable-documents/{doc_id}/comments").json()
    assert len(comments_after) == 1
    assert comments_after[0]["anchor_present_in_current"] is False

    # Reference create / list / delete
    ref = client.post(
        f"/api/v1/editable-documents/{doc_id}/references",
        json={
            "revision_id": rev1_id,
            "block_id": "blk_h",
            "source_document_id": src["id"],
            "source_location": "Proposed liability cap",
            "note": "Cross-check INR 5,000,000",
        },
    )
    assert ref.status_code == 201
    ref_id = ref.json()["id"]
    listed = client.get(f"/api/v1/editable-documents/{doc_id}/references").json()
    assert len(listed) == 1
    assert listed[0]["note"] == "Cross-check INR 5,000,000"
    assert client.delete(f"/api/v1/references/{ref_id}").status_code == 200
    assert client.get(f"/api/v1/editable-documents/{doc_id}/references").json() == []


def test_alembic_0004_upgrade_and_immutability_trigger(tmp_path: Path, monkeypatch) -> None:
    db_file = tmp_path / "mig_test.db"
    url = f"sqlite:///{db_file}"
    monkeypatch.setenv("VAIDH_DATABASE_URL", url)
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", url)

    command.upgrade(cfg, "0003_encrypt_extracted_text")
    command.upgrade(cfg, "0004_editor_and_revisions")

    conn = sqlite3.connect(str(db_file))
    try:
        triggers = [
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name='document_revisions'"
            ).fetchall()
        ]
        assert "trg_document_revisions_immutable" in triggers
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        assert {
            "editable_documents",
            "document_revisions",
            "document_comments",
            "document_references",
        }.issubset(tables)
    finally:
        conn.close()
