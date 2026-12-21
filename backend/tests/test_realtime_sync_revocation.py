"""Milestone 5 Phase 2 tests: transactional sync_seq, post-commit publishing, and revocation."""

from __future__ import annotations

import json
import uuid

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.websockets import WebSocketDisconnect

from app.api.documents import get_storage
from app.db import get_db
from app.main import create_app
from app.models.editor import EditableDocument
from app.models.matter import MatterMembership
from app.realtime import sync as realtime_sync
from app.realtime.hub import get_realtime_hub
from app.realtime.schemas import (
    WS_CLOSE_FORBIDDEN,
    WS_CLOSE_NOT_FOUND,
    WS_CLOSE_UNAUTHORIZED,
)
from app.services.storage import EncryptedFileStorage
from tests.conftest import attach_csrf_propagation, login_as

SAHYADRI = "A-ACQ-001"
MAYA = "maya@mehtarao.example"  # partner
ARJUN = "arjun@mehtarao.example"  # editor
KABIR = "kabir@reviewer.example"  # invited_reviewer
ORIGIN = "http://localhost:3000"


@pytest.fixture(autouse=True)
def _reset_hub() -> None:
    hub = get_realtime_hub()
    hub.reset()
    yield
    hub.reset()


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
        f"/api/v1/matters/{SAHYADRI}/editable-documents",
        json={"title": "M5 Phase 2 Sync Draft", "change_summary": "Initial"},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def _receive_until(ws, expected_type: str, max_msgs: int = 8) -> dict:
    for _ in range(max_msgs):
        msg = ws.receive_json()
        if msg.get("type") == expected_type:
            return msg
    raise AssertionError(f"Did not receive event type '{expected_type}' within {max_msgs} messages")


