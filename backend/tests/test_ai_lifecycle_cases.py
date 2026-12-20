"""Tests covering all 8 authoritative sample_data/ai_cases.json scenarios."""

from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.matter import MatterMembership
from tests.conftest import login_as

ARJUN = "arjun@mehtarao.example"
MAYA = "maya@mehtarao.example"
MATTER_ID = "A-ACQ-001"
ORIGINAL_SENTENCE = "The Seller’s aggregate liability under this agreement shall not exceed INR 3,000,000."
PROPOSED_SENTENCE = "The Seller’s total liability under this agreement is limited to INR 3,000,000."


def _create_draft_and_branch(client: TestClient) -> tuple[str, str, str, str]:
    login_as(client, ARJUN)
    resp = client.post(
        f"/api/v1/matters/{MATTER_ID}/editable-documents",
        json={
            "title": "Sahyadri Acquisition Agreement v1",
            "change_summary": "Initial test draft",
            "content": {
                "blocks": [
                    {"block_id": "blk_1", "kind": "heading", "level": 1, "text": "2. Liability cap"},
                    {"block_id": "blk_2", "kind": "paragraph", "text": ORIGINAL_SENTENCE},
                ]
            },
        },
    )
    assert resp.status_code == 201, resp.text
    doc = resp.json()
    doc_id = doc["id"]
    rev_id = doc["current_revision_id"]

    branches_resp = client.get(f"/api/v1/editable-documents/{doc_id}/branches")
    assert branches_resp.status_code == 200, branches_resp.text
    branch_id = branches_resp.json()[0]["id"]
    return doc_id, branch_id, rev_id, "blk_2"


def test_ai_case_normal_accept_reject_and_undo(client: TestClient) -> None:
    doc_id, branch_id, rev_id, blk_id = _create_draft_and_branch(client)

    # Queue request
    req_resp = client.post(
        f"/api/v1/editable-documents/{doc_id}/ai/requests",
        json={
            "branch_id": branch_id,
            "base_revision_id": rev_id,
            "action": "rewrite_text",
            "selected_block_ids": [blk_id],
            "instruction": "Make this clause clearer without changing the liability amount.",
            "execute_immediately": False,
        },
    )
    assert req_resp.status_code == 201, req_resp.text
    req = req_resp.json()
    assert req["status"] == "queued"

    # Deliver proposal
    deliv = client.post(
        f"/api/v1/ai/requests/{req['id']}/deliver",
        json={"proposed_text": PROPOSED_SENTENCE},
    )
    assert deliv.status_code == 200, deliv.text
    assert deliv.json()["request"]["status"] == "waiting_for_review"
    sug = deliv.json()["suggestion"]
    assert sug["decision"] == "pending"

    # Document must still be unchanged before explicit human acceptance
    doc_before = client.get(f"/api/v1/editable-documents/{doc_id}").json()
    assert doc_before["current_revision_id"] == rev_id

    # Accept creates exactly one new normal revision
    acc = client.post(
        f"/api/v1/ai/suggestions/{sug['id']}/accept",
        json={"accept_idempotency_key": "idem-normal-1"},
    )
    assert acc.status_code == 200, acc.text
    assert acc.json()["replayed"] is False
    assert acc.json()["revision_number"] == 2

    doc_after = client.get(f"/api/v1/editable-documents/{doc_id}").json()
    assert doc_after["current_revision_id"] == acc.json()["revision_id"]
    blocks_after = doc_after["current_revision"]["content"]["blocks"]
    assert blocks_after[1]["text"] == PROPOSED_SENTENCE

    # Undo creates revision 3 restoring original text (never deletes rev 2)
    undo = client.post(f"/api/v1/ai/suggestions/{sug['id']}/undo", json={})
    assert undo.status_code == 200, undo.text
    assert undo.json()["undo_revision_number"] == 3
    doc_undone = client.get(f"/api/v1/editable-documents/{doc_id}").json()
    assert doc_undone["current_revision"]["content"]["blocks"][1]["text"] == ORIGINAL_SENTENCE

    # Reject flow leaves document unchanged
    req2 = client.post(
        f"/api/v1/editable-documents/{doc_id}/ai/requests",
        json={
            "branch_id": branch_id,
            "base_revision_id": doc_undone["current_revision_id"],
            "action": "rewrite_text",
            "selected_block_ids": [blk_id],
            "instruction": "Try again",
            "execute_immediately": True,
        },
    ).json()
    sug2 = req2["suggestions"][0]
    rej = client.post(f"/api/v1/ai/suggestions/{sug2['id']}/reject", json={"reason": "Not needed"})
    assert rej.status_code == 200
    assert rej.json()["decision"] == "rejected"
    assert client.get(f"/api/v1/editable-documents/{doc_id}").json()["current_revision_number"] == 3


