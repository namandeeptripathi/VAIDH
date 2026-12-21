"""Milestone 7 Phase 7.3 regression tests (M-1, M-5, L-5, L-6, L-7)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import io
import zipfile

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.documents import _content_disposition_header, get_storage
from app.config import get_settings
from app.db import get_db
from app.main import create_app
from app.models.audit import AuditEvent
from app.models.editor import EditableDocument
from app.models.identity import UserSession
from app.models.matter import MatterMembership
from app.realtime.hub import get_realtime_hub
from app.services.storage import EncryptedFileStorage
from app.services.validation import FileValidationError, validate_upload_bytes
from tests.conftest import attach_csrf_propagation, login_as

ORIGIN = "http://localhost:3000"


def _make_client(db_session: Session, test_storage: EncryptedFileStorage) -> TestClient:
    app = create_app()

    def _override_get_db():
        yield db_session

    def _override_get_storage():
        return test_storage

    app.dependency_overrides[get_db] = _override_get_db
    app.dependency_overrides[get_storage] = _override_get_storage
    return attach_csrf_propagation(TestClient(app))


def _create_doc(client: TestClient) -> dict:
    resp = client.post(
        "/api/v1/matters/A-ACQ-001/editable-documents",
        json={"title": "M7 P3 Sync Doc", "change_summary": "Initial"},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def _make_minimal_pdf() -> bytes:
    from pypdf import PdfWriter

    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def test_m1_all_comment_reference_and_review_events_bump_sync_seq_and_stay_metadata_only(
    client: TestClient,
    db_session: Session,
) -> None:
    get_realtime_hub().reset()
    login_as(client, "maya@mehtarao.example")
    doc = _create_doc(client)
    doc_id = doc["id"]
    rev1_id = doc["current_revision"]["id"]

    # Upload a PDF source document for reference linking.
    up = client.post(
        "/api/v1/matters/A-ACQ-001/documents",
        files={"file": ("source.pdf", _make_minimal_pdf(), "application/pdf")},
    )
    assert up.status_code == 201, up.text
    source_doc_id = up.json()["id"]

    with client.websocket_connect(
        f"/api/v1/ws/editable-documents/{doc_id}", headers={"Origin": ORIGIN}
    ) as ws:
        snap = ws.receive_json()
        assert snap["type"] == "presence_snapshot"
        last_seq = snap["seq"]

        def next_seq_event(expected_type: str, forbidden: str) -> dict:
            nonlocal last_seq
            msg = ws.receive_json()
            assert msg["type"] == expected_type, msg
            assert isinstance(msg["seq"], int)
            assert msg["seq"] == last_seq + 1
            assert forbidden not in str(msg)
            last_seq = msg["seq"]
            return msg

        # Comment create, resolve, reopen
        c = client.post(
            f"/api/v1/editable-documents/{doc_id}/comments",
            json={"revision_id": rev1_id, "block_id": None, "body": "SECRET_COMMENT_XYZ"},
        )
        assert c.status_code == 201, c.text
        next_seq_event("comment_updated", "SECRET_COMMENT_XYZ")

        assert client.patch(f"/api/v1/comments/{c.json()['id']}/resolve").status_code == 200
        next_seq_event("comment_updated", "SECRET_COMMENT_XYZ")

        assert client.patch(f"/api/v1/comments/{c.json()['id']}/reopen").status_code == 200
        next_seq_event("comment_updated", "SECRET_COMMENT_XYZ")

        # Reference create, delete
        ref = client.post(
            f"/api/v1/editable-documents/{doc_id}/references",
            json={
                "revision_id": rev1_id,
                "block_id": None,
                "source_document_id": source_doc_id,
                "source_location": "Page 1",
                "note": "SECRET_REF_NOTE_XYZ",
            },
        )
        assert ref.status_code == 201, ref.text
        next_seq_event("reference_updated", "SECRET_REF_NOTE_XYZ")

        assert client.delete(f"/api/v1/references/{ref.json()['id']}").status_code == 200
        next_seq_event("reference_updated", "SECRET_REF_NOTE_XYZ")

        # Branch + review create (draft), submit, comment, decision
        b = client.post(
            f"/api/v1/editable-documents/{doc_id}/branches",
            json={"name": "p3-rev-branch", "base_revision_id": rev1_id},
        )
        assert b.status_code == 201, b.text
        next_seq_event("branch_created", "SECRET")

        r = client.post(
            f"/api/v1/editable-documents/{doc_id}/reviews",
            json={
                "source_branch_id": b.json()["id"],
                "summary": "Review P3",
                "submit_immediately": False,
            },
        )
        assert r.status_code == 201, r.text
        review_id = r.json()["id"]
        next_seq_event("review_updated", "SECRET")

        sub = client.post(f"/api/v1/reviews/{review_id}/submit")
        assert sub.status_code == 200, sub.text
        next_seq_event("review_updated", "SECRET")

        rc = client.post(
            f"/api/v1/reviews/{review_id}/comments",
            json={"body": "SECRET_REVIEW_COMMENT_XYZ"},
        )
        assert rc.status_code == 201, rc.text
        next_seq_event("review_updated", "SECRET_REVIEW_COMMENT_XYZ")

        dec = client.post(
            f"/api/v1/reviews/{review_id}/decision",
            json={
                "decision": "changes_requested",
                "note": "SECRET_DECISION_NOTE_XYZ",
                "expected_source_revision_id": rev1_id,
                "expected_target_revision_id": rev1_id,
                "idempotency_key": "p3-dec-1",
            },
        )
        assert dec.status_code == 201, dec.text
        next_seq_event("review_updated", "SECRET_DECISION_NOTE_XYZ")

    db_doc = db_session.get(EditableDocument, doc_id)
    assert db_doc is not None and db_doc.sync_seq == last_seq


def test_m5_presence_blocks_expired_session_and_filters_revoked_recipients(
    db_session: Session,
    test_storage: EncryptedFileStorage,
) -> None:
    get_realtime_hub().reset()
    with (
        _make_client(db_session, test_storage) as partner_client,
        _make_client(db_session, test_storage) as editor_client,
    ):
        login_as(partner_client, "maya@mehtarao.example")
        login_as(editor_client, "arjun@mehtarao.example")
        doc = _create_doc(partner_client)
        doc_id = doc["id"]

        with (
            partner_client.websocket_connect(
                f"/api/v1/ws/editable-documents/{doc_id}", headers={"Origin": ORIGIN}
            ) as partner_ws,
            editor_client.websocket_connect(
                f"/api/v1/ws/editable-documents/{doc_id}", headers={"Origin": ORIGIN}
            ) as editor_ws,
        ):
            assert partner_ws.receive_json()["type"] == "presence_snapshot"
            assert editor_ws.receive_json()["type"] == "presence_snapshot"
            # Consume partner's presence_updated from editor joining.
            assert partner_ws.receive_json()["type"] == "presence_updated"

            # Revoke editor in DB directly (bypassing REST disconnect).
            mm = db_session.scalar(
                select(MatterMembership).where(
                    MatterMembership.matter_id == "A-ACQ-001",
                    MatterMembership.user_id == "A-EDITOR-1",
                )
            )
            assert mm is not None
            mm.status = "revoked"
            db_session.commit()

            # Partner updates presence -> revoked editor must receive access_revoked, not presence_updated.
            partner_ws.send_json({"type": "presence_update", "state": "editing"})
            assert partner_ws.receive_json()["type"] == "presence_updated"
            revoked_msg = editor_ws.receive_json()
            assert revoked_msg["type"] == "access_revoked"

    # Expired session sending presence_update must also receive access_revoked.
    get_realtime_hub().reset()
    with _make_client(db_session, test_storage) as partner_client:
        login_as(partner_client, "maya@mehtarao.example")
        doc = _create_doc(partner_client)
        doc_id = doc["id"]
        with partner_client.websocket_connect(
            f"/api/v1/ws/editable-documents/{doc_id}", headers={"Origin": ORIGIN}
        ) as ws:
            assert ws.receive_json()["type"] == "presence_snapshot"
            sess = db_session.scalars(
                select(UserSession).where(UserSession.user_id == "A-PARTNER")
            ).all()[-1]
            sess.expires_at = datetime.now(timezone.utc) - timedelta(minutes=5)
            db_session.commit()

            ws.send_json({"type": "presence_update", "state": "editing"})
            assert ws.receive_json()["type"] == "access_revoked"


def test_l5_invitation_acceptance_is_single_use_and_atomic(
    db_session: Session,
    test_storage: EncryptedFileStorage,
) -> None:
    with (
        _make_client(db_session, test_storage) as partner_client,
        _make_client(db_session, test_storage) as editor_client,
    ):
        login_as(partner_client, "maya@mehtarao.example")
        login_as(editor_client, "nisha@mehtarao.example")

        inv = partner_client.post(
            "/api/v1/matters/A-RESTRICTED-002/invitations",
            json={"invited_email": "nisha@mehtarao.example", "role": "editor"},
        )
        assert inv.status_code == 201, inv.text
        token = inv.json()["token"]

        first = editor_client.post("/api/v1/invitations/accept", json={"token": token})
        assert first.status_code == 200, first.text

        second = editor_client.post("/api/v1/invitations/accept", json={"token": token})
        assert second.status_code == 409


def test_l6_docx_zip_bomb_content_disposition_and_preview_audit(
    client: TestClient,
    db_session: Session,
) -> None:
    # 1. Compression ratio bomb (>100x over >1 MiB uncompressed) rejected.
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr("word/document.xml", "A" * (2 * 1024 * 1024))
    bomb_bytes = buf.getvalue()
    try:
        validate_upload_bytes(bomb_bytes, filename="bomb.docx", max_upload_bytes=10 * 1024 * 1024)
        raise AssertionError("Expected compression ratio bomb rejection")
    except FileValidationError as exc:
        assert "compression ratio" in str(exc).lower()

    # 2. Content-Disposition strips CR/LF/quotes and adds RFC 5987 filename* for Unicode.
    safe_ascii = _content_disposition_header("attachment", 'bad\r\n"name\\file.pdf')
    assert "\r" not in safe_ascii and "\n" not in safe_ascii and "\\" not in safe_ascii
    assert safe_ascii == 'attachment; filename="badnamefile.pdf"'

    safe_unicode = _content_disposition_header("inline", "संविदा_2026.pdf")
    assert "filename*=UTF-8''" in safe_unicode
    assert "%E0%A4%B8" in safe_unicode

    # 3. Preview emits metadata-only document.previewed audit event.
    login_as(client, "maya@mehtarao.example")
    up = client.post(
        "/api/v1/matters/A-ACQ-001/documents",
        files={"file": ("audit_preview.pdf", _make_minimal_pdf(), "application/pdf")},
    )
    assert up.status_code == 201, up.text
    doc_id = up.json()["id"]
    prev = client.get(f"/api/v1/documents/{doc_id}/preview")
    assert prev.status_code == 200
    assert prev.headers.get("cache-control") == "no-store"
    audit = db_session.scalar(
        select(AuditEvent).where(
            AuditEvent.action == "document.previewed",
            AuditEvent.target_id == doc_id,
        )
    )
    assert audit is not None and audit.outcome == "succeeded"


def test_l7_validation_http_and_unhandled_error_responses(client: TestClient) -> None:
    login_as(client, "maya@mehtarao.example")

    r_404 = client.get("/api/v1/matters/NONEXISTENT-MATTER")
    assert r_404.status_code == 404
    assert r_404.json()["error"]["code"] == "http_404"

    r_422 = client.post("/api/v1/matters/A-ACQ-001/editable-documents", json={})
    assert r_422.status_code == 422
    assert r_422.json()["error"]["code"] == "validation_error"

    app = create_app()

    @app.get("/api/v1/_test_p3_boom")
    def _boom():
        raise RuntimeError("do-not-leak-secret-sql")

    with TestClient(app, raise_server_exceptions=False) as c:
        r_500 = c.get("/api/v1/_test_p3_boom")
    assert r_500.status_code == 500
    assert "do-not-leak-secret-sql" not in r_500.text
    assert r_500.json() == {
        "error": {"code": "internal_error", "message": "Internal server error."}
    }