def test_sync_seq_increments_and_multi_client_branch_merge_broadcast(
    db_session: Session,
    test_storage: EncryptedFileStorage,
) -> None:
    secret_text = "CONFIDENTIAL_LEGAL_CLAUSE_999111"
    with (
        _make_client(db_session, test_storage) as partner_client,
        _make_client(db_session, test_storage) as editor_client,
        _make_client(db_session, test_storage) as reviewer_client,
    ):
        login_as(partner_client, MAYA)
        login_as(editor_client, ARJUN)
        login_as(reviewer_client, KABIR)

        doc = _create_doc(editor_client)
        doc_id = doc["id"]
        rev1_id = doc["current_revision"]["id"]
        base_blocks = doc["current_revision"]["content"]["blocks"]
        branches = editor_client.get(f"/api/v1/editable-documents/{doc_id}/branches").json()
        main_branch_id = branches[0]["id"]

        with (
            partner_client.websocket_connect(
                f"/api/v1/ws/editable-documents/{doc_id}", headers={"Origin": ORIGIN}
            ) as partner_ws,
            reviewer_client.websocket_connect(
                f"/api/v1/ws/editable-documents/{doc_id}", headers={"Origin": ORIGIN}
            ) as reviewer_ws,
        ):
            assert partner_ws.receive_json()["type"] == "presence_snapshot"
            assert reviewer_ws.receive_json()["type"] == "presence_snapshot"

            # 1. Editor saves Revision 2 on main -> sync_seq = 1
            idem_rev2 = f"idem-{uuid.uuid4()}"
            save_payload = {
                "base_revision_id": rev1_id,
                "content": {
                    "blocks": [
                        {
                            "block_id": base_blocks[0]["block_id"],
                            "kind": base_blocks[0]["kind"],
                            "level": base_blocks[0].get("level"),
                            "text": secret_text,
                        }
                    ]
                },
                "change_summary": "Updated clause",
                "idempotency_key": idem_rev2,
            }
            r2 = editor_client.post(f"/api/v1/editable-documents/{doc_id}/revisions", json=save_payload)
            assert r2.status_code == 201, r2.text
            rev2_id = r2.json()["revision"]["id"]

            ev_p = _receive_until(partner_ws, "revision_saved")
            ev_r = _receive_until(reviewer_ws, "revision_saved")
            for ev in (ev_p, ev_r):
                assert ev["seq"] == 1
                assert ev["revision_id"] == rev2_id
                assert ev["revision_number"] == 2
                assert ev["branch_id"] == main_branch_id
                assert secret_text not in json.dumps(ev)

            # 2. Idempotent replay returns 200 and does NOT increment sync_seq or emit duplicate event
            replay = editor_client.post(f"/api/v1/editable-documents/{doc_id}/revisions", json=save_payload)
            assert replay.status_code == 200
            assert replay.json()["replayed"] is True
            db_doc = db_session.get(EditableDocument, doc_id)
            assert db_doc is not None and db_doc.sync_seq == 1

            # 3. Stale save (409 conflict) does NOT increment sync_seq
            stale = editor_client.post(
                f"/api/v1/editable-documents/{doc_id}/revisions",
                json={
                    **save_payload,
                    "base_revision_id": rev1_id,
                    "idempotency_key": f"idem-{uuid.uuid4()}",
                },
            )
            assert stale.status_code == 409
            db_session.expire_all()
            assert db_session.get(EditableDocument, doc_id).sync_seq == 1

            # 4. Create feature branch -> sync_seq = 2, emits branch_created
            br_resp = editor_client.post(
                f"/api/v1/editable-documents/{doc_id}/branches",
                json={"name": "feature-m5", "base_revision_id": rev2_id},
            )
            assert br_resp.status_code == 201, br_resp.text
            feat_branch_id = br_resp.json()["id"]
            ev_br = _receive_until(partner_ws, "branch_created")
            assert ev_br["seq"] == 2
            assert ev_br["branch_id"] == feat_branch_id

            # 5. Save revision on feature branch -> sync_seq = 3, emits revision_saved
            br_save = editor_client.post(
                f"/api/v1/editable-documents/{doc_id}/branches/{feat_branch_id}/revisions",
                json={
                    "base_revision_id": rev2_id,
                    "content": {
                        "blocks": [
                            {
                                "block_id": base_blocks[0]["block_id"],
                                "kind": base_blocks[0]["kind"],
                                "level": base_blocks[0].get("level"),
                                "text": f"{secret_text} FEATURE",
                            }
                        ]
                    },
                    "change_summary": "Feature edit",
                    "idempotency_key": f"idem-{uuid.uuid4()}",
                },
            )
            assert br_save.status_code == 201, br_save.text
            rev3_id = br_save.json()["revision"]["id"]
            ev_br_save = _receive_until(partner_ws, "revision_saved")
            assert ev_br_save["seq"] == 3
            assert ev_br_save["branch_id"] == feat_branch_id
            assert ev_br_save["revision_id"] == rev3_id
            assert secret_text not in json.dumps(ev_br_save)

            # 6. Review -> approve -> merge -> sync_seq = 4, emits branch_merged
            review = editor_client.post(
                f"/api/v1/editable-documents/{doc_id}/reviews",
                json={
                    "source_branch_id": feat_branch_id,
                    "target_branch_id": main_branch_id,
                    "summary": "Merge feature-m5",
                    "submit_immediately": True,
                    "idempotency_key": f"rev-{uuid.uuid4()}",
                },
            )
            assert review.status_code == 201, review.text
            review_id = review.json()["id"]

            preview = partner_client.get(
                f"/api/v1/editable-documents/{doc_id}/merge-preview",
                params={"source_branch_id": feat_branch_id, "target_branch_id": main_branch_id},
            )
            assert preview.status_code == 200, preview.text
            resolved_sha = preview.json().get("resolved_content_sha256")
            ancestor_id = preview.json()["common_ancestor_revision_id"]

            decision = partner_client.post(
                f"/api/v1/reviews/{review_id}/decision",
                json={
                    "decision": "approved",
                    "note": "Approved for merge",
                    "expected_source_revision_id": rev3_id,
                    "expected_target_revision_id": rev2_id,
                    "expected_resolved_content_sha256": resolved_sha,
                    "idempotency_key": f"dec-{uuid.uuid4()}",
                },
            )
            assert decision.status_code == 201, decision.text

            merge_resp = partner_client.post(
                f"/api/v1/editable-documents/{doc_id}/merge",
                json={
                    "source_branch_id": feat_branch_id,
                    "target_branch_id": main_branch_id,
                    "review_request_id": review_id,
                    "expected_source_revision_id": rev3_id,
                    "expected_target_revision_id": rev2_id,
                    "expected_common_ancestor_revision_id": ancestor_id,
                    "resolutions": [],
                    "change_summary": "Merged feature-m5",
                    "idempotency_key": f"mrg-{uuid.uuid4()}",
                },
            )
            assert merge_resp.status_code == 201, merge_resp.text
            merged_rev_id = merge_resp.json()["merged_revision"]["id"]

            ev_merge = _receive_until(reviewer_ws, "branch_merged")
            # Review create (+1) and review approval decision (+1) also increment sync_seq (M-1).
            assert ev_merge["seq"] == 6
            assert ev_merge["branch_id"] == main_branch_id
            assert ev_merge["revision_id"] == merged_rev_id
            assert ev_merge["review_request_id"] == review_id
            assert secret_text not in json.dumps(ev_merge)


