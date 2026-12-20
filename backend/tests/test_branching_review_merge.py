"""Comprehensive Milestone 4 tests: branching, review workflow, approvals, three-way merge, security, and migration 0005."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import uuid

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.models.branching import (
    DocumentBranch,
    MergeRecord,
    ReviewApproval,
    ReviewComment,
    ReviewRequest,
)
from app.models.editor import DocumentRevision, EditableDocument
from app.schemas.branching import ConflictResolutionInput
from app.schemas.editor import DocumentBlockSchema, StructuredContentSchema
from app.services.editor import (
    decrypt_revision_content,
    encrypt_revision_content,
    merge_resolution_aad,
    review_approval_note_aad,
    review_comment_aad,
)
from app.services.merge import (
    apply_conflict_resolutions,
    find_lowest_common_ancestor,
    three_way_merge,
)
from app.services.storage import EncryptedFileStorage, StorageIntegrityError
from tests.conftest import login_as

# Seeded users and matters from sample_data/seed_data.json
MAYA = "maya@mehtarao.example"  # partner on Sahyadri & Aravali
ARJUN = "arjun@mehtarao.example"  # editor on Sahyadri & Aravali
NISHA = "nisha@mehtarao.example"  # editor on Sahyadri ONLY
KABIR = "kabir@reviewer.example"  # invited_reviewer on Sahyadri ONLY
LEENA = "leena@iyermenon.example"  # partner on Malabar (FIRM-B)
SAHYADRI = "A-ACQ-001"


def _make_doc(client: TestClient, email: str = ARJUN, blocks: list[dict] | None = None) -> dict:
    login_as(client, email)
    payload_blocks = blocks or [
        {"block_id": "b1", "kind": "heading", "level": 1, "text": "1. Effective date"},
        {"block_id": "b2", "kind": "paragraph", "text": "Effective date is 15 June 2027."},
        {"block_id": "b3", "kind": "paragraph", "text": "Liability cap is INR 3,000,000."},
    ]
    resp = client.post(
        f"/api/v1/matters/{SAHYADRI}/editable-documents",
        json={
            "title": "Acquisition Agreement M4",
            "content": {"blocks": payload_blocks},
            "change_summary": "Initial draft",
        },
    )
    assert resp.status_code == 201, resp.text
    assert resp.headers.get("cache-control") == "no-store"
    return resp.json()


def _create_branch(client: TestClient, doc_id: str, name: str, base_rev_id: str) -> dict:
    resp = client.post(
        f"/api/v1/editable-documents/{doc_id}/branches",
        json={"name": name, "base_revision_id": base_rev_id},
    )
    assert resp.status_code == 201, resp.text
    assert resp.headers.get("cache-control") == "no-store"
    return resp.json()


def _save_branch_rev(
    client: TestClient,
    doc_id: str,
    branch_id: str,
    base_rev_id: str,
    blocks: list[dict],
    summary: str = "Edit",
    idem_key: str | None = None,
) -> dict:
    payload: dict = {
        "base_revision_id": base_rev_id,
        "content": {"blocks": blocks},
        "change_summary": summary,
    }
    if idem_key:
        payload["idempotency_key"] = idem_key
    resp = client.post(
        f"/api/v1/editable-documents/{doc_id}/branches/{branch_id}/revisions",
        json=payload,
    )
    assert resp.status_code in (200, 201), resp.text
    assert resp.headers.get("cache-control") == "no-store"
    return resp.json()


def test_branch_creation_validation_uniqueness_and_isolation(client: TestClient) -> None:
    doc = _make_doc(client, ARJUN)
    doc_id = doc["id"]
    rev1_id = doc["current_revision"]["id"]

    # Default main branch exists automatically.
    branches = client.get(f"/api/v1/editable-documents/{doc_id}/branches").json()
    assert len(branches) == 1
    assert branches[0]["name"] == "main"
    assert branches[0]["is_default"] is True
    assert branches[0]["base_revision_id"] == rev1_id
    assert branches[0]["head_revision_id"] == rev1_id
    main_id = branches[0]["id"]

    # Invalid branch names rejected.
    for bad in ["bad name", "../evil", "-leading", ""]:
        r = client.post(
            f"/api/v1/editable-documents/{doc_id}/branches",
            json={"name": bad, "base_revision_id": rev1_id},
        )
        assert r.status_code == 422, (bad, r.text)

    # Create valid branch.
    feat = _create_branch(client, doc_id, "Payment-Terms", rev1_id)
    assert feat["name"] == "Payment-Terms"
    assert feat["base_revision_id"] == rev1_id
    assert feat["created_by"] is not None

    # Case-insensitive uniqueness enforced.
    dup = client.post(
        f"/api/v1/editable-documents/{doc_id}/branches",
        json={"name": "payment-terms", "base_revision_id": rev1_id},
    )
    assert dup.status_code == 409

    # Edit feature branch; main branch remains completely unchanged.
    edited_blocks = [
        {"block_id": "b1", "kind": "heading", "level": 1, "text": "1. Effective date"},
        {"block_id": "b2", "kind": "paragraph", "text": "Effective date is 1 July 2027."},
        {"block_id": "b3", "kind": "paragraph", "text": "Liability cap is INR 3,000,000."},
    ]
    saved = _save_branch_rev(client, doc_id, feat["id"], rev1_id, edited_blocks, "Update date")
    feat_rev2_id = saved["revision"]["id"]

    main_detail = client.get(f"/api/v1/editable-documents/{doc_id}/branches/{main_id}").json()
    assert main_detail["head_revision_id"] == rev1_id
    assert main_detail["head_revision"]["content"]["blocks"][1]["text"] == "Effective date is 15 June 2027."

    feat_detail = client.get(f"/api/v1/editable-documents/{doc_id}/branches/{feat['id']}").json()
    assert feat_detail["base_revision_id"] == rev1_id
    assert feat_detail["head_revision_id"] == feat_rev2_id

    # Branch history contains rev2 -> rev1.
    hist = client.get(f"/api/v1/editable-documents/{doc_id}/branches/{feat['id']}/revisions").json()
    assert [r["id"] for r in hist] == [feat_rev2_id, rev1_id]


def test_cross_firm_and_role_permissions(client: TestClient) -> None:
    doc = _make_doc(client, ARJUN)
    doc_id = doc["id"]
    rev1_id = doc["current_revision"]["id"]
    main_id = client.get(f"/api/v1/editable-documents/{doc_id}/branches").json()[0]["id"]
    feat = _create_branch(client, doc_id, "clause-edit", rev1_id)

    review = client.post(
        f"/api/v1/editable-documents/{doc_id}/reviews",
        json={
            "source_branch_id": feat["id"],
            "target_branch_id": main_id,
            "summary": "Review clause edit",
            "submit_immediately": True,
        },
    )
    assert review.status_code == 201
    review_id = review.json()["id"]

    # Cross-firm user (Leena) gets 404 everywhere (non-leaking).
    login_as(client, LEENA)
    assert client.get(f"/api/v1/editable-documents/{doc_id}/branches").status_code == 404
    assert (
        client.post(
            f"/api/v1/editable-documents/{doc_id}/branches",
            json={"name": "intrude", "base_revision_id": rev1_id},
        ).status_code
        == 404
    )
    assert client.get(f"/api/v1/reviews/{review_id}").status_code == 404

    # Invited reviewer (Kabir) may read and comment, NOT create branch, edit, approve, or merge.
    login_as(client, KABIR)
    assert client.get(f"/api/v1/editable-documents/{doc_id}/branches").status_code == 200
    assert (
        client.post(
            f"/api/v1/editable-documents/{doc_id}/branches",
            json={"name": "kabir-branch", "base_revision_id": rev1_id},
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/api/v1/editable-documents/{doc_id}/branches/{feat['id']}/revisions",
            json={"base_revision_id": rev1_id, "content": doc["current_revision"]["content"]},
        ).status_code
        == 403
    )
    assert client.post(f"/api/v1/reviews/{review_id}/comments", json={"body": "Looks reasonable"}).status_code == 201
    assert (
        client.post(
            f"/api/v1/reviews/{review_id}/decision",
            json={
                "decision": "approved",
                "expected_source_revision_id": rev1_id,
                "expected_target_revision_id": rev1_id,
            },
        ).status_code
        == 403
    )

    # Editor (Arjun) cannot approve or merge.
    login_as(client, ARJUN)
    assert (
        client.post(
            f"/api/v1/reviews/{review_id}/decision",
            json={
                "decision": "approved",
                "expected_source_revision_id": rev1_id,
                "expected_target_revision_id": rev1_id,
            },
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/api/v1/editable-documents/{doc_id}/merge",
            json={
                "source_branch_id": feat["id"],
                "target_branch_id": main_id,
                "review_request_id": review_id,
                "expected_source_revision_id": rev1_id,
                "expected_target_revision_id": rev1_id,
                "expected_common_ancestor_revision_id": rev1_id,
            },
        ).status_code
        == 403
    )


def test_review_lifecycle_stale_approval_and_target_change_rejection(client: TestClient) -> None:
    doc = _make_doc(client, ARJUN)
    doc_id = doc["id"]
    rev1_id = doc["current_revision"]["id"]
    main_id = client.get(f"/api/v1/editable-documents/{doc_id}/branches").json()[0]["id"]
    feat = _create_branch(client, doc_id, "review-flow", rev1_id)

    blocks_v2 = [
        {"block_id": "b1", "kind": "heading", "level": 1, "text": "1. Effective date"},
        {"block_id": "b2", "kind": "paragraph", "text": "Effective date is 1 July 2027."},
        {"block_id": "b3", "kind": "paragraph", "text": "Liability cap is INR 3,000,000."},
    ]
    rev2_id = _save_branch_rev(client, doc_id, feat["id"], rev1_id, blocks_v2, "Date change")["revision"]["id"]

    # Create as draft.
    r = client.post(
        f"/api/v1/editable-documents/{doc_id}/reviews",
        json={"source_branch_id": feat["id"], "target_branch_id": main_id, "summary": "Draft review"},
    )
    assert r.status_code == 201
    review_id = r.json()["id"]
    assert r.json()["status"] == "draft"

    # Cannot approve while still draft.
    login_as(client, MAYA)
    bad_dec = client.post(
        f"/api/v1/reviews/{review_id}/decision",
        json={
            "decision": "approved",
            "expected_source_revision_id": rev2_id,
            "expected_target_revision_id": rev1_id,
        },
    )
    assert bad_dec.status_code == 409

    # Submit for review.
    login_as(client, ARJUN)
    sub = client.post(f"/api/v1/reviews/{review_id}/submit")
    assert sub.status_code == 200
    assert sub.json()["status"] == "submitted_for_review"

    # Duplicate submit rejected.
    assert client.post(f"/api/v1/reviews/{review_id}/submit").status_code == 409

    # Partner requests changes.
    login_as(client, MAYA)
    cr = client.post(
        f"/api/v1/reviews/{review_id}/decision",
        json={
            "decision": "changes_requested",
            "note": "Clarify date format.",
            "expected_source_revision_id": rev2_id,
            "expected_target_revision_id": rev1_id,
            "idempotency_key": "dec-cr-1",
        },
    )
    assert cr.status_code == 201
    assert cr.json()["decision"] == "changes_requested"

    # Idempotent replay of decision returns 200 OK without duplicating.
    cr_replay = client.post(
        f"/api/v1/reviews/{review_id}/decision",
        json={
            "decision": "changes_requested",
            "note": "Clarify date format.",
            "expected_source_revision_id": rev2_id,
            "expected_target_revision_id": rev1_id,
            "idempotency_key": "dec-cr-1",
        },
    )
    assert cr_replay.status_code == 200
    assert cr_replay.json()["id"] == cr.json()["id"]

    # Resubmit after changes_requested.
    login_as(client, ARJUN)
    assert client.post(f"/api/v1/reviews/{review_id}/submit").status_code == 200

    # Approve rev2.
    login_as(client, MAYA)
    appr = client.post(
        f"/api/v1/reviews/{review_id}/decision",
        json={
            "decision": "approved",
            "note": "Approved rev2",
            "expected_source_revision_id": rev2_id,
            "expected_target_revision_id": rev1_id,
            "idempotency_key": "dec-appr-1",
        },
    )
    assert appr.status_code == 201

    # Now modify source branch (creates rev3) -> approval becomes superseded / stale!
    login_as(client, ARJUN)
    blocks_v3 = [
        {"block_id": "b1", "kind": "heading", "level": 1, "text": "1. Effective date"},
        {"block_id": "b2", "kind": "paragraph", "text": "Effective date is 15 July 2027."},
        {"block_id": "b3", "kind": "paragraph", "text": "Liability cap is INR 3,000,000."},
    ]
    rev3_id = _save_branch_rev(client, doc_id, feat["id"], rev2_id, blocks_v3, "After approval")["revision"]["id"]

    login_as(client, MAYA)
    stale_merge = client.post(
        f"/api/v1/editable-documents/{doc_id}/merge",
        json={
            "source_branch_id": feat["id"],
            "target_branch_id": main_id,
            "review_request_id": review_id,
            "expected_source_revision_id": rev3_id,
            "expected_target_revision_id": rev1_id,
            "expected_common_ancestor_revision_id": rev1_id,
        },
    )
    assert stale_merge.status_code == 409

    # Target change rejection check: create fresh review for rev3, approve, then update main.
    login_as(client, ARJUN)
    r2 = client.post(
        f"/api/v1/editable-documents/{doc_id}/reviews",
        json={
            "source_branch_id": feat["id"],
            "target_branch_id": main_id,
            "summary": "Rev3 review",
            "submit_immediately": True,
        },
    ).json()
    login_as(client, MAYA)
    assert (
        client.post(
            f"/api/v1/reviews/{r2['id']}/decision",
            json={
                "decision": "approved",
                "expected_source_revision_id": rev3_id,
                "expected_target_revision_id": rev1_id,
            },
        ).status_code
        == 201
    )

    # Update main branch after approval.
    blocks_main = [
        {"block_id": "b1", "kind": "heading", "level": 1, "text": "1. Effective date"},
        {"block_id": "b2", "kind": "paragraph", "text": "Effective date is 15 June 2027."},
        {"block_id": "b3", "kind": "paragraph", "text": "Liability cap is INR 4,000,000."},
    ]
    _save_branch_rev(client, doc_id, main_id, rev1_id, blocks_main, "Main changed")

    tgt_changed = client.post(
        f"/api/v1/editable-documents/{doc_id}/merge",
        json={
            "source_branch_id": feat["id"],
            "target_branch_id": main_id,
            "review_request_id": r2["id"],
            "expected_source_revision_id": rev3_id,
            "expected_target_revision_id": rev1_id,
            "expected_common_ancestor_revision_id": rev1_id,
        },
    )
    assert tgt_changed.status_code == 409
    assert tgt_changed.json()["error"]["code"] == "target_changed"


def test_clean_three_way_merge_and_idempotency(client: TestClient) -> None:
    doc = _make_doc(client, ARJUN)
    doc_id = doc["id"]
    rev1_id = doc["current_revision"]["id"]
    main_id = client.get(f"/api/v1/editable-documents/{doc_id}/branches").json()[0]["id"]
    feat = _create_branch(client, doc_id, "notice-clause", rev1_id)

    # Arjun adds notice period on feature branch (different block from main).
    feat_blocks = [
        {"block_id": "b1", "kind": "heading", "level": 1, "text": "1. Effective date"},
        {"block_id": "b2", "kind": "paragraph", "text": "Effective date is 15 June 2027."},
        {"block_id": "b3", "kind": "paragraph", "text": "Liability cap is INR 3,000,000."},
        {"block_id": "b4", "kind": "paragraph", "text": "Notice period is 30 days."},
    ]
    feat_rev_id = _save_branch_rev(client, doc_id, feat["id"], rev1_id, feat_blocks, "Add notice")["revision"]["id"]

    # Nisha updates effective date on main branch.
    login_as(client, NISHA)
    main_blocks = [
        {"block_id": "b1", "kind": "heading", "level": 1, "text": "1. Effective date"},
        {"block_id": "b2", "kind": "paragraph", "text": "Effective date is 1 July 2027."},
        {"block_id": "b3", "kind": "paragraph", "text": "Liability cap is INR 3,000,000."},
    ]
    main_rev_id = _save_branch_rev(client, doc_id, main_id, rev1_id, main_blocks, "Update date")["revision"]["id"]

    # Preview merge: clean!
    preview = client.get(
        f"/api/v1/editable-documents/{doc_id}/merge-preview",
        params={"source_branch_id": feat["id"], "target_branch_id": main_id},
    ).json()
    assert preview["status"] == "clean"
    assert preview["common_ancestor_revision_id"] == rev1_id
    assert preview["has_valid_approval"] is False
    merged_texts = [b["text"] for b in preview["merged_content"]["blocks"]]
    assert "Effective date is 1 July 2027." in merged_texts
    assert "Notice period is 30 days." in merged_texts

    # Submit review & approve as Maya.
    review = client.post(
        f"/api/v1/editable-documents/{doc_id}/reviews",
        json={
            "source_branch_id": feat["id"],
            "target_branch_id": main_id,
            "summary": "Merge notice clause",
            "submit_immediately": True,
        },
    ).json()
    login_as(client, MAYA)
    assert (
        client.post(
            f"/api/v1/reviews/{review['id']}/decision",
            json={
                "decision": "approved",
                "expected_source_revision_id": feat_rev_id,
                "expected_target_revision_id": main_rev_id,
            },
        ).status_code
        == 201
    )

    # Execute merge with idempotency key.
    merge_payload = {
        "source_branch_id": feat["id"],
        "target_branch_id": main_id,
        "review_request_id": review["id"],
        "expected_source_revision_id": feat_rev_id,
        "expected_target_revision_id": main_rev_id,
        "expected_common_ancestor_revision_id": rev1_id,
        "idempotency_key": "merge-clean-1",
    }
    m1 = client.post(f"/api/v1/editable-documents/{doc_id}/merge", json=merge_payload)
    assert m1.status_code == 201, m1.text
    assert m1.json()["replayed"] is False
    assert m1.json()["merged_revision"]["parent_revision_id"] == main_rev_id

    # Duplicate request returns 200 OK replay without creating another revision.
    m2 = client.post(f"/api/v1/editable-documents/{doc_id}/merge", json=merge_payload)
    assert m2.status_code == 200
    assert m2.json()["replayed"] is True
    assert m2.json()["merged_revision"]["id"] == m1.json()["merged_revision"]["id"]


def test_merge_rejected_without_approval(client: TestClient) -> None:
    doc = _make_doc(client, ARJUN)
    doc_id = doc["id"]
    rev1_id = doc["current_revision"]["id"]
    main_id = client.get(f"/api/v1/editable-documents/{doc_id}/branches").json()[0]["id"]
    feat = _create_branch(client, doc_id, "unapproved", rev1_id)

    review = client.post(
        f"/api/v1/editable-documents/{doc_id}/reviews",
        json={
            "source_branch_id": feat["id"],
            "target_branch_id": main_id,
            "summary": "Not yet approved",
            "submit_immediately": True,
        },
    ).json()

    login_as(client, MAYA)
    resp = client.post(
        f"/api/v1/editable-documents/{doc_id}/merge",
        json={
            "source_branch_id": feat["id"],
            "target_branch_id": main_id,
            "review_request_id": review["id"],
            "expected_source_revision_id": rev1_id,
            "expected_target_revision_id": rev1_id,
            "expected_common_ancestor_revision_id": rev1_id,
        },
    )
    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "approval_required"


def test_three_way_merge_conflicts_concurrent_insertions_and_ambiguous_lca() -> None:
    base = StructuredContentSchema(
        blocks=[
            DocumentBlockSchema(block_id="a", kind="paragraph", text="Clause A"),
            DocumentBlockSchema(block_id="b", kind="paragraph", text="Liability cap INR 3,000,000"),
            DocumentBlockSchema(block_id="c", kind="paragraph", text="Clause C"),
        ]
    )
    # Same-block edit + delete-vs-edit
    source = StructuredContentSchema(
        blocks=[
            DocumentBlockSchema(block_id="a", kind="paragraph", text="Clause A"),
            DocumentBlockSchema(block_id="b", kind="paragraph", text="Liability cap INR 4,000,000"),
            DocumentBlockSchema(block_id="c", kind="paragraph", text="Clause C modified"),
        ]
    )
    target = StructuredContentSchema(
        blocks=[
            DocumentBlockSchema(block_id="a", kind="paragraph", text="Clause A"),
            DocumentBlockSchema(block_id="b", kind="paragraph", text="Liability cap INR 5,000,000"),
        ]
    )
    res = three_way_merge(base, source, target)
    assert res.status == "conflicts"
    kinds = {c.block_id: c.kind for c in res.conflicts}
    assert kinds["b"] == "same_block_edit"
    assert kinds["c"] == "delete_vs_edit"

    # Unresolved fails
    content_bad, errs = apply_conflict_resolutions(res, [])
    assert content_bad is None and errs

    # Explicit resolution succeeds
    content_ok, errs = apply_conflict_resolutions(
        res,
        [
            ConflictResolutionInput(
                conflict_id="c_edit_b",
                choice="custom",
                custom_block=DocumentBlockSchema(
                    block_id="b", kind="paragraph", text="Liability cap INR 4,500,000"
                ),
                reason="Compromise between buyer and seller",
            ),
            ConflictResolutionInput(
                conflict_id="c_del_c",
                choice="use_source",
                reason="Keep amended clause C",
            ),
        ],
    )
    assert not errs and content_ok is not None
    texts = [b.text for b in content_ok.blocks]
    assert "Liability cap INR 4,500,000" in texts
    assert "Clause C modified" in texts

    # Concurrent insertions at same anchor keep both deterministically (target then source).
    src_ins = StructuredContentSchema(
        blocks=[
            DocumentBlockSchema(block_id="a", kind="paragraph", text="Clause A"),
            DocumentBlockSchema(block_id="s1", kind="paragraph", text="Source insertion"),
            DocumentBlockSchema(block_id="b", kind="paragraph", text="Liability cap INR 3,000,000"),
            DocumentBlockSchema(block_id="c", kind="paragraph", text="Clause C"),
        ]
    )
    tgt_ins = StructuredContentSchema(
        blocks=[
            DocumentBlockSchema(block_id="a", kind="paragraph", text="Clause A"),
            DocumentBlockSchema(block_id="t1", kind="paragraph", text="Target insertion"),
            DocumentBlockSchema(block_id="b", kind="paragraph", text="Liability cap INR 3,000,000"),
            DocumentBlockSchema(block_id="c", kind="paragraph", text="Clause C"),
        ]
    )
    res_ins = three_way_merge(base, src_ins, tgt_ins)
    assert res_ins.status == "clean"
    assert len(res_ins.concurrent_insertions) == 1
    assert [b.block_id for b in res_ins.merged_content.blocks] == ["a", "t1", "s1", "b", "c"]

    # Ambiguous LCA (criss-cross merge DAG):
    #   root -> x, root -> y
    #   m1(parents: x, y), m2(parents: y, x)
    #   LCA(m1, m2) = {x, y} -> ambiguous!
    now = datetime.now(timezone.utc)
    def _rev(rid: str, p1: str | None, p2: str | None = None) -> DocumentRevision:
        return DocumentRevision(
            id=rid,
            editable_document_id="doc1",
            firm_id="FIRM-A",
            matter_id=SAHYADRI,
            revision_number=1,
            parent_revision_id=p1,
            second_parent_revision_id=p2,
            content_sha256="0" * 64,
            content_ciphertext_b64="x",
            content_nonce_b64="y",
            content_key_id="k",
            created_at=now,
        )

    dag = [
        _rev("root", None),
        _rev("x", "root"),
        _rev("y", "root"),
        _rev("m1", "x", "y"),
        _rev("m2", "y", "x"),
    ]
    lca = find_lowest_common_ancestor(dag, "m1", "m2")
    assert lca.status == "ambiguous"
    assert set(lca.candidates) == {"x", "y"}


def test_encryption_at_rest_and_aad_integrity(
    client: TestClient,
    db_session: Session,
    test_storage: EncryptedFileStorage,
) -> None:
    secret_comment = "CONFIDENTIAL_REVIEW_COMMENT_TOKEN_98765"
    secret_note = "CONFIDENTIAL_APPROVAL_NOTE_TOKEN_54321"
    secret_reason = "CONFIDENTIAL_MERGE_REASON_TOKEN_11223"

    doc = _make_doc(client, ARJUN)
    doc_id = doc["id"]
    rev1_id = doc["current_revision"]["id"]
    main_id = client.get(f"/api/v1/editable-documents/{doc_id}/branches").json()[0]["id"]
    feat = _create_branch(client, doc_id, "enc-check", rev1_id)

    # Create a genuine same-block edit conflict (b3 edited differently on both branches).
    feat_blocks = [
        {"block_id": "b1", "kind": "heading", "level": 1, "text": "1. Effective date"},
        {"block_id": "b2", "kind": "paragraph", "text": "Effective date is 15 June 2027."},
        {"block_id": "b3", "kind": "paragraph", "text": "Liability cap is INR 4,000,000."},
    ]
    feat_rev_id = _save_branch_rev(client, doc_id, feat["id"], rev1_id, feat_blocks, "Cap 4M")["revision"]["id"]

    main_blocks = [
        {"block_id": "b1", "kind": "heading", "level": 1, "text": "1. Effective date"},
        {"block_id": "b2", "kind": "paragraph", "text": "Effective date is 15 June 2027."},
        {"block_id": "b3", "kind": "paragraph", "text": "Liability cap is INR 5,000,000."},
    ]
    main_rev_id = _save_branch_rev(client, doc_id, main_id, rev1_id, main_blocks, "Cap 5M")["revision"]["id"]

    from app.services.editor import canonical_content_json, compute_content_sha256

    expected_resolved = StructuredContentSchema(
        blocks=[
            DocumentBlockSchema(block_id="b1", kind="heading", level=1, text="1. Effective date"),
            DocumentBlockSchema(block_id="b2", kind="paragraph", text="Effective date is 15 June 2027."),
            DocumentBlockSchema(block_id="b3", kind="paragraph", text="Liability cap is INR 4,000,000."),
        ]
    )
    resolved_sha = compute_content_sha256(canonical_content_json(expected_resolved))

    review = client.post(
        f"/api/v1/editable-documents/{doc_id}/reviews",
        json={
            "source_branch_id": feat["id"],
            "target_branch_id": main_id,
            "summary": "Encryption check",
            "submit_immediately": True,
        },
    ).json()

    login_as(client, KABIR)
    c_resp = client.post(
        f"/api/v1/reviews/{review['id']}/comments",
        json={"body": secret_comment},
    )
    assert c_resp.status_code == 201
    comment_id = c_resp.json()["id"]

    # Raw DB row must NOT contain plaintext comment.
    db_comment = db_session.get(ReviewComment, comment_id)
    assert db_comment is not None
    assert secret_comment not in db_comment.body_ciphertext_b64

    # Wrong AAD must fail GCM tag verification.
    with pytest.raises(StorageIntegrityError):
        test_storage.decrypt_scoped_text(
            db_comment.body_ciphertext_b64,
            nonce_b64=db_comment.body_nonce_b64,
            aad=review_comment_aad("wrong", review["id"], doc_id, SAHYADRI, "FIRM-A"),
        )

    login_as(client, MAYA)
    a_resp = client.post(
        f"/api/v1/reviews/{review['id']}/decision",
        json={
            "decision": "approved",
            "note": secret_note,
            "expected_source_revision_id": feat_rev_id,
            "expected_target_revision_id": main_rev_id,
            "expected_resolved_content_sha256": resolved_sha,
        },
    )
    assert a_resp.status_code == 201, a_resp.text
    approval_id = a_resp.json()["id"]
    db_approval = db_session.get(ReviewApproval, approval_id)
    assert db_approval is not None
    assert db_approval.note_ciphertext_b64 is not None
    assert secret_note not in db_approval.note_ciphertext_b64
    with pytest.raises(StorageIntegrityError):
        test_storage.decrypt_scoped_text(
            db_approval.note_ciphertext_b64,
            nonce_b64=db_approval.note_nonce_b64 or "",
            aad=review_approval_note_aad("wrong", review["id"], doc_id, SAHYADRI, "FIRM-A"),
        )

    # Genuine conflicting merge with resolution reason; confirm ciphertext at rest.
    m_resp = client.post(
        f"/api/v1/editable-documents/{doc_id}/merge",
        json={
            "source_branch_id": feat["id"],
            "target_branch_id": main_id,
            "review_request_id": review["id"],
            "expected_source_revision_id": feat_rev_id,
            "expected_target_revision_id": main_rev_id,
            "expected_common_ancestor_revision_id": rev1_id,
            "resolutions": [
                {"conflict_id": "c_edit_b3", "choice": "use_source", "reason": secret_reason}
            ],
        },
    )
    assert m_resp.status_code == 201, m_resp.text
    merge_id = m_resp.json()["merge_record"]["id"]
    db_merge = db_session.get(MergeRecord, merge_id)
    assert db_merge is not None
    assert db_merge.resolution_ciphertext_b64 is not None
    assert secret_reason not in db_merge.resolution_ciphertext_b64
    with pytest.raises(StorageIntegrityError):
        test_storage.decrypt_scoped_text(
            db_merge.resolution_ciphertext_b64,
            nonce_b64=db_merge.resolution_nonce_b64 or "",
            aad=merge_resolution_aad("wrong", doc_id, SAHYADRI, "FIRM-A"),
        )


def test_alembic_0005_upgrade_backfills_main_branch_and_triggers(tmp_path: Path, monkeypatch) -> None:
    db_path = tmp_path / "mig_0005.db"
    url = f"sqlite:///{db_path}"
    monkeypatch.setenv("VAIDH_DATABASE_URL", url)
    backend_dir = Path(__file__).resolve().parents[1]
    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    cfg.set_main_option("sqlalchemy.url", url)

    command.upgrade(cfg, "0004_editor_and_revisions")
    conn = sqlite3.connect(str(db_path))
    now = datetime.now(timezone.utc).isoformat()
    conn.execute("INSERT INTO firms (id, name, created_at) VALUES ('F1', 'Firm 1', ?)", (now,))
    conn.execute(
        "INSERT INTO matters (id, firm_id, name, description, status, created_at) VALUES ('M1', 'F1', 'Matter 1', '', 'active', ?)",
        (now,),
    )
    conn.execute(
        "INSERT INTO editable_documents (id, firm_id, matter_id, title, status, current_revision_id, current_revision_number, created_at, updated_at) VALUES ('D1', 'F1', 'M1', 'Doc 1', 'active', 'R1', 1, ?, ?)",
        (now, now),
    )
    conn.execute(
        "INSERT INTO document_revisions (id, editable_document_id, firm_id, matter_id, revision_number, change_summary, content_sha256, block_count, content_ciphertext_b64, content_nonce_b64, content_key_id, encryption_algorithm, metadata_json, created_at) VALUES ('R1', 'D1', 'F1', 'M1', 1, 'init', ?, 1, 'ct', 'nc', 'k1', 'AES-256-GCM', '{}', ?)",
        ("0" * 64, now),
    )
    conn.commit()
    conn.close()

    command.upgrade(cfg, "0005_branches_reviews_merges")
    conn = sqlite3.connect(str(db_path))
    row = conn.execute(
        "SELECT name, is_default, base_revision_id, head_revision_id FROM document_branches WHERE editable_document_id='D1'"
    ).fetchone()
    assert row is not None
    assert row[0] == "main"
    assert row[1] == 1
    assert row[2] == "R1"
    assert row[3] == "R1"

    # Immutability trigger on document_revisions still active after batch_alter_table!
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE document_revisions SET change_summary='tampered' WHERE id='R1'")
    conn.close()


# --- Corrective Pass Regression Tests (C1–C3, H1–H5, M1–M5, 0006 triggers) ---


def test_c1_main_save_after_branch_save_uses_global_revision_number(client: TestClient) -> None:
    doc = _make_doc(client, ARJUN)
    doc_id = doc["id"]
    rev1_id = doc["current_revision"]["id"]
    main_id = client.get(f"/api/v1/editable-documents/{doc_id}/branches").json()[0]["id"]
    feat = _create_branch(client, doc_id, "c1-feat", rev1_id)

    # Save revision 2 on feature branch.
    feat_blocks = [
        {"block_id": "b1", "kind": "heading", "level": 1, "text": "1. Effective date"},
        {"block_id": "b2", "kind": "paragraph", "text": "Effective date is 1 July 2027."},
        {"block_id": "b3", "kind": "paragraph", "text": "Liability cap is INR 3,000,000."},
    ]
    r2 = _save_branch_rev(client, doc_id, feat["id"], rev1_id, feat_blocks, "Feat rev 2")
    assert r2["revision"]["revision_number"] == 2

    # Save on main via Milestone 3 endpoint POST /editable-documents/{id}/revisions.
    main_blocks = [
        {"block_id": "b1", "kind": "heading", "level": 1, "text": "1. Effective date"},
        {"block_id": "b2", "kind": "paragraph", "text": "Effective date is 15 June 2027."},
        {"block_id": "b3", "kind": "paragraph", "text": "Liability cap is INR 4,000,000."},
    ]
    m3_save = client.post(
        f"/api/v1/editable-documents/{doc_id}/revisions",
        json={
            "base_revision_id": rev1_id,
            "content": {"blocks": main_blocks},
            "change_summary": "Main rev 3",
            "idempotency_key": "c1-main-save",
        },
    )
    assert m3_save.status_code == 201, m3_save.text
    rev3 = m3_save.json()["revision"]
    assert rev3["revision_number"] == 3

    # Verify both branch heads and document head are synchronized.
    doc_after = client.get(f"/api/v1/editable-documents/{doc_id}").json()
    assert doc_after["current_revision_id"] == rev3["id"]
    assert doc_after["current_revision_number"] == 3
    main_after = client.get(f"/api/v1/editable-documents/{doc_id}/branches/{main_id}").json()
    assert main_after["head_revision_id"] == rev3["id"]
    assert main_after["head_revision_number"] == 3
    feat_after = client.get(f"/api/v1/editable-documents/{doc_id}/branches/{feat['id']}").json()
    assert feat_after["head_revision_id"] == r2["revision"]["id"]
    assert feat_after["head_revision_number"] == 2


def test_c2_inactive_branches_rejected_across_review_and_merge(
    client: TestClient,
    db_session: Session,
) -> None:
    doc = _make_doc(client, ARJUN)
    doc_id = doc["id"]
    rev1_id = doc["current_revision"]["id"]
    main_id = client.get(f"/api/v1/editable-documents/{doc_id}/branches").json()[0]["id"]
    b_src = _create_branch(client, doc_id, "c2-src", rev1_id)
    b_arch = _create_branch(client, doc_id, "c2-archived", rev1_id)

    # Mark b_arch as archived directly in DB.
    row = db_session.get(DocumentBranch, b_arch["id"])
    assert row is not None
    row.status = "archived"
    db_session.commit()

    # Inactive target rejected in review creation.
    r_tgt = client.post(
        f"/api/v1/editable-documents/{doc_id}/reviews",
        json={"source_branch_id": b_src["id"], "target_branch_id": b_arch["id"], "summary": "bad tgt"},
    )
    assert r_tgt.status_code == 409
    assert r_tgt.json()["error"]["code"] == "branch_not_active"

    # Inactive source rejected in review creation.
    r_src = client.post(
        f"/api/v1/editable-documents/{doc_id}/reviews",
        json={"source_branch_id": b_arch["id"], "target_branch_id": main_id, "summary": "bad src"},
    )
    assert r_src.status_code == 409
    assert r_src.json()["error"]["code"] == "branch_not_active"

    # Inactive branch rejected in merge preview.
    pv = client.get(
        f"/api/v1/editable-documents/{doc_id}/merge-preview",
        params={"source_branch_id": b_src["id"], "target_branch_id": b_arch["id"]},
    )
    assert pv.status_code == 409
    assert pv.json()["error"]["code"] == "branch_not_active"

    # Inactive branch rejected on edit.
    ed = client.post(
        f"/api/v1/editable-documents/{doc_id}/branches/{b_arch['id']}/revisions",
        json={"base_revision_id": rev1_id, "content": doc["current_revision"]["content"]},
    )
    assert ed.status_code == 409
    assert ed.json()["error"]["code"] == "branch_not_active"


def test_h2_h3_h4_merge_idempotency_clean_resolutions_and_approval_hash(client: TestClient) -> None:
    from app.services.editor import canonical_content_json, compute_content_sha256

    doc = _make_doc(client, ARJUN)
    doc_id = doc["id"]
    rev1_id = doc["current_revision"]["id"]
    main_id = client.get(f"/api/v1/editable-documents/{doc_id}/branches").json()[0]["id"]
    clean_b = _create_branch(client, doc_id, "h3-clean", rev1_id)

    # Clean merge rejects spurious resolutions (H3).
    clean_rev = client.post(
        f"/api/v1/editable-documents/{doc_id}/reviews",
        json={
            "source_branch_id": clean_b["id"],
            "target_branch_id": main_id,
            "summary": "Clean review",
            "submit_immediately": True,
        },
    ).json()
    login_as(client, MAYA)
    assert (
        client.post(
            f"/api/v1/reviews/{clean_rev['id']}/decision",
            json={
                "decision": "approved",
                "expected_source_revision_id": rev1_id,
                "expected_target_revision_id": rev1_id,
            },
        ).status_code
        == 201
    )
    bad_clean = client.post(
        f"/api/v1/editable-documents/{doc_id}/merge",
        json={
            "source_branch_id": clean_b["id"],
            "target_branch_id": main_id,
            "review_request_id": clean_rev["id"],
            "expected_source_revision_id": rev1_id,
            "expected_target_revision_id": rev1_id,
            "expected_common_ancestor_revision_id": rev1_id,
            "resolutions": [{"conflict_id": "fake", "choice": "use_source", "reason": "nope"}],
        },
    )
    assert bad_clean.status_code == 409
    assert bad_clean.json()["error"]["code"] == "unexpected_resolutions"

    # Conflicting merge requires expected_resolved_content_sha256 on approval (H4).
    login_as(client, ARJUN)
    c_branch = _create_branch(client, doc_id, "h4-conflict", rev1_id)
    src_rev_id = _save_branch_rev(
        client,
        doc_id,
        c_branch["id"],
        rev1_id,
        [
            {"block_id": "b1", "kind": "heading", "level": 1, "text": "1. Effective date"},
            {"block_id": "b2", "kind": "paragraph", "text": "Effective date is 15 June 2027."},
            {"block_id": "b3", "kind": "paragraph", "text": "Liability cap is INR 4,000,000."},
        ],
        "4M",
    )["revision"]["id"]
    tgt_rev_id = _save_branch_rev(
        client,
        doc_id,
        main_id,
        rev1_id,
        [
            {"block_id": "b1", "kind": "heading", "level": 1, "text": "1. Effective date"},
            {"block_id": "b2", "kind": "paragraph", "text": "Effective date is 15 June 2027."},
            {"block_id": "b3", "kind": "paragraph", "text": "Liability cap is INR 5,000,000."},
        ],
        "5M",
    )["revision"]["id"]
    c_review = client.post(
        f"/api/v1/editable-documents/{doc_id}/reviews",
        json={
            "source_branch_id": c_branch["id"],
            "target_branch_id": main_id,
            "summary": "Conflict review",
            "submit_immediately": True,
        },
    ).json()

    login_as(client, MAYA)
    no_hash = client.post(
        f"/api/v1/reviews/{c_review['id']}/decision",
        json={
            "decision": "approved",
            "expected_source_revision_id": src_rev_id,
            "expected_target_revision_id": tgt_rev_id,
        },
    )
    assert no_hash.status_code == 409
    assert no_hash.json()["error"]["code"] == "resolved_content_hash_required"

    # Approve specifically the `use_source` (4M) outcome.
    resolved_src = StructuredContentSchema(
        blocks=[
            DocumentBlockSchema(block_id="b1", kind="heading", level=1, text="1. Effective date"),
            DocumentBlockSchema(block_id="b2", kind="paragraph", text="Effective date is 15 June 2027."),
            DocumentBlockSchema(block_id="b3", kind="paragraph", text="Liability cap is INR 4,000,000."),
        ]
    )
    approved_sha = compute_content_sha256(canonical_content_json(resolved_src))
    assert (
        client.post(
            f"/api/v1/reviews/{c_review['id']}/decision",
            json={
                "decision": "approved",
                "expected_source_revision_id": src_rev_id,
                "expected_target_revision_id": tgt_rev_id,
                "expected_resolved_content_sha256": approved_sha,
            },
        ).status_code
        == 201
    )

    # Attempt merge with `use_target` (5M) instead of approved `use_source` (4M) -> rejected!
    mismatch = client.post(
        f"/api/v1/editable-documents/{doc_id}/merge",
        json={
            "source_branch_id": c_branch["id"],
            "target_branch_id": main_id,
            "review_request_id": c_review["id"],
            "expected_source_revision_id": src_rev_id,
            "expected_target_revision_id": tgt_rev_id,
            "expected_common_ancestor_revision_id": rev1_id,
            "resolutions": [{"conflict_id": "c_edit_b3", "choice": "use_target", "reason": "sneak 5M"}],
            "idempotency_key": "h2-idem-1",
        },
    )
    assert mismatch.status_code == 409
    assert mismatch.json()["error"]["code"] == "approval_content_mismatch"

    # Merge with approved `use_source` (4M) succeeds.
    ok = client.post(
        f"/api/v1/editable-documents/{doc_id}/merge",
        json={
            "source_branch_id": c_branch["id"],
            "target_branch_id": main_id,
            "review_request_id": c_review["id"],
            "expected_source_revision_id": src_rev_id,
            "expected_target_revision_id": tgt_rev_id,
            "expected_common_ancestor_revision_id": rev1_id,
            "resolutions": [{"conflict_id": "c_edit_b3", "choice": "use_source", "reason": "ok 4M"}],
            "idempotency_key": "h2-idem-1",
        },
    )
    assert ok.status_code == 201, ok.text

    # Reusing idempotency key with changed resolutions or ancestor returns 409 (H2).
    bad_res = client.post(
        f"/api/v1/editable-documents/{doc_id}/merge",
        json={
            "source_branch_id": c_branch["id"],
            "target_branch_id": main_id,
            "review_request_id": c_review["id"],
            "expected_source_revision_id": src_rev_id,
            "expected_target_revision_id": tgt_rev_id,
            "expected_common_ancestor_revision_id": rev1_id,
            "resolutions": [{"conflict_id": "c_edit_b3", "choice": "use_target", "reason": "changed"}],
            "idempotency_key": "h2-idem-1",
        },
    )
    assert bad_res.status_code == 409
    assert bad_res.json()["error"]["code"] == "idempotency_key_mismatch"

    bad_anc = client.post(
        f"/api/v1/editable-documents/{doc_id}/merge",
        json={
            "source_branch_id": c_branch["id"],
            "target_branch_id": main_id,
            "review_request_id": c_review["id"],
            "expected_source_revision_id": src_rev_id,
            "expected_target_revision_id": tgt_rev_id,
            "expected_common_ancestor_revision_id": src_rev_id,
            "resolutions": [{"conflict_id": "c_edit_b3", "choice": "use_source", "reason": "ok 4M"}],
            "idempotency_key": "h2-idem-1",
        },
    )
    assert bad_anc.status_code == 409
    assert bad_anc.json()["error"]["code"] == "idempotency_key_mismatch"


def test_h5_and_m5_custom_reorder_preserves_insertion_anchors_and_validates_block_ids() -> None:
    base = StructuredContentSchema(
        blocks=[
            DocumentBlockSchema(block_id="A", kind="paragraph", text="Block A"),
            DocumentBlockSchema(block_id="B", kind="paragraph", text="Block B"),
            DocumentBlockSchema(block_id="C", kind="paragraph", text="Block C"),
        ]
    )
    # Source moves B before A AND inserts S_after_A immediately after A.
    source = StructuredContentSchema(
        blocks=[
            DocumentBlockSchema(block_id="B", kind="paragraph", text="Block B"),
            DocumentBlockSchema(block_id="A", kind="paragraph", text="Block A"),
            DocumentBlockSchema(block_id="S_after_A", kind="paragraph", text="Inserted after A"),
            DocumentBlockSchema(block_id="C", kind="paragraph", text="Block C"),
        ]
    )
    # Target reorders differently (C before A before B) -> reorder_conflict.
    target = StructuredContentSchema(
        blocks=[
            DocumentBlockSchema(block_id="C", kind="paragraph", text="Block C"),
            DocumentBlockSchema(block_id="A", kind="paragraph", text="Block A"),
            DocumentBlockSchema(block_id="B", kind="paragraph", text="Block B"),
        ]
    )
    res = three_way_merge(base, source, target)
    assert res.status == "conflicts"
    assert any(c.conflict_id == "c_reorder" for c in res.conflicts)

    # Duplicate/missing block IDs rejected.
    bad, errs = apply_conflict_resolutions(
        res,
        [ConflictResolutionInput(conflict_id="c_reorder", choice="custom", custom_order=["A", "A", "B"])],
    )
    assert bad is None and errs

    # Valid custom order keeps S_after_A immediately after A!
    ok, errs = apply_conflict_resolutions(
        res,
        [ConflictResolutionInput(conflict_id="c_reorder", choice="custom", custom_order=["C", "B", "A"])],
    )
    assert not errs and ok is not None
    assert [b.block_id for b in ok.blocks] == ["C", "B", "A", "S_after_A"]

    # M5: custom_block with mismatched block_id rejected.
    src_edit = StructuredContentSchema(
        blocks=[
            DocumentBlockSchema(block_id="A", kind="paragraph", text="A src"),
            DocumentBlockSchema(block_id="B", kind="paragraph", text="Block B"),
            DocumentBlockSchema(block_id="C", kind="paragraph", text="Block C"),
        ]
    )
    tgt_edit = StructuredContentSchema(
        blocks=[
            DocumentBlockSchema(block_id="A", kind="paragraph", text="A tgt"),
            DocumentBlockSchema(block_id="B", kind="paragraph", text="Block B"),
            DocumentBlockSchema(block_id="C", kind="paragraph", text="Block C"),
        ]
    )
    res2 = three_way_merge(base, src_edit, tgt_edit)
    bad_id, errs = apply_conflict_resolutions(
        res2,
        [
            ConflictResolutionInput(
                conflict_id="c_edit_A",
                choice="custom",
                custom_block=DocumentBlockSchema(block_id="WRONG_ID", kind="paragraph", text="Custom"),
            )
        ],
    )
    assert bad_id is None and any("must match 'A'" in e for e in errs)


def test_m3_review_idempotency_mismatch_and_direct_cross_firm_gets(client: TestClient) -> None:
    doc = _make_doc(client, ARJUN)
    doc_id = doc["id"]
    rev1_id = doc["current_revision"]["id"]
    main_id = client.get(f"/api/v1/editable-documents/{doc_id}/branches").json()[0]["id"]
    feat1 = _create_branch(client, doc_id, "m3-f1", rev1_id)
    feat2 = _create_branch(client, doc_id, "m3-f2", rev1_id)

    r1 = client.post(
        f"/api/v1/editable-documents/{doc_id}/reviews",
        json={
            "source_branch_id": feat1["id"],
            "target_branch_id": main_id,
            "summary": "First",
            "idempotency_key": "rev-idem-1",
        },
    )
    assert r1.status_code == 201
    # Reusing key with different source branch -> 409 mismatch.
    r_bad = client.post(
        f"/api/v1/editable-documents/{doc_id}/reviews",
        json={
            "source_branch_id": feat2["id"],
            "target_branch_id": main_id,
            "summary": "First",
            "idempotency_key": "rev-idem-1",
        },
    )
    assert r_bad.status_code == 409
    assert r_bad.json()["error"]["code"] == "idempotency_key_mismatch"

    # Cross-firm direct GETs all return non-leaking 404.
    login_as(client, LEENA)
    assert client.get(f"/api/v1/editable-documents/{doc_id}/branches/{feat1['id']}").status_code == 404
    assert client.get(f"/api/v1/editable-documents/{doc_id}/branches/{feat1['id']}/revisions").status_code == 404
    assert (
        client.get(
            f"/api/v1/editable-documents/{doc_id}/merge-preview",
            params={"source_branch_id": feat1["id"], "target_branch_id": main_id},
        ).status_code
        == 404
    )
    assert client.get(f"/api/v1/editable-documents/{doc_id}/merges").status_code == 404


def test_sequential_multi_merge_uses_updated_lca(client: TestClient) -> None:
    doc = _make_doc(client, ARJUN)
    doc_id = doc["id"]
    rev1_id = doc["current_revision"]["id"]
    main_id = client.get(f"/api/v1/editable-documents/{doc_id}/branches").json()[0]["id"]

    # Merge 1: feat1 -> main
    feat1 = _create_branch(client, doc_id, "seq-1", rev1_id)
    f1_rev = _save_branch_rev(
        client,
        doc_id,
        feat1["id"],
        rev1_id,
        [
            {"block_id": "b1", "kind": "heading", "level": 1, "text": "1. Effective date"},
            {"block_id": "b2", "kind": "paragraph", "text": "Effective date is 1 July 2027."},
            {"block_id": "b3", "kind": "paragraph", "text": "Liability cap is INR 3,000,000."},
        ],
    )["revision"]["id"]
    r1 = client.post(
        f"/api/v1/editable-documents/{doc_id}/reviews",
        json={"source_branch_id": feat1["id"], "target_branch_id": main_id, "submit_immediately": True},
    ).json()
    login_as(client, MAYA)
    assert (
        client.post(
            f"/api/v1/reviews/{r1['id']}/decision",
            json={
                "decision": "approved",
                "expected_source_revision_id": f1_rev,
                "expected_target_revision_id": rev1_id,
            },
        ).status_code
        == 201
    )
    m1 = client.post(
        f"/api/v1/editable-documents/{doc_id}/merge",
        json={
            "source_branch_id": feat1["id"],
            "target_branch_id": main_id,
            "review_request_id": r1["id"],
            "expected_source_revision_id": f1_rev,
            "expected_target_revision_id": rev1_id,
            "expected_common_ancestor_revision_id": rev1_id,
        },
    ).json()
    m1_rev_id = m1["merged_revision"]["id"]

    # Branch feat2 from the Merge 1 revision, edit both, and confirm LCA is m1_rev_id!
    login_as(client, ARJUN)
    feat2 = _create_branch(client, doc_id, "seq-2", m1_rev_id)
    _save_branch_rev(
        client,
        doc_id,
        feat2["id"],
        m1_rev_id,
        [
            {"block_id": "b1", "kind": "heading", "level": 1, "text": "1. Effective date"},
            {"block_id": "b2", "kind": "paragraph", "text": "Effective date is 1 July 2027."},
            {"block_id": "b3", "kind": "paragraph", "text": "Liability cap is INR 3,000,000."},
            {"block_id": "b4", "kind": "paragraph", "text": "Notice 30 days."},
        ],
    )
    pv2 = client.get(
        f"/api/v1/editable-documents/{doc_id}/merge-preview",
        params={"source_branch_id": feat2["id"], "target_branch_id": main_id},
    ).json()
    assert pv2["status"] == "clean"
    assert pv2["common_ancestor_revision_id"] == m1_rev_id


def test_alembic_0006_upgrade_and_all_immutability_triggers(tmp_path: Path, monkeypatch) -> None:
    db_path = tmp_path / "mig_0006.db"
    url = f"sqlite:///{db_path}"
    monkeypatch.setenv("VAIDH_DATABASE_URL", url)
    backend_dir = Path(__file__).resolve().parents[1]
    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    cfg.set_main_option("sqlalchemy.url", url)

    command.upgrade(cfg, "0005_branches_reviews_merges")
    conn = sqlite3.connect(str(db_path))
    now = datetime.now(timezone.utc).isoformat()
    conn.execute("INSERT INTO firms (id, name, created_at) VALUES ('F1', 'Firm 1', ?)", (now,))
    conn.execute(
        "INSERT INTO matters (id, firm_id, name, description, status, created_at) VALUES ('M1', 'F1', 'Matter 1', '', 'active', ?)",
        (now,),
    )
    conn.execute(
        "INSERT INTO editable_documents (id, firm_id, matter_id, title, status, current_revision_id, current_revision_number, created_at, updated_at) VALUES ('D1', 'F1', 'M1', 'Doc 1', 'active', 'R1', 1, ?, ?)",
        (now, now),
    )
    conn.execute(
        "INSERT INTO document_revisions (id, editable_document_id, firm_id, matter_id, revision_number, change_summary, content_sha256, block_count, content_ciphertext_b64, content_nonce_b64, content_key_id, encryption_algorithm, metadata_json, created_at) VALUES ('R1', 'D1', 'F1', 'M1', 1, 'init', ?, 1, 'ct', 'nc', 'k1', 'AES-256-GCM', '{}', ?)",
        ("0" * 64, now),
    )
    conn.execute(
        "INSERT INTO document_branches (id, editable_document_id, firm_id, matter_id, name, name_normalized, is_default, base_revision_id, head_revision_id, head_revision_number, status, created_at, updated_at) VALUES ('B1', 'D1', 'F1', 'M1', 'main', 'main', 1, 'R1', 'R1', 1, 'active', ?, ?)",
        (now, now),
    )
    conn.execute(
        "INSERT INTO review_requests (id, editable_document_id, firm_id, matter_id, source_branch_id, target_branch_id, source_revision_id, target_revision_id, status, summary, created_at, updated_at) VALUES ('RR1', 'D1', 'F1', 'M1', 'B1', 'B1', 'R1', 'R1', 'approved', '', ?, ?)",
        (now, now),
    )
    conn.execute(
        "INSERT INTO review_approvals (id, review_request_id, editable_document_id, firm_id, matter_id, source_revision_id, target_revision_id, decision, encryption_algorithm, created_at) VALUES ('A1', 'RR1', 'D1', 'F1', 'M1', 'R1', 'R1', 'approved', 'AES-256-GCM', ?)",
        (now,),
    )
    conn.execute(
        "INSERT INTO merge_records (id, editable_document_id, firm_id, matter_id, source_branch_id, target_branch_id, review_request_id, approval_id, common_ancestor_revision_id, source_revision_id, target_revision_id, merged_revision_id, conflict_count, encryption_algorithm, created_at) VALUES ('MR1', 'D1', 'F1', 'M1', 'B1', 'B1', 'RR1', 'A1', 'R1', 'R1', 'R1', 'R1', 0, 'AES-256-GCM', ?)",
        (now,),
    )
    conn.commit()
    conn.close()

    command.upgrade(cfg, "0006_m4_corrective_integrity")
    conn = sqlite3.connect(str(db_path))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE document_revisions SET change_summary='x' WHERE id='R1'")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE review_approvals SET decision='changes_requested' WHERE id='A1'")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE merge_records SET conflict_count=9 WHERE id='MR1'")
    conn.close()


def test_merge_preview_post_returns_exact_resolved_sha256_for_conflicts(client: TestClient) -> None:
    doc = _make_doc(
        client,
        ARJUN,
        blocks=[{"block_id": "b1", "kind": "paragraph", "level": None, "text": "Base clause wording."}],
    )
    doc_id = doc["id"]
    base_rev_id = doc["current_revision"]["id"]
    main_branch_id = client.get(f"/api/v1/editable-documents/{doc_id}/branches").json()[0]["id"]

    feat = _create_branch(client, doc_id, "conflict-preview-feat", base_rev_id)
    feat_id = feat["id"]

    # Diverge both branches on block b1 to create a same_block_edit conflict.
    main_save = _save_branch_rev(
        client,
        doc_id,
        main_branch_id,
        base_rev_id=base_rev_id,
        blocks=[{"block_id": "b1", "kind": "paragraph", "level": None, "text": "Target clause wording."}],
        summary="Main edit",
        idem_key="mp-main-1",
    )
    feat_save = _save_branch_rev(
        client,
        doc_id,
        feat_id,
        base_rev_id=base_rev_id,
        blocks=[{"block_id": "b1", "kind": "paragraph", "level": None, "text": "Source clause wording."}],
        summary="Feature edit",
        idem_key="mp-feat-1",
    )

    # GET preview has conflicts and therefore no resolved hash yet.
    get_resp = client.get(
        f"/api/v1/editable-documents/{doc_id}/merge-preview",
        params={"source_branch_id": feat_id, "target_branch_id": main_branch_id},
    )
    assert get_resp.status_code == 200
    get_data = get_resp.json()
    assert get_data["status"] == "conflicts"
    assert get_data["merged_content_sha256"] is None
    assert len(get_data["conflicts"]) == 1
    conflict_id = get_data["conflicts"][0]["conflict_id"]

    resolutions = [
        {
            "conflict_id": conflict_id,
            "choice": "custom",
            "custom_block": {
                "block_id": "b1",
                "kind": "paragraph",
                "level": None,
                "text": "Agreed combined clause wording.",
            },
            "reason": "Partner agreed on hybrid wording",
        }
    ]

    # POST preview computes the exact resolved SHA-256.
    post_resp = client.post(
        f"/api/v1/editable-documents/{doc_id}/merge-preview",
        json={
            "source_branch_id": feat_id,
            "target_branch_id": main_branch_id,
            "resolutions": resolutions,
        },
    )
    assert post_resp.status_code == 200
    post_data = post_resp.json()
    assert post_data["status"] == "conflicts"
    resolved_sha = post_data["merged_content_sha256"]
    assert isinstance(resolved_sha, str) and len(resolved_sha) == 64
    assert post_data["merged_content"]["blocks"][0]["text"] == "Agreed combined clause wording."

    # Submit review as Arjun.
    review = client.post(
        f"/api/v1/editable-documents/{doc_id}/reviews",
        json={
            "source_branch_id": feat_id,
            "target_branch_id": main_branch_id,
            "summary": "Conflict resolution review",
            "submit_immediately": True,
            "idempotency_key": "mp-rev-1",
        },
    )
    assert review.status_code == 201
    review_id = review.json()["id"]

    # Switch to partner Maya for approval & merge.
    login_as(client, MAYA)

    # Backend still enforces hash presence and exact match.
    missing_hash = client.post(
        f"/api/v1/reviews/{review_id}/decision",
        json={
            "decision": "approved",
            "note": "No hash",
            "expected_source_revision_id": feat_save["revision"]["id"],
            "expected_target_revision_id": main_save["revision"]["id"],
            "idempotency_key": "mp-app-missing",
        },
    )
    assert missing_hash.status_code == 409
    assert missing_hash.json()["error"]["code"] == "resolved_content_hash_required"

    approved = client.post(
        f"/api/v1/reviews/{review_id}/decision",
        json={
            "decision": "approved",
            "note": "Approved exact wording",
            "expected_source_revision_id": feat_save["revision"]["id"],
            "expected_target_revision_id": main_save["revision"]["id"],
            "expected_resolved_content_sha256": resolved_sha,
            "idempotency_key": "mp-app-ok",
        },
    )
    assert approved.status_code == 201
    assert approved.json()["resolved_content_sha256"] == resolved_sha

    # Merge succeeds using the exact same resolutions.
    merged = client.post(
        f"/api/v1/editable-documents/{doc_id}/merge",
        json={
            "source_branch_id": feat_id,
            "target_branch_id": main_branch_id,
            "review_request_id": review_id,
            "expected_source_revision_id": feat_save["revision"]["id"],
            "expected_target_revision_id": main_save["revision"]["id"],
            "expected_common_ancestor_revision_id": base_rev_id,
            "resolutions": resolutions,
            "change_summary": "Merge resolved wording",
            "idempotency_key": "mp-merge-1",
        },
    )
    assert merged.status_code == 201
    assert merged.json()["merged_revision"]["content_sha256"] == resolved_sha

