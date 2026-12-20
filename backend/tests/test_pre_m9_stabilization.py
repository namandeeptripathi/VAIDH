"""Regression tests for Pre-Milestone 9 stabilization audit fixes (STAB-01..STAB-04)."""

from __future__ import annotations

from unittest.mock import patch

from fastapi import HTTPException
from fastapi.testclient import TestClient
import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.ai import AIRequest, AISuggestion
from app.models.branching import DocumentBranch
from app.services.ai_workflow import (
    cancel_ai_request,
    retry_ai_request,
    undo_ai_suggestion,
)
from app.services.storage import EncryptedFileStorage
from tests.conftest import login_as


def _create_editable_doc(client: TestClient, title: str = "Audit Contract") -> dict:
    resp = client.post(
        "/api/v1/matters/A-ACQ-001/editable-documents",
        json={
            "title": title,
            "content": {
                "blocks": [
                    {"block_id": "b1", "kind": "paragraph", "text": "Original notice clause: 30 days."},
                    {"block_id": "b2", "kind": "paragraph", "text": "Governing law: India."},
                ]
            },
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def _get_default_branch(client: TestClient, doc_id: str) -> dict:
    resp = client.get(f"/api/v1/editable-documents/{doc_id}/branches")
    assert resp.status_code == 200, resp.text
    return next(b for b in resp.json() if b["is_default"])


def test_stab01_cancel_and_retry_handle_integrity_error_without_name_error(
    client: TestClient,
    db_session: Session,
) -> None:
    login_as(client, "maya@mehtarao.example")
    doc = _create_editable_doc(client)
    branch = _get_default_branch(client, doc["id"])

    req_resp = client.post(
        f"/api/v1/editable-documents/{doc['id']}/ai/requests",
        json={
            "branch_id": branch["id"],
            "base_revision_id": doc["current_revision_id"],
            "action": "summarize_document",
            "selected_block_ids": [],
            "execute_immediately": False,
        },
    )
    assert req_resp.status_code == 201, req_resp.text
    req_id = req_resp.json()["id"]
    req_obj = db_session.get(AIRequest, req_id)
    assert req_obj is not None

    with patch.object(
        db_session,
        "commit",
        side_effect=IntegrityError("stmt", {}, Exception("simulated conflict")),
    ):
        with pytest.raises(HTTPException) as exc_info:
            cancel_ai_request(db_session, req=req_obj, user_id=req_obj.requested_by or "u1")
        assert exc_info.value.status_code == 409
        assert exc_info.value.detail["code"] == "ai_request_conflict"

    # Now actually cancel so retry is valid, then simulate IntegrityError during retry commit.
    cancel_resp = client.post(f"/api/v1/ai/requests/{req_id}/cancel")
    assert cancel_resp.status_code == 200, cancel_resp.text
    req_obj = db_session.get(AIRequest, req_id)
    assert req_obj is not None

    with patch.object(
        db_session,
        "commit",
        side_effect=IntegrityError("stmt", {}, Exception("simulated conflict")),
    ):
        with pytest.raises(HTTPException) as exc_info:
            retry_ai_request(db_session, req=req_obj, user_id=req_obj.requested_by or "u1")
        assert exc_info.value.status_code == 409
        assert exc_info.value.detail["code"] == "ai_request_conflict"


def test_stab02_undo_ai_suggestion_rejects_inactive_branch(
    client: TestClient,
    db_session: Session,
    test_storage: EncryptedFileStorage,
) -> None:
    login_as(client, "maya@mehtarao.example")
    doc = _create_editable_doc(client)
    main_branch = _get_default_branch(client, doc["id"])

    # Create a feature branch, request & accept a rewrite suggestion on it.
    fb_resp = client.post(
        f"/api/v1/editable-documents/{doc['id']}/branches",
        json={"name": "ai-feature", "base_revision_id": doc["current_revision_id"]},
    )
    assert fb_resp.status_code == 201, fb_resp.text
    fb = fb_resp.json()

    req_resp = client.post(
        f"/api/v1/editable-documents/{doc['id']}/ai/requests",
        json={
            "branch_id": fb["id"],
            "base_revision_id": fb["head_revision_id"],
            "action": "rewrite_text",
            "selected_block_ids": ["b1"],
            "instruction": "Clarify notice period wording.",
            "execute_immediately": True,
        },
    )
    assert req_resp.status_code == 201, req_resp.text
    sug_id = req_resp.json()["suggestions"][0]["id"]

    accept_resp = client.post(
        f"/api/v1/ai/suggestions/{sug_id}/accept",
        json={"accept_idempotency_key": "stab02-accept-1"},
    )
    assert accept_resp.status_code == 200, accept_resp.text

    # Mark feature branch merged/inactive and ensure undo refuses mutation.
    branch_row = db_session.get(DocumentBranch, fb["id"])
    assert branch_row is not None
    branch_row.status = "merged"
    db_session.commit()

    sug_row = db_session.get(AISuggestion, sug_id)
    req_row = db_session.get(AIRequest, sug_row.ai_request_id) if sug_row else None
    assert sug_row is not None and req_row is not None

    with pytest.raises(HTTPException) as exc_info:
        undo_ai_suggestion(
            db_session,
            test_storage,
            req=req_row,
            sug=sug_row,
            user_id=req_row.requested_by or "u1",
            idempotency_key="stab02-undo-1",
        )
    assert exc_info.value.status_code == 409
    assert exc_info.value.detail["code"] == "branch_not_active"

    # Confirm main branch head was untouched.
    assert main_branch["head_revision_id"] == doc["current_revision_id"]


def test_stab02_undo_ai_suggestion_handles_duplicate_idempotency_key(
    client: TestClient,
) -> None:
    login_as(client, "maya@mehtarao.example")
    doc = _create_editable_doc(client)
    main_branch = _get_default_branch(client, doc["id"])

    req_resp = client.post(
        f"/api/v1/editable-documents/{doc['id']}/ai/requests",
        json={
            "branch_id": main_branch["id"],
            "base_revision_id": main_branch["head_revision_id"],
            "action": "rewrite_text",
            "selected_block_ids": ["b1"],
            "instruction": "Clarify notice period wording.",
            "execute_immediately": True,
        },
    )
    assert req_resp.status_code == 201, req_resp.text
    sug_id = req_resp.json()["suggestions"][0]["id"]

    accept_resp = client.post(
        f"/api/v1/ai/suggestions/{sug_id}/accept",
        json={"accept_idempotency_key": "stab02-dup-key"},
    )
    assert accept_resp.status_code == 200, accept_resp.text

    # Reusing the already-taken accept idempotency key for undo returns clean 409.
    undo_resp = client.post(
        f"/api/v1/ai/suggestions/{sug_id}/undo",
        json={"idempotency_key": "stab02-dup-key"},
    )
    assert undo_resp.status_code == 409, undo_resp.text
    assert undo_resp.json()["error"]["code"] == "ai_idempotency_conflict"


def test_stab03_decide_review_replay_preserves_and_validates_content_hash(
    client: TestClient,
) -> None:
    login_as(client, "maya@mehtarao.example")
    doc = _create_editable_doc(client)
    main_branch = _get_default_branch(client, doc["id"])

    fb_resp = client.post(
        f"/api/v1/editable-documents/{doc['id']}/branches",
        json={"name": "review-hash-branch", "base_revision_id": doc["current_revision_id"]},
    )
    assert fb_resp.status_code == 201, fb_resp.text
    fb = fb_resp.json()

    save_resp = client.post(
        f"/api/v1/editable-documents/{doc['id']}/branches/{fb['id']}/revisions",
        json={
            "base_revision_id": fb["head_revision_id"],
            "change_summary": "Update notice clause",
            "content": {
                "blocks": [
                    {"block_id": "b1", "kind": "paragraph", "text": "Updated notice clause: 60 days."},
                    {"block_id": "b2", "kind": "paragraph", "text": "Governing law: India."},
                ]
            },
        },
    )
    assert save_resp.status_code == 201, save_resp.text
    fb_head_id = save_resp.json()["revision"]["id"]

    rev_req = client.post(
        f"/api/v1/editable-documents/{doc['id']}/reviews",
        json={
            "source_branch_id": fb["id"],
            "target_branch_id": main_branch["id"],
            "summary": "Review notice clause update",
            "submit_immediately": True,
        },
    )
    assert rev_req.status_code == 201, rev_req.text
    review_id = rev_req.json()["id"]

    preview = client.get(
        f"/api/v1/editable-documents/{doc['id']}/merge-preview",
        params={"source_branch_id": fb["id"], "target_branch_id": main_branch["id"]},
    )
    assert preview.status_code == 200, preview.text
    expected_sha = preview.json()["merged_content_sha256"]
    assert expected_sha

    first = client.post(
        f"/api/v1/reviews/{review_id}/decision",
        json={
            "decision": "approved",
            "note": "Approved",
            "expected_source_revision_id": fb_head_id,
            "expected_target_revision_id": main_branch["head_revision_id"],
            "expected_resolved_content_sha256": expected_sha,
            "idempotency_key": "stab03-decision-key",
        },
    )
    assert first.status_code == 201, first.text
    assert first.json()["resolved_content_sha256"] == expected_sha

    # Idempotent replay must preserve resolved_content_sha256.
    replay = client.post(
        f"/api/v1/reviews/{review_id}/decision",
        json={
            "decision": "approved",
            "note": "Approved",
            "expected_source_revision_id": fb_head_id,
            "expected_target_revision_id": main_branch["head_revision_id"],
            "expected_resolved_content_sha256": expected_sha,
            "idempotency_key": "stab03-decision-key",
        },
    )
    assert replay.status_code == 200, replay.text
    assert replay.json()["resolved_content_sha256"] == expected_sha

    # Reusing the same idempotency_key with a different hash must be rejected.
    mismatch = client.post(
        f"/api/v1/reviews/{review_id}/decision",
        json={
            "decision": "approved",
            "note": "Approved",
            "expected_source_revision_id": fb_head_id,
            "expected_target_revision_id": main_branch["head_revision_id"],
            "expected_resolved_content_sha256": "0" * 64,
            "idempotency_key": "stab03-decision-key",
        },
    )
    assert mismatch.status_code == 409, mismatch.text
    assert mismatch.json()["error"]["code"] == "idempotency_key_mismatch"


def test_stab04_search_endpoints_set_no_store_cache_control(client: TestClient) -> None:
    login_as(client, "maya@mehtarao.example")

    r_matter = client.get("/api/v1/matters/A-ACQ-001/search", params={"q": "Agreement"})
    assert r_matter.status_code == 200, r_matter.text
    assert r_matter.headers.get("cache-control") == "no-store"

    r_global = client.get("/api/v1/search", params={"q": "Agreement"})
    assert r_global.status_code == 200, r_global.text
    assert r_global.headers.get("cache-control") == "no-store"
