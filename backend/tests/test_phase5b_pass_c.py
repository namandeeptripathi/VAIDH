"""Phase 5B Pass C regression tests: B-05 target-branch superseding & B-07 denied audits."""

from __future__ import annotations

import json

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.audit import AuditEvent
from app.models.branching import DocumentBranch, ReviewRequest
from app.services.branching import supersede_approved_reviews_for_branch
from tests.conftest import login_as


def _create_doc(client: TestClient, title: str = "Phase 5B Pass C Doc", text: str = "Base text.") -> dict:
    resp = client.post(
        "/api/v1/matters/A-ACQ-001/editable-documents",
        json={
            "title": title,
            "content": {
                "blocks": [
                    {
                        "block_id": "blk-1",
                        "kind": "paragraph",
                        "text": text,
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


def _save_branch(
    client: TestClient,
    doc_id: str,
    branch_id: str,
    base_revision_id: str,
    text: str,
    summary: str = "edit",
) -> str:
    resp = client.post(
        f"/api/v1/editable-documents/{doc_id}/branches/{branch_id}/revisions",
        json={
            "base_revision_id": base_revision_id,
            "content": {"blocks": [{"block_id": "blk-1", "kind": "paragraph", "text": text}]},
            "change_summary": summary,
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["revision"]["id"]


def _create_and_approve(
    client: TestClient,
    doc_id: str,
    src_branch_id: str,
    tgt_branch_id: str,
    src_rev_id: str,
    tgt_rev_id: str,
    summary: str,
) -> str:
    rev_resp = client.post(
        f"/api/v1/editable-documents/{doc_id}/reviews",
        json={
            "source_branch_id": src_branch_id,
            "target_branch_id": tgt_branch_id,
            "summary": summary,
            "submit_immediately": True,
        },
    )
    assert rev_resp.status_code == 201, rev_resp.text
    review_id = rev_resp.json()["id"]
    appr = client.post(
        f"/api/v1/reviews/{review_id}/decision",
        json={
            "decision": "approved",
            "expected_source_revision_id": src_rev_id,
            "expected_target_revision_id": tgt_rev_id,
        },
    )
    assert appr.status_code == 201, appr.text
    return review_id


# ---------------------------------------------------------------------------
# B-05: Target-branch review superseding
# ---------------------------------------------------------------------------


def test_b05_advancing_target_branch_supersedes_outdated_approved_reviews(
    client: TestClient,
    db_session: Session,
) -> None:
    login_as(client, "maya@mehtarao.example")
    doc = _create_doc(client, "B-05 Target Supersede")
    rev1_id = doc["current_revision_id"]

    feat_a = _create_branch(client, doc["id"], "feat-a", rev1_id)
    feat_b = _create_branch(client, doc["id"], "feat-b", rev1_id)
    rev_a = _save_branch(client, doc["id"], feat_a["id"], rev1_id, "Change A")
    rev_b = _save_branch(client, doc["id"], feat_b["id"], rev1_id, "Change B")

    r_a = _create_and_approve(client, doc["id"], feat_a["id"], doc["main_branch_id"], rev_a, rev1_id, "Review A")
    r_b = _create_and_approve(client, doc["id"], feat_b["id"], doc["main_branch_id"], rev_b, rev1_id, "Review B")

    # Merge A into main (advances main head past rev1).
    merge_a = client.post(
        f"/api/v1/editable-documents/{doc['id']}/merge",
        json={
            "source_branch_id": feat_a["id"],
            "target_branch_id": doc["main_branch_id"],
            "review_request_id": r_a,
            "expected_source_revision_id": rev_a,
            "expected_target_revision_id": rev1_id,
            "expected_common_ancestor_revision_id": rev1_id,
            "resolutions": [],
        },
    )
    assert merge_a.status_code == 201, merge_a.text
    merged_rev_id = merge_a.json()["merged_revision"]["id"]

    # R_B targeted main at rev1, so it MUST now be superseded.
    db_session.expire_all()
    row_b = db_session.get(ReviewRequest, r_b)
    row_a = db_session.get(ReviewRequest, r_a)
    assert row_a is not None and row_a.status == "merged"
    assert row_b is not None and row_b.status == "superseded"

    # A review referencing the new revision directly remains approved.
    feat_c = _create_branch(client, doc["id"], "feat-c", merged_rev_id)
    rev_c = _save_branch(client, doc["id"], feat_c["id"], merged_rev_id, "Change C")
    r_c = _create_and_approve(client, doc["id"], feat_c["id"], doc["main_branch_id"], rev_c, merged_rev_id, "Review C")

    supersede_approved_reviews_for_branch(db_session, doc["main_branch_id"], merged_rev_id)
    db_session.commit()
    db_session.expire_all()
    row_c = db_session.get(ReviewRequest, r_c)
    assert row_c is not None and row_c.status == "approved"


def test_b05_rollback_does_not_leave_review_superseded(
    client: TestClient,
    db_session: Session,
) -> None:
    login_as(client, "maya@mehtarao.example")
    doc = _create_doc(client, "B-05 Rollback Atomicity")
    rev1_id = doc["current_revision_id"]

    feat = _create_branch(client, doc["id"], "feat-rb", rev1_id)
    rev2_id = _save_branch(client, doc["id"], feat["id"], rev1_id, "Edit RB")
    r_id = _create_and_approve(client, doc["id"], feat["id"], doc["main_branch_id"], rev2_id, rev1_id, "Review RB")

    # Call helper then roll back transaction -> review must stay approved.
    supersede_approved_reviews_for_branch(db_session, doc["main_branch_id"], "rev_simulated_new")
    db_session.rollback()
    db_session.expire_all()
    row = db_session.get(ReviewRequest, r_id)
    assert row is not None and row.status == "approved"


# ---------------------------------------------------------------------------
# B-07: Denied workflow audit events
# ---------------------------------------------------------------------------


def test_b07_decide_review_and_execute_merge_record_sanitized_denied_audits(
    client: TestClient,
    db_session: Session,
) -> None:
    login_as(client, "maya@mehtarao.example")
    secret_note = "SECRET_APPROVAL_NOTE_DO_NOT_AUDIT"
    doc = _create_doc(client, "B-07 Denied Audits", text="Initial legal clause.")
    rev1_id = doc["current_revision_id"]

    # Create conflicting edit on main and feat.
    main_branch = db_session.get(DocumentBranch, doc["main_branch_id"])
    assert main_branch is not None
    feat = _create_branch(client, doc["id"], "feat-conflict", rev1_id)
    rev_main2 = _save_branch(client, doc["id"], main_branch.id, rev1_id, "Main conflicting wording.")
    rev_feat2 = _save_branch(client, doc["id"], feat["id"], rev1_id, "Feat conflicting wording.")

    # 1. decide_review rejected: resolved_content_hash_required (conflicts without hash).
    rev_conflict = client.post(
        f"/api/v1/editable-documents/{doc['id']}/reviews",
        json={
            "source_branch_id": feat["id"],
            "target_branch_id": main_branch.id,
            "summary": "Conflicting review",
            "submit_immediately": True,
        },
    ).json()
    d1 = client.post(
        f"/api/v1/reviews/{rev_conflict['id']}/decision",
        json={
            "decision": "approved",
            "expected_source_revision_id": rev_feat2,
            "expected_target_revision_id": rev_main2,
            "note": secret_note,
        },
    )
    assert d1.status_code == 409, d1.text
    assert d1.json()["error"]["code"] == "resolved_content_hash_required"

    # Business state must remain submitted_for_review.
    db_session.expire_all()
    assert db_session.get(ReviewRequest, rev_conflict["id"]).status == "submitted_for_review"

    dec_audits = db_session.scalars(
        select(AuditEvent).where(
            AuditEvent.target_id == rev_conflict["id"],
            AuditEvent.action == "review.decision_rejected",
            AuditEvent.outcome == "denied",
        )
    ).all()
    assert len(dec_audits) == 1
    meta_d1 = json.loads(dec_audits[0].metadata_json)
    assert meta_d1["reason"] == "resolved_content_hash_required"
    assert secret_note not in dec_audits[0].metadata_json
    assert "conflicting wording" not in dec_audits[0].metadata_json.lower()

    # 2. Clean merge branch: test decide_review approval_content_mismatch & execute_merge rejections.
    feat_clean = _create_branch(client, doc["id"], "feat-clean", rev_main2)
    rev_clean = _save_branch(client, doc["id"], feat_clean["id"], rev_main2, "Clean wording.")
    clean_review = client.post(
        f"/api/v1/editable-documents/{doc['id']}/reviews",
        json={
            "source_branch_id": feat_clean["id"],
            "target_branch_id": main_branch.id,
            "summary": "Clean review",
            "submit_immediately": True,
        },
    ).json()

    d2 = client.post(
        f"/api/v1/reviews/{clean_review['id']}/decision",
        json={
            "decision": "approved",
            "expected_source_revision_id": rev_clean,
            "expected_target_revision_id": rev_main2,
            "expected_resolved_content_sha256": "0" * 64,
            "note": secret_note,
        },
    )
    assert d2.status_code == 409, d2.text
    assert d2.json()["error"]["code"] == "approval_content_mismatch"

    # Approve cleanly.
    ok_appr = client.post(
        f"/api/v1/reviews/{clean_review['id']}/decision",
        json={
            "decision": "approved",
            "expected_source_revision_id": rev_clean,
            "expected_target_revision_id": rev_main2,
        },
    )
    assert ok_appr.status_code == 201, ok_appr.text

    # execute_merge rejected: target_changed.
    m_tgt = client.post(
        f"/api/v1/editable-documents/{doc['id']}/merge",
        json={
            "source_branch_id": feat_clean["id"],
            "target_branch_id": main_branch.id,
            "review_request_id": clean_review["id"],
            "expected_source_revision_id": rev_clean,
            "expected_target_revision_id": rev1_id,  # stale target expectation
            "expected_common_ancestor_revision_id": rev_main2,
            "resolutions": [],
        },
    )
    assert m_tgt.status_code == 409, m_tgt.text
    assert m_tgt.json()["error"]["code"] == "target_changed"

    merge_audits = db_session.scalars(
        select(AuditEvent).where(
            AuditEvent.target_id == clean_review["id"],
            AuditEvent.action == "merge.rejected",
            AuditEvent.outcome == "denied",
        )
    ).all()
    assert len(merge_audits) == 1
    assert json.loads(merge_audits[0].metadata_json)["reason"] == "target_changed"
    assert "clean wording" not in merge_audits[0].metadata_json.lower()

    # Review remains approved after rejected merge.
    db_session.expire_all()
    assert db_session.get(ReviewRequest, clean_review["id"]).status == "approved"