def test_ai_case_delayed_result_rejected_as_stale(client: TestClient) -> None:
    doc_id, branch_id, rev_id, blk_id = _create_draft_and_branch(client)

    req = client.post(
        f"/api/v1/editable-documents/{doc_id}/ai/requests",
        json={
            "branch_id": branch_id,
            "base_revision_id": rev_id,
            "action": "rewrite_text",
            "selected_block_ids": [blk_id],
            "execute_immediately": False,
        },
    ).json()

    # Edit and save the sentence BEFORE the delayed AI reply arrives
    save_resp = client.post(
        f"/api/v1/editable-documents/{doc_id}/branches/{branch_id}/revisions",
        json={
            "base_revision_id": rev_id,
            "change_summary": "Manual lawyer edit",
            "content": {
                "blocks": [
                    {"block_id": "blk_1", "kind": "heading", "level": 1, "text": "2. Liability cap"},
                    {"block_id": "blk_2", "kind": "paragraph", "text": "Liability cap updated manually to INR 4,000,000."},
                ]
            },
        },
    )
    assert save_resp.status_code == 201, save_resp.text

    # Now deliver the earlier reply
    deliv = client.post(
        f"/api/v1/ai/requests/{req['id']}/deliver",
        json={"proposed_text": PROPOSED_SENTENCE},
    ).json()
    sug = deliv["suggestion"]
    assert sug["is_stale"] is True
    assert sug["decision"] == "stale"

    # Attempt to accept must return 409 Conflict and NOT overwrite newer draft
    acc = client.post(f"/api/v1/ai/suggestions/{sug['id']}/accept", json={})
    assert acc.status_code == 409
    assert acc.json()["error"]["code"] == "ai_suggestion_stale"

    latest = client.get(f"/api/v1/editable-documents/{doc_id}").json()
    assert latest["current_revision"]["content"]["blocks"][1]["text"] == (
        "Liability cap updated manually to INR 4,000,000."
    )


def test_ai_case_duplicate_result_and_repeat_accept(client: TestClient) -> None:
    doc_id, branch_id, rev_id, blk_id = _create_draft_and_branch(client)

    req = client.post(
        f"/api/v1/editable-documents/{doc_id}/ai/requests",
        json={
            "branch_id": branch_id,
            "base_revision_id": rev_id,
            "action": "rewrite_text",
            "selected_block_ids": [blk_id],
            "execute_immediately": False,
        },
    ).json()

    d1 = client.post(
        f"/api/v1/ai/requests/{req['id']}/deliver",
        json={"delivery_idempotency_key": "dup-key-1", "proposed_text": PROPOSED_SENTENCE},
    ).json()
    d2 = client.post(
        f"/api/v1/ai/requests/{req['id']}/deliver",
        json={"delivery_idempotency_key": "dup-key-1", "proposed_text": PROPOSED_SENTENCE},
    ).json()
    assert d1["replayed"] is False
    assert d2["replayed"] is True
    assert d1["suggestion"]["id"] == d2["suggestion"]["id"]

    a1 = client.post(
        f"/api/v1/ai/suggestions/{d1['suggestion']['id']}/accept",
        json={"accept_idempotency_key": "acc-dup-1"},
    ).json()
    a2 = client.post(
        f"/api/v1/ai/suggestions/{d1['suggestion']['id']}/accept",
        json={"accept_idempotency_key": "acc-dup-1"},
    ).json()
    assert a1["replayed"] is False
    assert a2["replayed"] is True
    assert a1["revision_id"] == a2["revision_id"]
    assert client.get(f"/api/v1/editable-documents/{doc_id}").json()["current_revision_number"] == 2


def test_ai_case_cancelled_request_ignores_late_reply(client: TestClient) -> None:
    doc_id, branch_id, rev_id, blk_id = _create_draft_and_branch(client)

    req = client.post(
        f"/api/v1/editable-documents/{doc_id}/ai/requests",
        json={
            "branch_id": branch_id,
            "base_revision_id": rev_id,
            "action": "rewrite_text",
            "selected_block_ids": [blk_id],
            "execute_immediately": False,
        },
    ).json()

    cancel = client.post(f"/api/v1/ai/requests/{req['id']}/cancel")
    assert cancel.status_code == 200
    assert cancel.json()["status"] == "cancelled"

    deliv = client.post(
        f"/api/v1/ai/requests/{req['id']}/deliver",
        json={"proposed_text": PROPOSED_SENTENCE},
    ).json()
    assert deliv["suggestion"] is None
    assert deliv["reason"] == "request_cancelled"
    assert client.get(f"/api/v1/editable-documents/{doc_id}").json()["current_revision_id"] == rev_id


