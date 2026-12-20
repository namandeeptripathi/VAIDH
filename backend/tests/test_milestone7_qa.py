"""Milestone 7 regression tests covering audit fixes (H-1, H-2, M-1, M-2, M-5, L-7)."""

from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.main import create_app
from app.models.ai import (
    AIAttempt,
    AICaseInstruction,
    AIFeedback,
    AIRequest,
    AISuggestion,
)
from app.models.branching import (
    DocumentBranch,
    MergeRecord,
    ReviewApproval,
    ReviewComment,
    ReviewRequest,
)
from app.models.editor import DocumentComment, DocumentRevision, EditableDocument
from app.models.matter import MatterMembership
from app.realtime.hub import get_realtime_hub
from app.seed import reset_database, seed_database
from tests.conftest import login_as


def _create_sample_doc(client: TestClient) -> dict:
    resp = client.post(
        "/api/v1/matters/A-ACQ-001/editable-documents",
        json={"title": "M7 QA Agreement", "change_summary": "Initial draft"},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def test_h2_reset_database_clears_populated_m1_to_m6_tables(
    client: TestClient,
    db_session: Session,
) -> None:
    login_as(client, "maya@mehtarao.example")
    doc = _create_sample_doc(client)
    doc_id = doc["id"]
    rev1_id = doc["current_revision"]["id"]
    base_blocks = doc["current_revision"]["content"]["blocks"]

    branches = client.get(f"/api/v1/editable-documents/{doc_id}/branches").json()
    main_branch = next(b for b in branches if b["is_default"])

    # Comment (M3)
    c_resp = client.post(
        f"/api/v1/editable-documents/{doc_id}/comments",
        json={"revision_id": rev1_id, "block_id": None, "body": "QA comment"},
    )
    assert c_resp.status_code == 201, c_resp.text

    # Branch + edit + review + review comment + approval + merge (M4)
    b_resp = client.post(
        f"/api/v1/editable-documents/{doc_id}/branches",
        json={"name": "reset-qa-branch", "base_revision_id": rev1_id},
    )
    assert b_resp.status_code == 201, b_resp.text
    feat_branch_id = b_resp.json()["id"]

    updated_blocks = [dict(b) for b in base_blocks]
    updated_blocks[0]["text"] = "Updated branch heading for reset QA"
    save_resp = client.post(
        f"/api/v1/editable-documents/{doc_id}/branches/{feat_branch_id}/revisions",
        json={
            "base_revision_id": rev1_id,
            "content": {"schema_version": 1, "blocks": updated_blocks},
            "change_summary": "Branch edit",
            "idempotency_key": "reset-qa-save-1",
        },
    )
    assert save_resp.status_code == 201, save_resp.text
    src_rev_id = save_resp.json()["revision"]["id"]

    rev_req = client.post(
        f"/api/v1/editable-documents/{doc_id}/reviews",
        json={
            "source_branch_id": feat_branch_id,
            "target_branch_id": main_branch["id"],
            "summary": "Reset QA review",
            "submit_immediately": True,
        },
    )
    assert rev_req.status_code == 201, rev_req.text
    review_id = rev_req.json()["id"]

    rc_resp = client.post(
        f"/api/v1/reviews/{review_id}/comments",
        json={"body": "Looks good for reset test"},
    )
    assert rc_resp.status_code == 201, rc_resp.text

    preview = client.get(
        f"/api/v1/editable-documents/{doc_id}/merge-preview",
        params={"source_branch_id": feat_branch_id, "target_branch_id": main_branch["id"]},
    ).json()
    assert preview["status"] == "clean"

    dec_resp = client.post(
        f"/api/v1/reviews/{review_id}/decision",
        json={
            "decision": "approved",
            "note": "Approved",
            "expected_source_revision_id": src_rev_id,
            "expected_target_revision_id": rev1_id,
            "expected_resolved_content_sha256": preview["merged_content_sha256"],
            "idempotency_key": "reset-qa-approve-1",
        },
    )
    assert dec_resp.status_code == 201, dec_resp.text

    merge_resp = client.post(
        f"/api/v1/editable-documents/{doc_id}/merge",
        json={
            "source_branch_id": feat_branch_id,
            "target_branch_id": main_branch["id"],
            "review_request_id": review_id,
            "expected_source_revision_id": src_rev_id,
            "expected_target_revision_id": rev1_id,
            "expected_common_ancestor_revision_id": preview["common_ancestor_revision_id"],
            "resolutions": [],
            "change_summary": "Merge for reset QA",
            "idempotency_key": "reset-qa-merge-1",
        },
    )
    assert merge_resp.status_code == 201, merge_resp.text

    # AI instruction + request + attempt + suggestion + feedback (M6)
    ins_resp = client.post(
        "/api/v1/matters/A-ACQ-001/ai/instructions",
        json={"title": "QA Instruction", "body": "Keep notice period explicit."},
    )
    assert ins_resp.status_code == 201, ins_resp.text
    ins_id = ins_resp.json()["id"]

    ai_resp = client.post(
        f"/api/v1/editable-documents/{doc_id}/ai/requests",
        json={
            "branch_id": main_branch["id"],
            "action": "summarize_document",
            "case_instruction_ids": [ins_id],
            "execute_immediately": True,
        },
    )
    assert ai_resp.status_code == 201, ai_resp.text
    sug_id = ai_resp.json()["suggestions"][0]["id"]

    fb_resp = client.post(
        f"/api/v1/ai/suggestions/{sug_id}/feedback",
        json={"rating": "helpful", "note": "Clear summary"},
    )
    assert fb_resp.status_code == 201, fb_resp.text

    # Confirm representative M3-M6 rows exist before reset.
    assert db_session.scalar(select(EditableDocument.id)) is not None
    assert db_session.scalar(select(DocumentRevision.id)) is not None
    assert db_session.scalar(select(DocumentComment.id)) is not None
    assert db_session.scalar(select(DocumentBranch.id)) is not None
    assert db_session.scalar(select(ReviewRequest.id)) is not None
    assert db_session.scalar(select(ReviewComment.id)) is not None
    assert db_session.scalar(select(ReviewApproval.id)) is not None
    assert db_session.scalar(select(MergeRecord.id)) is not None
    assert db_session.scalar(select(AICaseInstruction.id)) is not None
    assert db_session.scalar(select(AIRequest.id)) is not None
    assert db_session.scalar(select(AIAttempt.id)) is not None
    assert db_session.scalar(select(AISuggestion.id)) is not None
    assert db_session.scalar(select(AIFeedback.id)) is not None

    # Must succeed cleanly with PRAGMA foreign_keys = ON.
    reset_database(db_session)
    assert db_session.scalar(select(EditableDocument.id)) is None
    assert db_session.scalar(select(MergeRecord.id)) is None
    assert db_session.scalar(select(AIRequest.id)) is None
    assert db_session.scalar(select(AICaseInstruction.id)) is None
    assert db_session.scalar(select(AIFeedback.id)) is None

    counts = seed_database(db_session, demo_password=get_settings().demo_password)
    assert counts["firms"] >= 2


def test_m2_ai_endpoints_set_no_store_on_success_and_errors(client: TestClient) -> None:
    login_as(client, "maya@mehtarao.example")

    create_resp = client.post(
        "/api/v1/matters/A-ACQ-001/ai/instructions",
        json={"title": "No-store test", "body": "Confidential instruction body."},
    )
    assert create_resp.status_code == 201, create_resp.text
    assert create_resp.headers.get("cache-control") == "no-store"
    ins_id = create_resp.json()["id"]

    list_resp = client.get("/api/v1/matters/A-ACQ-001/ai/instructions")
    assert list_resp.status_code == 200
    assert list_resp.headers.get("cache-control") == "no-store"

    # Error responses (404 and 422) must also include Cache-Control: no-store.
    missing_resp = client.get("/api/v1/ai/requests/does-not-exist")
    assert missing_resp.status_code == 404
    assert missing_resp.headers.get("cache-control") == "no-store"

    invalid_resp = client.post("/api/v1/matters/A-ACQ-001/ai/instructions", json={})
    assert invalid_resp.status_code == 422
    assert invalid_resp.headers.get("cache-control") == "no-store"

    del_resp = client.delete(f"/api/v1/matters/A-ACQ-001/ai/instructions/{ins_id}")
    assert del_resp.status_code == 204
    assert del_resp.content == b""
    assert del_resp.headers.get("cache-control") == "no-store"


def test_m3_m4_inactive_branch_rejection_and_idempotent_replay(
    client: TestClient,
    db_session: Session,
) -> None:
    login_as(client, "maya@mehtarao.example")
    doc = _create_sample_doc(client)
    doc_id = doc["id"]
    rev1_id = doc["current_revision"]["id"]
    base_blocks = doc["current_revision"]["content"]["blocks"]
    branches = client.get(f"/api/v1/editable-documents/{doc_id}/branches").json()
    main_branch = next(b for b in branches if b["is_default"])

    b_resp = client.post(
        f"/api/v1/editable-documents/{doc_id}/branches",
        json={"name": "m3-m4-branch", "base_revision_id": rev1_id},
    )
    assert b_resp.status_code == 201, b_resp.text
    feat_branch_id = b_resp.json()["id"]

    updated_blocks = [dict(b) for b in base_blocks]
    updated_blocks[0]["text"] = "M4 idempotent branch edit"
    save_payload = {
        "base_revision_id": rev1_id,
        "content": {"schema_version": 1, "blocks": updated_blocks},
        "change_summary": "Branch edit",
        "idempotency_key": "m4-save-key-1",
    }

    # First save creates revision.
    r1 = client.post(
        f"/api/v1/editable-documents/{doc_id}/branches/{feat_branch_id}/revisions",
        json=save_payload,
    )
    assert r1.status_code == 201, r1.text
    src_rev_id = r1.json()["revision"]["id"]

    # Duplicate save with identical key & payload replays safely.
    r2 = client.post(
        f"/api/v1/editable-documents/{doc_id}/branches/{feat_branch_id}/revisions",
        json=save_payload,
    )
    assert r2.status_code == 200, r2.text
    assert r2.json()["replayed"] is True
    assert r2.json()["revision"]["id"] == src_rev_id

    # Same key with different payload fails deterministically with 409.
    tampered_blocks = [dict(b) for b in updated_blocks]
    tampered_blocks[0]["text"] = "Different text"
    r3 = client.post(
        f"/api/v1/editable-documents/{doc_id}/branches/{feat_branch_id}/revisions",
        json={**save_payload, "content": {"schema_version": 1, "blocks": tampered_blocks}},
    )
    assert r3.status_code == 409
    assert r3.json()["error"]["code"] == "idempotency_key_mismatch"

    # Queue AI rewrite suggestion on the feature branch before merging it.
    ai_req = client.post(
        f"/api/v1/editable-documents/{doc_id}/ai/requests",
        json={
            "branch_id": feat_branch_id,
            "base_revision_id": src_rev_id,
            "action": "rewrite_text",
            "selected_block_ids": [updated_blocks[0]["block_id"]],
            "instruction": "Clarify heading.",
            "execute_immediately": True,
        },
    )
    assert ai_req.status_code == 201, ai_req.text
    sug_id = ai_req.json()["suggestions"][0]["id"]

    # Review, approve, and merge the branch (making feat_branch_id inactive/"merged").
    rev_req = client.post(
        f"/api/v1/editable-documents/{doc_id}/reviews",
        json={
            "source_branch_id": feat_branch_id,
            "target_branch_id": main_branch["id"],
            "summary": "Merge QA",
            "submit_immediately": True,
        },
    )
    assert rev_req.status_code == 201, rev_req.text
    review_id = rev_req.json()["id"]

    preview = client.get(
        f"/api/v1/editable-documents/{doc_id}/merge-preview",
        params={"source_branch_id": feat_branch_id, "target_branch_id": main_branch["id"]},
    ).json()

    dec = client.post(
        f"/api/v1/reviews/{review_id}/decision",
        json={
            "decision": "approved",
            "note": "Approved",
            "expected_source_revision_id": src_rev_id,
            "expected_target_revision_id": rev1_id,
            "expected_resolved_content_sha256": preview["merged_content_sha256"],
            "idempotency_key": "m4-approve-1",
        },
    )
    assert dec.status_code == 201, dec.text

    merge_payload = {
        "source_branch_id": feat_branch_id,
        "target_branch_id": main_branch["id"],
        "review_request_id": review_id,
        "expected_source_revision_id": src_rev_id,
        "expected_target_revision_id": rev1_id,
        "expected_common_ancestor_revision_id": preview["common_ancestor_revision_id"],
        "resolutions": [],
        "change_summary": "Merge M4",
        "idempotency_key": "m4-merge-key-1",
    }
    m1 = client.post(f"/api/v1/editable-documents/{doc_id}/merge", json=merge_payload)
    assert m1.status_code == 201, m1.text

    # Replay merge with identical key & payload -> 200 replayed=True.
    m2 = client.post(f"/api/v1/editable-documents/{doc_id}/merge", json=merge_payload)
    assert m2.status_code == 200, m2.text
    assert m2.json()["replayed"] is True
    assert m2.json()["merge_record"]["id"] == m1.json()["merge_record"]["id"]

    # Reuse merge idempotency key with different ancestor -> 409 mismatch.
    m3 = client.post(
        f"/api/v1/editable-documents/{doc_id}/merge",
        json={**merge_payload, "expected_common_ancestor_revision_id": "rev-mismatch"},
    )
    assert m3.status_code == 409
    assert m3.json()["error"]["code"] == "idempotency_key_mismatch"

    # M-3: Saving to merged/inactive branch is rejected.
    inactive_save = client.post(
        f"/api/v1/editable-documents/{doc_id}/branches/{feat_branch_id}/revisions",
        json={
            "base_revision_id": src_rev_id,
            "content": {"schema_version": 1, "blocks": updated_blocks},
            "change_summary": "Should fail",
            "idempotency_key": "m3-inactive-save",
        },
    )
    assert inactive_save.status_code == 409
    assert inactive_save.json()["error"]["code"] == "branch_not_active"

    # M-3: Accepting AI suggestion on merged/inactive branch is rejected.
    inactive_accept = client.post(
        f"/api/v1/ai/suggestions/{sug_id}/accept",
        json={"accept_idempotency_key": "m3-inactive-accept"},
    )
    assert inactive_accept.status_code in {409}
    assert db_session.get(DocumentBranch, feat_branch_id).status == "merged"


def test_m1_comment_and_review_mutations_publish_metadata_ws_events(client: TestClient) -> None:
    get_realtime_hub().reset()
    login_as(client, "maya@mehtarao.example")
    doc = _create_sample_doc(client)
    doc_id = doc["id"]
    rev_id = doc["current_revision"]["id"]

    origin = get_settings().frontend_origin
    with client.websocket_connect(
        f"/api/v1/ws/editable-documents/{doc_id}",
        headers={"origin": origin},
    ) as ws:
        initial = ws.receive_json()
        assert initial["type"] == "presence_snapshot"

        # Add comment -> expect comment_updated event with no body text leaked.
        c_resp = client.post(
            f"/api/v1/editable-documents/{doc_id}/comments",
            json={"revision_id": rev_id, "block_id": None, "body": "Secret comment body"},
        )
        assert c_resp.status_code == 201, c_resp.text
        evt = ws.receive_json()
        assert evt["type"] == "comment_updated"
        assert "Secret comment body" not in str(evt)

        # Create branch -> create review -> expect branch_created then review_updated.
        b_resp = client.post(
            f"/api/v1/editable-documents/{doc_id}/branches",
            json={"name": "qa-review-branch", "base_revision_id": rev_id},
        )
        assert b_resp.status_code == 201, b_resp.text
        b_evt = ws.receive_json()
        assert b_evt["type"] == "branch_created"

        r_resp = client.post(
            f"/api/v1/editable-documents/{doc_id}/reviews",
            json={
                "source_branch_id": b_resp.json()["id"],
                "summary": "QA review",
                "submit_immediately": True,
            },
        )
        assert r_resp.status_code == 201, r_resp.text
        r_evt = ws.receive_json()
        assert r_evt["type"] == "review_updated"


def test_m5_presence_update_rejects_db_revoked_member(
    client: TestClient,
    db_session: Session,
) -> None:
    get_realtime_hub().reset()
    login_as(client, "arjun@mehtarao.example")
    doc = _create_sample_doc(client)
    doc_id = doc["id"]

    origin = get_settings().frontend_origin
    with client.websocket_connect(
        f"/api/v1/ws/editable-documents/{doc_id}",
        headers={"origin": origin},
    ) as ws:
        assert ws.receive_json()["type"] == "presence_snapshot"

        # Simulate direct DB revocation (bypassing REST hub disconnect).
        membership = db_session.scalar(
            select(MatterMembership).where(
                MatterMembership.matter_id == "A-ACQ-001",
                MatterMembership.user_id == "A-EDITOR-1",
            )
        )
        assert membership is not None
        membership.status = "revoked"
        db_session.commit()

        ws.send_json({"type": "presence_update", "state": "editing"})
        revoked_msg = ws.receive_json()
        assert revoked_msg["type"] == "access_revoked"


def test_l7_unhandled_exception_returns_sanitized_json() -> None:
    app = create_app()

    @app.get("/api/v1/_test_boom")
    def _boom():
        raise RuntimeError("sensitive internal detail")

    with TestClient(app, raise_server_exceptions=False) as c:
        resp = c.get("/api/v1/_test_boom")
    assert resp.status_code == 500
    assert resp.json() == {
        "error": {"code": "internal_error", "message": "Internal server error."}
    }
