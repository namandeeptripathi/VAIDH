"""Phase 5B Pass A regression tests: D-03, D-04, B-01, B-02, B-03."""

from __future__ import annotations

from unittest.mock import patch

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.branching import DocumentBranch, ReviewApproval, ReviewRequest
from app.models.editor import DocumentRevision, EditableDocument
from app.services.storage import StorageError, StorageIntegrityError
from tests.conftest import login_as


def _create_doc(client: TestClient, title: str = "Phase 5B Doc") -> dict:
    resp = client.post(
        "/api/v1/matters/A-ACQ-001/editable-documents",
        json={
            "title": title,
            "content": {
                "blocks": [
                    {
                        "block_id": "blk-1",
                        "kind": "paragraph",
                        "text": "Original agreement clause.",
                    }
                ]
            },
        },
    )
    assert resp.status_code == 201, resp.text
    doc = resp.json()
    branches = client.get(f"/api/v1/editable-documents/{doc['id']}/branches")
    assert branches.status_code == 200, branches.text
    doc["main_branch_id"] = next(b["id"] for b in branches.json() if b["is_default"])
    return doc


def _create_branch(client: TestClient, doc_id: str, name: str, base_revision_id: str) -> dict:
    resp = client.post(
        f"/api/v1/editable-documents/{doc_id}/branches",
        json={"name": name, "base_revision_id": base_revision_id},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def _content(text: str) -> dict:
    return {"blocks": [{"block_id": "blk-1", "kind": "paragraph", "text": text}]}


# ---------------------------------------------------------------------------
# D-03: Cross-branch idempotency false replay in save_revision
# ---------------------------------------------------------------------------


def test_d03_save_revision_same_branch_replay_and_cross_branch_mismatch(
    client: TestClient,
    db_session: Session,
) -> None:
    login_as(client, "maya@mehtarao.example")
    doc = _create_doc(client, "D-03 Cross Branch Idem")
    rev1_id = doc["current_revision_id"]

    # Save on feature branch with key K.
    feat = _create_branch(client, doc["id"], "feat-d03", rev1_id)
    feat_save = client.post(
        f"/api/v1/editable-documents/{doc['id']}/branches/{feat['id']}/revisions",
        json={
            "base_revision_id": rev1_id,
            "content": _content("Shared payload text."),
            "change_summary": "feat edit",
            "idempotency_key": "shared-key-d03",
        },
    )
    assert feat_save.status_code == 201, feat_save.text

    # Reusing same key K on main with identical base + content must return 409.
    cross = client.post(
        f"/api/v1/editable-documents/{doc['id']}/revisions",
        json={
            "base_revision_id": rev1_id,
            "content": _content("Shared payload text."),
            "change_summary": "main edit",
            "idempotency_key": "shared-key-d03",
        },
    )
    assert cross.status_code == 409, cross.text
    assert cross.json()["error"]["code"] == "idempotency_key_mismatch"

    # Main branch must remain unchanged at rev1.
    editable = db_session.get(EditableDocument, doc["id"])
    assert editable is not None
    assert editable.current_revision_id == rev1_id
    main_branch = db_session.get(DocumentBranch, doc["main_branch_id"])
    assert main_branch is not None
    assert main_branch.head_revision_id == rev1_id

    # Legitimate same-branch retry on main succeeds and replays.
    main_save = client.post(
        f"/api/v1/editable-documents/{doc['id']}/revisions",
        json={
            "base_revision_id": rev1_id,
            "content": _content("Main payload text."),
            "change_summary": "main save",
            "idempotency_key": "main-key-d03",
        },
    )
    assert main_save.status_code == 201, main_save.text
    main_rev_id = main_save.json()["revision"]["id"]

    replay = client.post(
        f"/api/v1/editable-documents/{doc['id']}/revisions",
        json={
            "base_revision_id": rev1_id,
            "content": _content("Main payload text."),
            "change_summary": "main save",
            "idempotency_key": "main-key-d03",
        },
    )
    assert replay.status_code == 200, replay.text
    assert replay.json()["replayed"] is True
    assert replay.json()["revision"]["id"] == main_rev_id


def test_d03_save_revision_integrity_error_cross_branch_returns_409(
    client: TestClient,
    db_session: Session,
) -> None:
    login_as(client, "maya@mehtarao.example")
    doc = _create_doc(client, "D-03 IntegrityError Cross Branch")
    rev1_id = doc["current_revision_id"]

    feat = _create_branch(client, doc["id"], "feat-ie", rev1_id)
    feat_save = client.post(
        f"/api/v1/editable-documents/{doc['id']}/branches/{feat['id']}/revisions",
        json={
            "base_revision_id": rev1_id,
            "content": _content("Race payload text."),
            "change_summary": "feat edit",
            "idempotency_key": "race-key-d03",
        },
    )
    assert feat_save.status_code == 201, feat_save.text

    # Simulate pre-check missing the row and commit hitting IntegrityError.
    orig_scalar = db_session.scalar
    calls = {"n": 0}

    def _miss_first(stmt):
        if "document_revisions" in str(stmt) and "idempotency_key" in str(stmt):
            calls["n"] += 1
            if calls["n"] == 1:
                return None
        return orig_scalar(stmt)

    with (
        patch.object(db_session, "scalar", side_effect=_miss_first),
        patch.object(
            db_session,
            "commit",
            side_effect=IntegrityError("INSERT INTO document_revisions", {}, Exception("UNIQUE")),
        ),
    ):
        resp = client.post(
            f"/api/v1/editable-documents/{doc['id']}/revisions",
            json={
                "base_revision_id": rev1_id,
                "content": _content("Race payload text."),
                "change_summary": "main race",
                "idempotency_key": "race-key-d03",
            },
        )
    assert resp.status_code == 409, resp.text
    assert resp.json()["error"]["code"] == "idempotency_key_mismatch"

    editable = db_session.get(EditableDocument, doc["id"])
    assert editable is not None
    assert editable.current_revision_id == rev1_id


# ---------------------------------------------------------------------------
# D-04: Nested merge supersedes approved outer reviews
# ---------------------------------------------------------------------------


def test_d04_nested_merge_supersedes_outer_approved_review(
    client: TestClient,
    db_session: Session,
) -> None:
    login_as(client, "maya@mehtarao.example")
    doc = _create_doc(client, "D-04 Nested Merge")
    rev1_id = doc["current_revision_id"]

    # 1. Create feature branch from main and save rev2.
    feat = _create_branch(client, doc["id"], "feat-outer", rev1_id)
    r_feat = client.post(
        f"/api/v1/editable-documents/{doc['id']}/branches/{feat['id']}/revisions",
        json={
            "base_revision_id": rev1_id,
            "content": _content("Feature change."),
            "change_summary": "feat change",
        },
    )
    assert r_feat.status_code == 201, r_feat.text
    rev2_id = r_feat.json()["revision"]["id"]

    # 2. Create & approve outer review (feat -> main).
    rev_outer = client.post(
        f"/api/v1/editable-documents/{doc['id']}/reviews",
        json={
            "source_branch_id": feat["id"],
            "target_branch_id": doc["main_branch_id"],
            "summary": "Outer review",
            "submit_immediately": True,
        },
    )
    assert rev_outer.status_code == 201, rev_outer.text
    outer_id = rev_outer.json()["id"]

    appr_outer = client.post(
        f"/api/v1/reviews/{outer_id}/decision",
        json={
            "decision": "approved",
            "expected_source_revision_id": rev2_id,
            "expected_target_revision_id": rev1_id,
            "note": "Looks good.",
        },
    )
    assert appr_outer.status_code == 201, appr_outer.text

    # 3. Create child branch from feature rev2 and save rev3.
    child = _create_branch(client, doc["id"], "child-inner", rev2_id)
    r_child = client.post(
        f"/api/v1/editable-documents/{doc['id']}/branches/{child['id']}/revisions",
        json={
            "base_revision_id": rev2_id,
            "content": _content("Child nested change."),
            "change_summary": "child change",
        },
    )
    assert r_child.status_code == 201, r_child.text
    rev3_id = r_child.json()["revision"]["id"]

    # 4. Create, approve & merge child -> feature.
    rev_inner = client.post(
        f"/api/v1/editable-documents/{doc['id']}/reviews",
        json={
            "source_branch_id": child["id"],
            "target_branch_id": feat["id"],
            "summary": "Inner review",
            "submit_immediately": True,
        },
    )
    assert rev_inner.status_code == 201, rev_inner.text
    inner_id = rev_inner.json()["id"]

    appr_inner = client.post(
        f"/api/v1/reviews/{inner_id}/decision",
        json={
            "decision": "approved",
            "expected_source_revision_id": rev3_id,
            "expected_target_revision_id": rev2_id,
            "note": "Approve inner.",
        },
    )
    assert appr_inner.status_code == 201, appr_inner.text

    merge_inner = client.post(
        f"/api/v1/editable-documents/{doc['id']}/merge",
        json={
            "source_branch_id": child["id"],
            "target_branch_id": feat["id"],
            "review_request_id": inner_id,
            "expected_source_revision_id": rev3_id,
            "expected_target_revision_id": rev2_id,
            "expected_common_ancestor_revision_id": rev2_id,
            "resolutions": [],
        },
    )
    assert merge_inner.status_code == 201, merge_inner.text

    # 5. Outer review must now be superseded in DB.
    outer_row = db_session.get(ReviewRequest, outer_id)
    assert outer_row is not None
    assert outer_row.status == "superseded"

    # 6. Outer review cannot be executed using its stale approval.
    merge_outer = client.post(
        f"/api/v1/editable-documents/{doc['id']}/merge",
        json={
            "source_branch_id": feat["id"],
            "target_branch_id": doc["main_branch_id"],
            "review_request_id": outer_id,
            "expected_source_revision_id": rev2_id,
            "expected_target_revision_id": rev1_id,
            "expected_common_ancestor_revision_id": rev1_id,
            "resolutions": [],
        },
    )
    assert merge_outer.status_code == 409, merge_outer.text


# ---------------------------------------------------------------------------
# B-01: Remaining decryption error handling in branching.py
# ---------------------------------------------------------------------------


def test_b01_decide_review_replay_and_get_review_detail_decrypt_failures(
    client: TestClient,
    db_session: Session,
) -> None:
    login_as(client, "maya@mehtarao.example")
    doc = _create_doc(client, "B-01 Decrypt Handling")
    rev1_id = doc["current_revision_id"]
    feat = _create_branch(client, doc["id"], "feat-b01", rev1_id)
    r_feat = client.post(
        f"/api/v1/editable-documents/{doc['id']}/branches/{feat['id']}/revisions",
        json={
            "base_revision_id": rev1_id,
            "content": _content("Updated text."),
            "change_summary": "update",
        },
    )
    rev2_id = r_feat.json()["revision"]["id"]

    review = client.post(
        f"/api/v1/editable-documents/{doc['id']}/reviews",
        json={
            "source_branch_id": feat["id"],
            "target_branch_id": doc["main_branch_id"],
            "summary": "Review B01",
            "submit_immediately": True,
        },
    ).json()

    # Add a review comment so get_review_detail exercises comment decryption too.
    c_resp = client.post(
        f"/api/v1/reviews/{review['id']}/comments",
        json={"revision_id": rev2_id, "body": "Confidential review note."},
    )
    assert c_resp.status_code == 201, c_resp.text

    # ValueError on get_review_detail comment/note decryption returns sanitized 500.
    with patch(
        "app.api.branching.EncryptedFileStorage.decrypt_scoped_text",
        side_effect=ValueError("secret-value-error-detail"),
    ):
        det = client.get(f"/api/v1/reviews/{review['id']}")
    assert det.status_code == 500
    assert "secret-value-error-detail" not in det.text
    assert det.json()["error"]["message"] == "Review comment integrity check failed."

    # Approve with note and idempotency key, then corrupt note_key_id to test replay.
    appr = client.post(
        f"/api/v1/reviews/{review['id']}/decision",
        json={
            "decision": "approved",
            "expected_source_revision_id": rev2_id,
            "expected_target_revision_id": rev1_id,
            "note": "Private partner note",
            "idempotency_key": "appr-key-b01",
        },
    )
    assert appr.status_code == 201, appr.text
    with patch(
        "app.api.branching.EncryptedFileStorage.decrypt_scoped_text",
        side_effect=StorageIntegrityError("missing-b01-key"),
    ):
        replay_bad = client.post(
            f"/api/v1/reviews/{review['id']}/decision",
            json={
                "decision": "approved",
                "expected_source_revision_id": rev2_id,
                "expected_target_revision_id": rev1_id,
                "note": "Private partner note",
                "idempotency_key": "appr-key-b01",
            },
        )
    assert replay_bad.status_code == 500
    assert "missing-b01-key" not in replay_bad.text
    assert replay_bad.json()["error"]["message"] == "Review approval integrity check failed."


# ---------------------------------------------------------------------------
# B-02: Review creation & decision IntegrityError handling
# ---------------------------------------------------------------------------


def test_b02_create_review_and_decide_review_integrity_error_replay_and_mismatch(
    client: TestClient,
    db_session: Session,
) -> None:
    login_as(client, "maya@mehtarao.example")
    doc = _create_doc(client, "B-02 Review Idem")
    rev1_id = doc["current_revision_id"]
    feat = _create_branch(client, doc["id"], "feat-b02", rev1_id)
    r_feat = client.post(
        f"/api/v1/editable-documents/{doc['id']}/branches/{feat['id']}/revisions",
        json={
            "base_revision_id": rev1_id,
            "content": _content("B-02 edit."),
            "change_summary": "b02",
        },
    )
    rev2_id = r_feat.json()["revision"]["id"]

    # Create review normally.
    created = client.post(
        f"/api/v1/editable-documents/{doc['id']}/reviews",
        json={
            "source_branch_id": feat["id"],
            "target_branch_id": doc["main_branch_id"],
            "summary": "Same summary",
            "submit_immediately": True,
            "idempotency_key": "rev-idem-b02",
        },
    )
    assert created.status_code == 201, created.text
    review_id = created.json()["id"]

    # Simulate IntegrityError on create_review_request after pre-check miss -> replay & mismatch.
    orig_scalar = db_session.scalar
    calls = {"n": 0}

    def _miss_review_once(stmt):
        if "review_requests" in str(stmt) and "idempotency_key" in str(stmt):
            calls["n"] += 1
            if calls["n"] == 1:
                return None
        return orig_scalar(stmt)

    with (
        patch.object(db_session, "scalar", side_effect=_miss_review_once),
        patch.object(
            db_session,
            "commit",
            side_effect=IntegrityError("INSERT INTO review_requests", {}, Exception("UNIQUE")),
        ),
    ):
        replay = client.post(
            f"/api/v1/editable-documents/{doc['id']}/reviews",
            json={
                "source_branch_id": feat["id"],
                "target_branch_id": doc["main_branch_id"],
                "summary": "Same summary",
                "submit_immediately": True,
                "idempotency_key": "rev-idem-b02",
            },
        )
    assert replay.status_code == 200, replay.text
    assert replay.json()["id"] == review_id

    calls["n"] = 0
    with (
        patch.object(db_session, "scalar", side_effect=_miss_review_once),
        patch.object(
            db_session,
            "commit",
            side_effect=IntegrityError("INSERT INTO review_requests", {}, Exception("UNIQUE")),
        ),
    ):
        mismatch = client.post(
            f"/api/v1/editable-documents/{doc['id']}/reviews",
            json={
                "source_branch_id": feat["id"],
                "target_branch_id": doc["main_branch_id"],
                "summary": "Different summary",
                "submit_immediately": True,
                "idempotency_key": "rev-idem-b02",
            },
        )
    assert mismatch.status_code == 409, mismatch.text
    assert mismatch.json()["error"]["code"] == "idempotency_key_mismatch"

    # Decide review normally, then simulate IntegrityError replay & mismatch.
    appr = client.post(
        f"/api/v1/reviews/{review_id}/decision",
        json={
            "decision": "approved",
            "expected_source_revision_id": rev2_id,
            "expected_target_revision_id": rev1_id,
            "idempotency_key": "dec-idem-b02",
        },
    )
    assert appr.status_code == 201, appr.text
    appr_id = appr.json()["id"]

    acalls = {"n": 0}

    def _miss_appr_once(stmt):
        if "review_approvals" in str(stmt) and "idempotency_key" in str(stmt):
            acalls["n"] += 1
            if acalls["n"] == 1:
                return None
        return orig_scalar(stmt)

    # Restore status temporarily? No, decide_review checks status before CAS; simulate via direct match.
    review_row = db_session.get(ReviewRequest, review_id)
    assert review_row is not None
    review_row.status = "submitted_for_review"
    db_session.commit()

    with (
        patch.object(db_session, "scalar", side_effect=_miss_appr_once),
        patch.object(
            db_session,
            "commit",
            side_effect=IntegrityError("INSERT INTO review_approvals", {}, Exception("UNIQUE")),
        ),
    ):
        dec_replay = client.post(
            f"/api/v1/reviews/{review_id}/decision",
            json={
                "decision": "approved",
                "expected_source_revision_id": rev2_id,
                "expected_target_revision_id": rev1_id,
                "idempotency_key": "dec-idem-b02",
            },
        )
    assert dec_replay.status_code == 200, dec_replay.text
    assert dec_replay.json()["id"] == appr_id

    acalls["n"] = 0
    with (
        patch.object(db_session, "scalar", side_effect=_miss_appr_once),
        patch.object(
            db_session,
            "commit",
            side_effect=IntegrityError("INSERT INTO review_approvals", {}, Exception("UNIQUE")),
        ),
    ):
        dec_mismatch = client.post(
            f"/api/v1/reviews/{review_id}/decision",
            json={
                "decision": "changes_requested",
                "expected_source_revision_id": rev2_id,
                "expected_target_revision_id": rev1_id,
                "idempotency_key": "dec-idem-b02",
            },
        )
    assert dec_mismatch.status_code == 409, dec_mismatch.text
    assert dec_mismatch.json()["error"]["code"] == "idempotency_key_mismatch"


# ---------------------------------------------------------------------------
# B-03: submit_review_request CAS guard
# ---------------------------------------------------------------------------


def test_b03_submit_review_request_cas_rejects_concurrent_status_change(
    client: TestClient,
    db_session: Session,
) -> None:
    login_as(client, "maya@mehtarao.example")
    doc = _create_doc(client, "B-03 Submit CAS")
    rev1_id = doc["current_revision_id"]
    feat = _create_branch(client, doc["id"], "feat-b03", rev1_id)

    draft = client.post(
        f"/api/v1/editable-documents/{doc['id']}/reviews",
        json={
            "source_branch_id": feat["id"],
            "target_branch_id": doc["main_branch_id"],
            "summary": "Draft review",
            "submit_immediately": False,
        },
    )
    assert draft.status_code == 201, draft.text
    review_id = draft.json()["id"]

    # Valid submission succeeds.
    sub_ok = client.post(f"/api/v1/reviews/{review_id}/submit")
    assert sub_ok.status_code == 200, sub_ok.text
    assert sub_ok.json()["status"] == "submitted_for_review"

    # Re-submitting already submitted review returns 409.
    sub_dup = client.post(f"/api/v1/reviews/{review_id}/submit")
    assert sub_dup.status_code == 409, sub_dup.text
    assert sub_dup.json()["error"]["code"] == "invalid_review_transition"