def test_ai_case_retry_old_reply_fenced_by_attempt_id(client: TestClient) -> None:
    doc_id, branch_id, rev_id, blk_id = _create_draft_and_branch(client)

    req = client.post(
        f"/api/v1/editable-documents/{doc_id}/ai/requests",
        json={
            "branch_id": branch_id,
            "base_revision_id": rev_id,
            "action": "rewrite_text",
            "selected_block_ids": [blk_id],
            "execute_immediately": False,
        },
    ).json()
    attempt_1_id = req["active_attempt_id"]

    # Cancel attempt 1 (matching sample_data/ai_cases.json RETRY_OLD_REPLY steps)
    assert client.post(f"/api/v1/ai/requests/{req['id']}/cancel").status_code == 200

    # Retry starts attempt 2
    retried = client.post(f"/api/v1/ai/requests/{req['id']}/retry").json()
    attempt_2_id = retried["active_attempt_id"]
    assert attempt_2_id != attempt_1_id
    assert retried["active_attempt_number"] == 2

    # Late delivery of attempt 1 must be fenced off
    old_deliv = client.post(
        f"/api/v1/ai/requests/{req['id']}/deliver",
        json={"attempt_id": attempt_1_id, "proposed_text": "Stale attempt 1 text"},
    ).json()
    assert old_deliv["suggestion"] is None
    assert old_deliv["reason"] == "superseded_attempt"

    # Attempt 2 reply succeeds cleanly
    new_deliv = client.post(
        f"/api/v1/ai/requests/{req['id']}/deliver",
        json={"attempt_id": attempt_2_id, "proposed_text": PROPOSED_SENTENCE},
    ).json()
    assert new_deliv["suggestion"] is not None
    assert new_deliv["suggestion"]["attempt_id"] == attempt_2_id


def test_ai_case_access_removed_blocks_delivery_and_accept(
    client: TestClient,
    db_session: Session,
) -> None:
    doc_id, branch_id, rev_id, blk_id = _create_draft_and_branch(client)

    req = client.post(
        f"/api/v1/editable-documents/{doc_id}/ai/requests",
        json={
            "branch_id": branch_id,
            "base_revision_id": rev_id,
            "action": "rewrite_text",
            "selected_block_ids": [blk_id],
            "execute_immediately": True,
        },
    ).json()
    sug_id = req["suggestions"][0]["id"]

    # Revoke Arjun's matter membership directly in DB (as partner Maya would)
    membership = db_session.scalar(
        select(MatterMembership).where(
            MatterMembership.user_id == "A-EDITOR-1",
            MatterMembership.matter_id == MATTER_ID,
        )
    )
    assert membership is not None
    membership.status = "removed"
    db_session.commit()

    # Arjun can no longer read request or accept suggestion (non-leaking 404)
    assert client.get(f"/api/v1/ai/requests/{req['id']}").status_code == 404
    assert client.post(f"/api/v1/ai/suggestions/{sug_id}/accept", json={}).status_code == 404


def test_ai_case_context_removed_blocks_silent_apply(client: TestClient) -> None:
    doc_id, branch_id, rev_id, blk_id = _create_draft_and_branch(client)

    ins = client.post(
        f"/api/v1/matters/{MATTER_ID}/ai/instructions",
        json={"title": "Liability note", "body": "Keep INR 3,000,000 cap pending review."},
    ).json()

    req = client.post(
        f"/api/v1/editable-documents/{doc_id}/ai/requests",
        json={
            "branch_id": branch_id,
            "base_revision_id": rev_id,
            "action": "rewrite_text",
            "selected_block_ids": [blk_id],
            "case_instruction_ids": [ins["id"]],
            "execute_immediately": False,
        },
    ).json()

    # Delete the instruction before delivering reply
    del_resp = client.delete(f"/api/v1/matters/{MATTER_ID}/ai/instructions/{ins['id']}")
    assert del_resp.status_code == 204

    deliv = client.post(
        f"/api/v1/ai/requests/{req['id']}/deliver",
        json={"proposed_text": PROPOSED_SENTENCE},
    ).json()
    sug = deliv["suggestion"]
    assert sug["context_changed"] is True

    acc = client.post(f"/api/v1/ai/suggestions/{sug['id']}/accept", json={})
    assert acc.status_code == 409
    assert acc.json()["error"]["code"] == "ai_context_changed"


def test_ai_case_failed_then_retry_succeeds(client: TestClient) -> None:
    doc_id, branch_id, rev_id, blk_id = _create_draft_and_branch(client)

    req = client.post(
        f"/api/v1/editable-documents/{doc_id}/ai/requests",
        json={
            "branch_id": branch_id,
            "base_revision_id": rev_id,
            "action": "rewrite_text",
            "selected_block_ids": [blk_id],
            "execute_immediately": False,
        },
    ).json()

    fail = client.post(
        f"/api/v1/ai/requests/{req['id']}/deliver",
        json={"simulate_error_code": "provider_timeout", "simulate_error_message": "Simulated failure."},
    ).json()
    assert fail["request"]["status"] == "failed"
    assert fail["suggestion"] is None
    assert fail["request"]["error_code"] == "provider_timeout"

    retried = client.post(f"/api/v1/ai/requests/{req['id']}/retry").json()
    assert retried["status"] == "queued"
    assert retried["active_attempt_number"] == 2

    ok = client.post(
        f"/api/v1/ai/requests/{req['id']}/deliver",
        json={"attempt_id": retried["active_attempt_id"], "proposed_text": PROPOSED_SENTENCE},
    ).json()
    assert ok["request"]["status"] == "waiting_for_review"
    assert ok["suggestion"] is not None