def test_post_commit_only_publishing_on_commit_failure(
    client: TestClient,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    login_as(client, ARJUN)
    doc = _create_doc(client)
    doc_id = doc["id"]
    rev1_id = doc["current_revision"]["id"]
    base_blocks = doc["current_revision"]["content"]["blocks"]

    published: list[dict] = []

    def _spy_publish(_db, event):
        published.append(event.model_dump(exclude_none=True))
        return 0

    monkeypatch.setattr("app.api.editor.publish_document_event", _spy_publish)

    # Simulate DB commit failure inside save_revision
    real_commit = db_session.commit
    fail_once = {"triggered": True}

    def _failing_commit():
        if fail_once["triggered"]:
            fail_once["triggered"] = False
            raise RuntimeError("Simulated commit failure")
        return real_commit()

    monkeypatch.setattr(db_session, "commit", _failing_commit)

    with pytest.raises(RuntimeError, match="Simulated commit failure"):
        client.post(
            f"/api/v1/editable-documents/{doc_id}/revisions",
            json={
                "base_revision_id": rev1_id,
                "content": {"blocks": base_blocks},
                "change_summary": "Should roll back",
                "idempotency_key": f"idem-{uuid.uuid4()}",
            },
        )

    db_session.rollback()
    assert published == []
    assert db_session.get(EditableDocument, doc_id).sync_seq == 0


def test_member_removal_immediately_disconnects_ws_and_blocks_reconnect(
    db_session: Session,
    test_storage: EncryptedFileStorage,
) -> None:
    with (
        _make_client(db_session, test_storage) as partner_client,
        _make_client(db_session, test_storage) as editor_client,
    ):
        partner_info = login_as(partner_client, MAYA)
        editor_info = login_as(editor_client, ARJUN)
        assert partner_info["user"]["id"] != editor_info["user"]["id"]

        doc = _create_doc(editor_client)
        doc_id = doc["id"]

        with editor_client.websocket_connect(
            f"/api/v1/ws/editable-documents/{doc_id}", headers={"Origin": ORIGIN}
        ) as editor_ws:
            assert editor_ws.receive_json()["type"] == "presence_snapshot"

            # Partner removes Editor from matter -> immediate push disconnect
            del_resp = partner_client.delete(
                f"/api/v1/matters/{SAHYADRI}/members/{editor_info['user']['id']}"
            )
            assert del_resp.status_code == 200, del_resp.text

            revoked = _receive_until(editor_ws, "access_revoked")
            assert revoked["reason"] == "access_revoked"
            with pytest.raises(WebSocketDisconnect) as exc_info:
                editor_ws.receive_json()
            assert exc_info.value.code == WS_CLOSE_FORBIDDEN

        # Reconnect attempt must fail with non-leaking 4404
        with pytest.raises(WebSocketDisconnect) as exc_reconn:
            with editor_client.websocket_connect(
                f"/api/v1/ws/editable-documents/{doc_id}", headers={"Origin": ORIGIN}
            ):
                pass
        assert exc_reconn.value.code == WS_CLOSE_NOT_FOUND


def test_logout_immediately_disconnects_ws_for_revoked_session(
    db_session: Session,
    test_storage: EncryptedFileStorage,
) -> None:
    with _make_client(db_session, test_storage) as editor_client:
        login_as(editor_client, ARJUN)
        doc = _create_doc(editor_client)
        doc_id = doc["id"]

        with editor_client.websocket_connect(
            f"/api/v1/ws/editable-documents/{doc_id}", headers={"Origin": ORIGIN}
        ) as ws:
            assert ws.receive_json()["type"] == "presence_snapshot"

            logout_resp = editor_client.post("/api/v1/auth/logout")
            assert logout_resp.status_code == 200

            revoked = _receive_until(ws, "access_revoked")
            assert revoked["reason"] == "session_revoked"
            with pytest.raises(WebSocketDisconnect) as exc_info:
                ws.receive_json()
            assert exc_info.value.code == WS_CLOSE_UNAUTHORIZED

        # Cannot reconnect after logout
        with pytest.raises(WebSocketDisconnect) as exc_reconn:
            with editor_client.websocket_connect(
                f"/api/v1/ws/editable-documents/{doc_id}", headers={"Origin": ORIGIN}
            ):
                pass
        assert exc_reconn.value.code == WS_CLOSE_UNAUTHORIZED


def test_pre_delivery_auth_check_drops_event_for_db_revoked_user(
    db_session: Session,
    test_storage: EncryptedFileStorage,
) -> None:
    with (
        _make_client(db_session, test_storage) as partner_client,
        _make_client(db_session, test_storage) as editor_client,
    ):
        login_as(partner_client, MAYA)
        editor_info = login_as(editor_client, ARJUN)

        doc = _create_doc(partner_client)
        doc_id = doc["id"]
        rev1_id = doc["current_revision"]["id"]
        base_blocks = doc["current_revision"]["content"]["blocks"]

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

            # Revoke Editor directly in DB (bypassing push disconnect endpoint)
            membership = db_session.scalar(
                select(MatterMembership).where(
                    MatterMembership.matter_id == SAHYADRI,
                    MatterMembership.user_id == editor_info["user"]["id"],
                )
            )
            assert membership is not None
            membership.status = "revoked"
            db_session.commit()

            # Partner saves new revision -> pre-delivery auth_check must block Editor & deliver to Partner
            save_resp = partner_client.post(
                f"/api/v1/editable-documents/{doc_id}/revisions",
                json={
                    "base_revision_id": rev1_id,
                    "content": {
                        "blocks": [
                            {
                                "block_id": base_blocks[0]["block_id"],
                                "kind": base_blocks[0]["kind"],
                                "level": base_blocks[0].get("level"),
                                "text": "POST_REVOKE_SECRET",
                            }
                        ]
                    },
                    "change_summary": "Post-revoke edit",
                    "idempotency_key": f"idem-{uuid.uuid4()}",
                },
            )
            assert save_resp.status_code == 201, save_resp.text

            # Partner receives revision_saved normally
            ev_p = _receive_until(partner_ws, "revision_saved")
            assert ev_p["seq"] == 1
            assert "POST_REVOKE_SECRET" not in json.dumps(ev_p)

            # Editor receives access_revoked (NOT revision_saved) and closes with 4403
            msg_e = editor_ws.receive_json()
            assert msg_e["type"] == "access_revoked"
            with pytest.raises(WebSocketDisconnect) as exc_info:
                editor_ws.receive_json()
            assert exc_info.value.code == WS_CLOSE_FORBIDDEN
