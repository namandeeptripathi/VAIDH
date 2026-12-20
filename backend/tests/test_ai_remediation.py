"""Regression tests for Milestone 6 Engineering Audit remediation items."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.config import Settings
from app.models.ai import AIAttempt, AIRequest
from app.services.storage import EncryptedFileStorage
from tests.conftest import login_as

ARJUN = "arjun@mehtarao.example"
NISHA = "nisha@mehtarao.example"
MAYA = "maya@mehtarao.example"
KABIR = "kabir@reviewer.example"
MATTER_ID = "A-ACQ-001"


def _make_draft(client: TestClient, title: str = "Audit Draft", text: str = "Liability cap INR 3,000,000."):
    resp = client.post(
        f"/api/v1/matters/{MATTER_ID}/editable-documents",
        json={
            "title": title,
            "content": {
                "blocks": [
                    {"block_id": "b1", "kind": "heading", "level": 1, "text": "2. Liability cap"},
                    {"block_id": "b2", "kind": "paragraph", "text": text},
                ]
            },
        },
    )
    assert resp.status_code == 201, resp.text
    doc = resp.json()
    branch_id = client.get(f"/api/v1/editable-documents/{doc['id']}/branches").json()[0]["id"]
    return doc["id"], branch_id, doc["current_revision_id"]


def test_rbac_on_deliver_cancel_and_retry(client: TestClient) -> None:
    login_as(client, ARJUN)
    doc_id, branch_id, rev_id = _make_draft(client)
    req = client.post(
        f"/api/v1/editable-documents/{doc_id}/ai/requests",
        json={
            "branch_id": branch_id,
            "base_revision_id": rev_id,
            "action": "rewrite_text",
            "selected_block_ids": ["b2"],
            "execute_immediately": False,
        },
    ).json()

    # Invited reviewer Kabir is blocked on all three mutating endpoints
    login_as(client, KABIR)
    assert client.post(f"/api/v1/ai/requests/{req['id']}/deliver", json={"simulate_error_code": "boom"}).status_code == 403
    assert client.post(f"/api/v1/ai/requests/{req['id']}/cancel").status_code == 403
    assert client.post(f"/api/v1/ai/requests/{req['id']}/retry").status_code == 403

    # Another non-partner editor (Nisha) cannot mutate Arjun's request
    login_as(client, NISHA)
    assert client.post(f"/api/v1/ai/requests/{req['id']}/deliver", json={"proposed_text": "Hijack"}).status_code == 403
    assert client.post(f"/api/v1/ai/requests/{req['id']}/cancel").status_code == 403
    assert client.post(f"/api/v1/ai/requests/{req['id']}/retry").status_code == 403

    # Partner Maya IS allowed to cancel and retry
    login_as(client, MAYA)
    assert client.post(f"/api/v1/ai/requests/{req['id']}/cancel").status_code == 200
    assert client.post(f"/api/v1/ai/requests/{req['id']}/retry").status_code == 200


def test_simulation_fields_blocked_in_production_and_error_message_sanitized(
    client: TestClient,
    db_session: Session,
) -> None:
    login_as(client, ARJUN)
    doc_id, branch_id, rev_id = _make_draft(client)
    req = client.post(
        f"/api/v1/editable-documents/{doc_id}/ai/requests",
        json={
            "branch_id": branch_id,
            "base_revision_id": rev_id,
            "action": "rewrite_text",
            "selected_block_ids": ["b2"],
            "execute_immediately": False,
        },
    ).json()

    prod_settings = Settings(env="production")
    with patch("app.api.ai.get_settings", return_value=prod_settings):
        r = client.post(
            f"/api/v1/ai/requests/{req['id']}/deliver",
            json={"proposed_text": "Injected override"},
        )
        assert r.status_code == 403

    # In dev/test, arbitrary sensitive error messages must be sanitized
    canary = "SENSITIVE-ERROR-CANARY-8822"
    fail = client.post(
        f"/api/v1/ai/requests/{req['id']}/deliver",
        json={"simulate_error_code": "provider_timeout", "simulate_error_message": f"Leak {canary}"},
    )
    assert fail.status_code == 200
    assert canary not in fail.text
    db_req = db_session.get(AIRequest, req["id"])
    db_att = db_session.get(AIAttempt, req["active_attempt_id"])
    assert db_req is not None and canary not in (db_req.error_message or "")
    assert db_att is not None and canary not in (db_att.error_message or "")


def test_terminal_state_fencing_blocks_deliver_after_accept_reject_stale(client: TestClient) -> None:
    login_as(client, ARJUN)
    doc_id, branch_id, rev_id = _make_draft(client)

    # 1. Accepted request blocks extra delivery
    r1 = client.post(
        f"/api/v1/editable-documents/{doc_id}/ai/requests",
        json={"branch_id": branch_id, "base_revision_id": rev_id, "action": "rewrite_text", "selected_block_ids": ["b2"]},
    ).json()
    sug1 = r1["suggestions"][0]
    assert client.post(f"/api/v1/ai/suggestions/{sug1['id']}/accept", json={}).status_code == 200
    late1 = client.post(
        f"/api/v1/ai/requests/{r1['id']}/deliver",
        json={"delivery_idempotency_key": "late-after-accept", "proposed_text": "Zombie reply"},
    ).json()
    assert late1["suggestion"] is None
    assert late1["reason"] == "request_accepted"
    assert len(late1["request"]["suggestions"]) == 1

    # 2. Rejected request blocks extra delivery
    rev2 = client.get(f"/api/v1/editable-documents/{doc_id}").json()["current_revision_id"]
    r2 = client.post(
        f"/api/v1/editable-documents/{doc_id}/ai/requests",
        json={"branch_id": branch_id, "base_revision_id": rev2, "action": "rewrite_text", "selected_block_ids": ["b2"]},
    ).json()
    sug2 = r2["suggestions"][0]
    assert client.post(f"/api/v1/ai/suggestions/{sug2['id']}/reject", json={}).status_code == 200
    late2 = client.post(
        f"/api/v1/ai/requests/{r2['id']}/deliver",
        json={"delivery_idempotency_key": "late-after-reject", "proposed_text": "Zombie reply 2"},
    ).json()
    assert late2["suggestion"] is None
    assert late2["reason"] == "request_rejected"


def test_explicit_lifecycle_transitions_and_idempotency_collisions(client: TestClient) -> None:
    login_as(client, ARJUN)
    doc_id, branch_id, rev_id = _make_draft(client, title="Doc A")
    doc_b_id, branch_b_id, rev_b_id = _make_draft(client, title="Doc B")

    # Request idempotency key mismatch across different document/action -> 409
    r_first = client.post(
        f"/api/v1/editable-documents/{doc_id}/ai/requests",
        json={
            "branch_id": branch_id,
            "base_revision_id": rev_id,
            "action": "rewrite_text",
            "selected_block_ids": ["b2"],
            "idempotency_key": "shared-idem-key",
        },
    )
    assert r_first.status_code == 201
    r_mismatch = client.post(
        f"/api/v1/editable-documents/{doc_b_id}/ai/requests",
        json={
            "branch_id": branch_b_id,
            "base_revision_id": rev_b_id,
            "action": "rewrite_text",
            "selected_block_ids": ["b2"],
            "idempotency_key": "shared-idem-key",
        },
    )
    assert r_mismatch.status_code == 409
    assert r_mismatch.json()["error"]["code"] == "ai_idempotency_conflict"

    # Retry on waiting_for_review -> 409
    r_wait = r_first.json()
    assert client.post(f"/api/v1/ai/requests/{r_wait['id']}/retry").status_code == 409

    # Accept, then reuse same accept_idempotency_key on a DIFFERENT suggestion -> 409
    sug1 = r_wait["suggestions"][0]
    acc1 = client.post(
        f"/api/v1/ai/suggestions/{sug1['id']}/accept",
        json={"accept_idempotency_key": "doc-a-accept-key"},
    )
    assert acc1.status_code == 200
    rev2 = acc1.json()["revision_id"]

    r_second = client.post(
        f"/api/v1/editable-documents/{doc_id}/ai/requests",
        json={"branch_id": branch_id, "base_revision_id": rev2, "action": "rewrite_text", "selected_block_ids": ["b2"]},
    ).json()
    sug2 = r_second["suggestions"][0]
    acc_collision = client.post(
        f"/api/v1/ai/suggestions/{sug2['id']}/accept",
        json={"accept_idempotency_key": "doc-a-accept-key"},
    )
    assert acc_collision.status_code == 409
    assert acc_collision.json()["error"]["code"] == "ai_idempotency_conflict"

    # Undo sug2 after accepting with unique key -> re-accept returns ai_suggestion_undone; reject returns 409
    assert client.post(
        f"/api/v1/ai/suggestions/{sug2['id']}/accept",
        json={"accept_idempotency_key": "doc-a-accept-key-2"},
    ).status_code == 200
    assert client.post(f"/api/v1/ai/suggestions/{sug2['id']}/undo", json={}).status_code == 200
    re_acc = client.post(f"/api/v1/ai/suggestions/{sug2['id']}/accept", json={})
    assert re_acc.status_code == 409
    assert re_acc.json()["error"]["code"] == "ai_suggestion_undone"
    assert client.post(f"/api/v1/ai/suggestions/{sug2['id']}/reject", json={}).status_code == 409

    # Reject on waiting_for_review then retry -> 409
    rev_cur = client.get(f"/api/v1/editable-documents/{doc_id}").json()["current_revision_id"]
    r3 = client.post(
        f"/api/v1/editable-documents/{doc_id}/ai/requests",
        json={"branch_id": branch_id, "base_revision_id": rev_cur, "action": "rewrite_text", "selected_block_ids": ["b2"]},
    ).json()
    sug3 = r3["suggestions"][0]
    assert client.post(f"/api/v1/ai/suggestions/{sug3['id']}/reject", json={}).status_code == 200
    assert client.post(f"/api/v1/ai/requests/{r3['id']}/retry").status_code == 409


def test_raw_sqlite_zero_plaintext_across_all_ai_tables_and_feedback_encryption(
    client: TestClient,
    db_session: Session,
) -> None:
    secret_ins_title = "SECRET-INS-TITLE-7701"
    secret_ins_body = "SECRET-INS-BODY-7702"
    secret_prompt = "SECRET-USER-PROMPT-7703"
    secret_proposed = "SECRET-PROPOSED-TEXT-7704"
    secret_feedback = "SECRET-FEEDBACK-NOTE-7705"

    login_as(client, ARJUN)
    doc_id, branch_id, rev_id = _make_draft(client, text="Original text INR 3,000,000.")
    ins = client.post(
        f"/api/v1/matters/{MATTER_ID}/ai/instructions",
        json={"title": secret_ins_title, "body": secret_ins_body},
    ).json()
    req = client.post(
        f"/api/v1/editable-documents/{doc_id}/ai/requests",
        json={
            "branch_id": branch_id,
            "base_revision_id": rev_id,
            "action": "rewrite_text",
            "selected_block_ids": ["b2"],
            "instruction": secret_prompt,
            "case_instruction_ids": [ins["id"]],
            "execute_immediately": False,
        },
    ).json()
    deliv = client.post(
        f"/api/v1/ai/requests/{req['id']}/deliver",
        json={"proposed_text": secret_proposed},
    ).json()
    sug_id = deliv["suggestion"]["id"]

    fb = client.post(
        f"/api/v1/ai/suggestions/{sug_id}/feedback",
        json={"rating": "helpful", "note": secret_feedback},
    )
    assert fb.status_code == 201

    # Inspect raw SQLite file directly for zero plaintext leakage across all 5 AI tables
    db_path = Path(db_session.get_bind().url.database)
    conn = sqlite3.connect(str(db_path))
    try:
        for table in (
            "ai_case_instructions",
            "ai_requests",
            "ai_attempts",
            "ai_suggestions",
            "ai_feedback",
        ):
            rows = conn.execute(f"SELECT * FROM {table}").fetchall()
            blob = " ".join(str(val) for row in rows for val in row if val is not None)
            for secret in (
                secret_ins_title,
                secret_ins_body,
                secret_prompt,
                secret_proposed,
                secret_feedback,
            ):
                assert secret not in blob, f"Plaintext leak in table {table}: {secret}"
    finally:
        conn.close()


def test_api_level_document_evaluation_roundtrip(client: TestClient) -> None:
    login_as(client, MAYA)
    doc_id, branch_id, rev_id = _make_draft(
        client,
        title="API Eval Agreement",
        text="The Seller’s aggregate liability under this agreement shall not exceed INR 18,75,000.",
    )
    issues_req = client.post(
        f"/api/v1/editable-documents/{doc_id}/ai/requests",
        json={"branch_id": branch_id, "base_revision_id": rev_id, "action": "identify_issues"},
    )
    assert issues_req.status_code == 201
    result = issues_req.json()["suggestions"][0]["result"]
    assert any(m["raw"] == "INR 18,75,000" and m["format"] == "indian_lakh_crore" for m in result["currency_mentions"])
    assert any(i["finding_key"] == "missing_notice_period_in_draft" for i in result["issues"])
