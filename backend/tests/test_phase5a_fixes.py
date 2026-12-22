"""Phase 5A regression tests: S-01, S-02, R-01, R-02, R-03, R-04, R-06."""

from __future__ import annotations

import logging
from unittest.mock import patch

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.ai.guardrails import AIGuardrailError
from app.main import create_app
from app.models.ai import AIAttempt, AICaseInstruction, AIRequest, AISuggestion
from app.models.editor import DocumentComment, DocumentRevision, EditableDocument
from app.models.identity import Invitation, User, UserSession
from app.models.matter import MatterMembership
from app.observability.metrics import get_metrics
from app.security.password_reset import issue_password_reset_token
from app.security.tokens import hash_token
from app.services import ai_workflow
from app.services.storage import EncryptedFileStorage, StorageError, StorageIntegrityError
from tests.conftest import login_as


def _create_editable_doc(client: TestClient, matter_id: str = "A-ACQ-001", title: str = "Phase 5A Draft") -> dict:
    resp = client.post(
        f"/api/v1/matters/{matter_id}/editable-documents",
        json={
            "title": title,
            "content": {
                "blocks": [
                    {
                        "block_id": "blk-1",
                        "kind": "paragraph",
                        "text": "Sensitive legal clause regarding INR 50 lakh indemnity cap.",
                    }
                ],
            },
        },
    )
    assert resp.status_code == 201, resp.text
    doc = resp.json()
    branches = client.get(f"/api/v1/editable-documents/{doc['id']}/branches")
    assert branches.status_code == 200, branches.text
    default_branch = next(b for b in branches.json() if b["is_default"])
    doc["default_branch_id"] = default_branch["id"]
    return doc


# ---------------------------------------------------------------------------
# S-01: Password reset strength validation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "weak_password",
    [
        "            ",  # whitespace-only (12 spaces)
        "123456789012",  # digits-only
        "abcdefghijkl",  # letters-only
        "maya@mehtarao.example",  # account email
    ],
)
def test_s01_password_reset_rejects_weak_passwords_without_consuming_token(
    client: TestClient,
    db_session: Session,
    weak_password: str,
) -> None:
    login_as(client, "maya@mehtarao.example")
    maya = db_session.scalar(select(User).where(User.email == "maya@mehtarao.example"))
    assert maya is not None

    row, raw_token = issue_password_reset_token(db_session, user=maya, ttl_minutes=30)
    db_session.commit()

    resp = client.post(
        "/api/v1/auth/password-reset/confirm",
        json={"token": raw_token, "new_password": weak_password},
    )
    assert resp.status_code == 422, resp.text

    # Token must remain unconsumed and active session untouched.
    db_session.refresh(row)
    assert row.used_at is None
    assert client.get("/api/v1/auth/me").status_code == 200

    # User can still redeem the same valid token with a strong password.
    ok = client.post(
        "/api/v1/auth/password-reset/confirm",
        json={"token": raw_token, "new_password": "StrongResetPassword99!"},
    )
    assert ok.status_code == 200, ok.text
    db_session.refresh(row)
    assert row.used_at is not None
    assert client.get("/api/v1/auth/me").status_code == 401
    active = db_session.scalars(
        select(UserSession).where(UserSession.user_id == maya.id, UserSession.revoked_at.is_(None))
    ).all()
    assert active == []


# ---------------------------------------------------------------------------
# S-02: Prevent invitation role overwrite / last-partner downgrade
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("matter_id", "target_email", "existing_role", "invited_role"),
    [
        ("A-RESTRICTED-002", "maya@mehtarao.example", "partner", "invited_reviewer"),  # sole active partner
        ("A-ACQ-001", "maya@mehtarao.example", "partner", "editor"),  # active partner
        ("A-ACQ-001", "arjun@mehtarao.example", "editor", "invited_reviewer"),  # active editor
        ("A-ACQ-001", "kabir@reviewer.example", "invited_reviewer", "editor"),  # active reviewer
    ],
)
def test_s02_accept_invitation_rejects_already_active_member_without_consuming(
    client: TestClient,
    db_session: Session,
    matter_id: str,
    target_email: str,
    existing_role: str,
    invited_role: str,
) -> None:
    login_as(client, "maya@mehtarao.example")
    inv_resp = client.post(
        f"/api/v1/matters/{matter_id}/invitations",
        json={"invited_email": target_email, "role": invited_role},
    )
    assert inv_resp.status_code == 201, inv_resp.text
    token = inv_resp.json()["token"]
    client.post("/api/v1/auth/logout")

    login_as(client, target_email)
    accept = client.post("/api/v1/invitations/accept", json={"token": token})
    assert accept.status_code == 409, accept.text
    assert accept.json()["error"]["code"] == "already_matter_member"

    # Invitation must remain unconsumed.
    inv = db_session.scalar(select(Invitation).where(Invitation.token_hash == hash_token(token)))
    assert inv is not None
    assert inv.used_at is None
    assert inv.used_by is None

    # Existing role must remain unchanged.
    target_user = db_session.scalar(select(User).where(User.email == target_email))
    assert target_user is not None
    membership = db_session.scalar(
        select(MatterMembership).where(
            MatterMembership.matter_id == matter_id,
            MatterMembership.user_id == target_user.id,
        )
    )
    assert membership is not None
    assert membership.status == "active"
    assert membership.role == existing_role


def test_s02_revoked_member_can_still_accept_legitimate_reinvitation(
    client: TestClient,
    db_session: Session,
) -> None:
    login_as(client, "maya@mehtarao.example")
    inv_resp = client.post(
        "/api/v1/matters/A-ACQ-001/invitations",
        json={"invited_email": "nisha@mehtarao.example", "role": "editor"},
    )
    assert inv_resp.status_code == 201, inv_resp.text
    token = inv_resp.json()["token"]

    nisha = db_session.scalar(select(User).where(User.email == "nisha@mehtarao.example"))
    assert nisha is not None
    existing = db_session.scalar(
        select(MatterMembership).where(
            MatterMembership.matter_id == "A-ACQ-001",
            MatterMembership.user_id == nisha.id,
        )
    )
    if existing:
        existing.status = "revoked"
        db_session.commit()

    client.post("/api/v1/auth/logout")
    login_as(client, "nisha@mehtarao.example")
    accept = client.post("/api/v1/invitations/accept", json={"token": token})
    assert accept.status_code == 200, accept.text
    assert accept.json()["role"] == "editor"


# ---------------------------------------------------------------------------
# R-01: Concurrent duplicate AI delivery IntegrityError handling
# ---------------------------------------------------------------------------


def test_r01_deliver_ai_reply_handles_integrity_error_replay_and_conflict(
    client: TestClient,
    db_session: Session,
    test_storage: EncryptedFileStorage,
) -> None:
    login_as(client, "maya@mehtarao.example")
    doc = _create_editable_doc(client, title="R-01 Concurrent Delivery")
    maya = db_session.scalar(select(User).where(User.email == "maya@mehtarao.example"))
    assert maya is not None

    req_resp = client.post(
        f"/api/v1/editable-documents/{doc['id']}/ai/requests",
        json={
            "action": "summarize_document",
            "branch_id": doc["default_branch_id"],
            "base_revision_id": doc["current_revision_id"],
            "execute_immediately": False,
        },
    )
    assert req_resp.status_code == 201, req_resp.text
    req_id = req_resp.json()["id"]
    req = db_session.get(AIRequest, req_id)
    assert req is not None
    att_id = req.active_attempt_id
    delivery_key = "dup-race-key-1"

    # Case 1: commit raises IntegrityError because another worker already committed same key.
    orig_commit = db_session.commit

    def _commit_race_replay() -> None:
        # Insert the winning row via a separate flush before raising IntegrityError on outer commit.
        raise IntegrityError("INSERT INTO ai_suggestions", {}, Exception("UNIQUE constraint failed"))

    # First deliver normally to create a winning row for replay test.
    winner, replayed, reason = ai_workflow.deliver_ai_reply(
        db_session,
        test_storage,
        req=req,
        actor_user_id=maya.id,
        authorized_role="partner",
        attempt_id=att_id,
        delivery_idempotency_key=delivery_key,
    )
    assert winner is not None
    assert replayed is False
    assert reason in {"delivered", "delivered_stale"}

    # Simulate a second racer that passed the pre-check before winner committed.
    req2_resp = client.post(
        f"/api/v1/editable-documents/{doc['id']}/ai/requests",
        json={
            "action": "summarize_document",
            "branch_id": doc["default_branch_id"],
            "base_revision_id": doc["current_revision_id"],
            "execute_immediately": False,
        },
    )
    assert req2_resp.status_code == 201
    req2 = db_session.get(AIRequest, req2_resp.json()["id"])
    assert req2 is not None

    with patch.object(db_session, "commit", side_effect=_commit_race_replay):
        with pytest.raises(ai_workflow.HTTPException) as exc_info:
            ai_workflow.deliver_ai_reply(
                db_session,
                test_storage,
                req=req2,
                actor_user_id=maya.id,
                authorized_role="partner",
                attempt_id=req2.active_attempt_id,
                delivery_idempotency_key="unseen-conflict-key",
            )
    assert exc_info.value.status_code == 409
    assert exc_info.value.detail["code"] == "ai_request_conflict"

    # Also test replay branch: IntegrityError after pre-check returns existing winner.
    # Simulate the racer seeing `req.status == "queued"` before winner committed.
    db_session.commit = orig_commit
    req.status = "queued"
    orig_scalar = db_session.scalar
    calls = {"n": 0}

    def _scalar_miss_then_hit(stmt):
        if "ai_suggestions" in str(stmt):
            calls["n"] += 1
            if calls["n"] == 1:
                return None  # simulate race passing initial select
        return orig_scalar(stmt)

    with (
        patch.object(db_session, "scalar", side_effect=_scalar_miss_then_hit),
        patch.object(db_session, "commit", side_effect=_commit_race_replay),
    ):
        replayed_sug, is_replayed, replay_reason = ai_workflow.deliver_ai_reply(
            db_session,
            test_storage,
            req=req,
            actor_user_id=maya.id,
            authorized_role="partner",
            attempt_id=att_id,
            delivery_idempotency_key=delivery_key,
        )
    assert replayed_sug is not None
    assert replayed_sug.id == winner.id
    assert is_replayed is True
    assert replay_reason == "duplicate_replayed"


# ---------------------------------------------------------------------------
# R-02: Encrypted AI record decryption failures
# ---------------------------------------------------------------------------


def test_r02_corrupted_and_unknown_key_ai_records_fail_safely(
    client: TestClient,
    db_session: Session,
    test_storage: EncryptedFileStorage,
    caplog: pytest.LogCaptureFixture,
) -> None:
    login_as(client, "maya@mehtarao.example")
    doc = _create_editable_doc(client, title="R-02 Corrupted AI")

    # 1. Corrupted instruction ciphertext.
    ins_resp = client.post(
        "/api/v1/matters/A-ACQ-001/ai/instructions",
        json={"title": "Top Secret Rule", "body": "Never disclose indemnity cap."},
    )
    assert ins_resp.status_code == 201, ins_resp.text
    ins_row = db_session.get(AICaseInstruction, ins_resp.json()["id"])
    assert ins_row is not None
    ins_row.body_ciphertext_b64 = "corrupted-ciphertext-marker"
    db_session.commit()

    before_metrics = get_metrics().render_prometheus()
    with caplog.at_level(logging.ERROR):
        bad_ins = client.get("/api/v1/matters/A-ACQ-001/ai/instructions")
    assert bad_ins.status_code == 500
    assert "corrupted-ciphertext-marker" not in bad_ins.text
    assert "Never disclose" not in bad_ins.text
    assert bad_ins.json()["error"]["message"] == "AI record integrity check failed."

    after_metrics = get_metrics().render_prometheus()
    assert after_metrics != before_metrics

    # 2. Unknown key_id on suggestion result.
    req_resp = client.post(
        f"/api/v1/editable-documents/{doc['id']}/ai/requests",
        json={
            "action": "summarize_document",
            "branch_id": doc["default_branch_id"],
            "base_revision_id": doc["current_revision_id"],
            "execute_immediately": True,
        },
    )
    assert req_resp.status_code == 201, req_resp.text
    req_id = req_resp.json()["id"]
    sug_row = db_session.scalar(select(AISuggestion).where(AISuggestion.ai_request_id == req_id))
    assert sug_row is not None
    sug_row.result_key_id = "retired-missing-key-999"
    db_session.commit()

    bad_sug = client.get(f"/api/v1/editable-documents/{doc['id']}/ai/requests")
    assert bad_sug.status_code == 500
    assert "retired-missing-key-999" not in bad_sug.text
    assert bad_sug.json()["error"]["message"] == "AI record integrity check failed."

    # 3. Corrupted user_instruction on AIRequest during context build.
    req_with_ins = client.post(
        f"/api/v1/editable-documents/{doc['id']}/ai/requests",
        json={
            "action": "summarize_document",
            "branch_id": doc["default_branch_id"],
            "base_revision_id": doc["current_revision_id"],
            "instruction": "Confidential prompt text",
            "execute_immediately": False,
        },
    )
    assert req_with_ins.status_code == 201, req_with_ins.text
    req_obj = db_session.get(AIRequest, req_with_ins.json()["id"])
    assert req_obj is not None
    req_obj.instruction_ciphertext_b64 = "bad-instruction-ct"
    db_session.commit()

    with pytest.raises(ai_workflow.HTTPException) as exc_info:
        ai_workflow._build_context_for_stored_request(
            db_session, test_storage, req_obj, role="partner"
        )
    assert exc_info.value.status_code == 500
    assert "bad-instruction-ct" not in str(exc_info.value.detail)
    assert "Confidential prompt text" not in str(exc_info.value.detail)


# ---------------------------------------------------------------------------
# R-03: Comment endpoint decryption failures
# ---------------------------------------------------------------------------


def test_r03_comment_endpoints_handle_corrupted_revision_and_comment(
    client: TestClient,
    db_session: Session,
    caplog: pytest.LogCaptureFixture,
) -> None:
    login_as(client, "maya@mehtarao.example")
    doc = _create_editable_doc(client, title="R-03 Comment Decrypt")

    create_resp = client.post(
        f"/api/v1/editable-documents/{doc['id']}/comments",
        json={
            "revision_id": doc["current_revision_id"],
            "block_id": "blk-1",
            "body": "Privileged reviewer note",
        },
    )
    assert create_resp.status_code == 201, create_resp.text
    comment_id = create_resp.json()["id"]

    # Corrupt current revision decrypt during list/create/resolve.
    # Alembic fileConfig() in earlier migration tests may leave existing loggers disabled.
    editor_logger = logging.getLogger("app.api.editor")
    orig_disabled = editor_logger.disabled
    editor_logger.disabled = False
    editor_logger.addHandler(caplog.handler)
    try:
        with caplog.at_level(logging.ERROR, logger="app.api.editor"):
            with (
                patch(
                    "app.api.editor.decrypt_revision_content",
                    side_effect=StorageIntegrityError("secret-internal-detail"),
                ),
                patch("app.api.editor.publish_document_event") as mock_publish,
            ):
                r_list = client.get(f"/api/v1/editable-documents/{doc['id']}/comments")
                assert r_list.status_code == 500
                assert "secret-internal-detail" not in r_list.text

                r_create = client.post(
                    f"/api/v1/editable-documents/{doc['id']}/comments",
                    json={
                        "revision_id": doc["current_revision_id"],
                        "block_id": None,
                        "body": "Second comment",
                    },
                )
                assert r_create.status_code == 500
                assert "secret-internal-detail" not in r_create.text

                r_resolve = client.patch(f"/api/v1/comments/{comment_id}/resolve")
                assert r_resolve.status_code == 500
                assert "secret-internal-detail" not in r_resolve.text

                assert mock_publish.call_count == 0
    finally:
        editor_logger.removeHandler(caplog.handler)
        editor_logger.disabled = orig_disabled

    assert "secret-internal-detail" not in caplog.text
    assert doc["current_revision_id"] in caplog.text
    assert "StorageIntegrityError" in caplog.text

    # DB state must be completely unchanged: still only the 1 original open comment.
    comments_after = db_session.scalars(
        select(DocumentComment).where(DocumentComment.editable_document_id == doc["id"])
    ).all()
    assert len(comments_after) == 1
    assert comments_after[0].id == comment_id
    assert comments_after[0].status == "open"
    assert comments_after[0].resolved_by is None
    assert comments_after[0].resolved_at is None

    # Corrupt comment body decrypt during resolve: no status change, no WS broadcast.
    comment_row = db_session.get(DocumentComment, comment_id)
    assert comment_row is not None
    with (
        patch(
            "app.api.editor.decrypt_comment_body",
            side_effect=StorageError("raw-comment-decrypt-secret"),
        ),
        patch("app.api.editor.publish_document_event") as mock_publish,
    ):
        r_bad_body = client.patch(f"/api/v1/comments/{comment_id}/resolve")
        assert r_bad_body.status_code == 500
        assert "raw-comment-decrypt-secret" not in r_bad_body.text
        assert r_bad_body.json()["error"]["message"] == "Comment integrity check failed."
        assert mock_publish.call_count == 0

    db_session.refresh(comment_row)
    assert comment_row.status == "open"
    assert comment_row.resolved_by is None
    assert comment_row.resolved_at is None


# ---------------------------------------------------------------------------
# R-04: Unexpected AI execution failures transition to failed (retryable)
# ---------------------------------------------------------------------------


def test_r04_unexpected_context_and_provider_errors_mark_request_failed_and_retryable(
    client: TestClient,
    db_session: Session,
    test_storage: EncryptedFileStorage,
) -> None:
    login_as(client, "maya@mehtarao.example")
    doc = _create_editable_doc(client, title="R-04 Stuck Queued")
    maya = db_session.scalar(select(User).where(User.email == "maya@mehtarao.example"))
    assert maya is not None

    # 1. Context-building unexpected failure.
    with patch(
        "app.services.ai_workflow._build_context_for_stored_request",
        side_effect=RuntimeError("boom-context-secret-text"),
    ):
        req_resp = client.post(
            f"/api/v1/editable-documents/{doc['id']}/ai/requests",
            json={
                "action": "summarize_document",
                "branch_id": doc["default_branch_id"],
                "base_revision_id": doc["current_revision_id"],
                "execute_immediately": True,
            },
        )
    assert req_resp.status_code == 201, req_resp.text
    body = req_resp.json()
    assert body["status"] == "failed"
    assert body["error_code"] == "execution_error"
    assert "boom-context-secret-text" not in req_resp.text

    att = db_session.get(AIAttempt, body["active_attempt_id"])
    assert att is not None
    assert att.status == "failed"
    assert att.error_code == "execution_error"

    # Retry transitions to queued and succeeds once fault clears.
    retry_resp = client.post(f"/api/v1/ai/requests/{body['id']}/retry")
    assert retry_resp.status_code == 200, retry_resp.text
    assert retry_resp.json()["status"] == "queued"

    deliver_resp = client.post(f"/api/v1/ai/requests/{body['id']}/deliver", json={})
    assert deliver_resp.status_code == 200, deliver_resp.text
    assert deliver_resp.json()["request"]["status"] == "waiting_for_review"

    # 2. Provider unexpected failure.
    with patch.object(
        ai_workflow._PROVIDER,
        "execute",
        side_effect=RuntimeError("provider-boom-secret"),
    ):
        req2_resp = client.post(
            f"/api/v1/editable-documents/{doc['id']}/ai/requests",
            json={
                "action": "summarize_document",
                "branch_id": doc["default_branch_id"],
                "base_revision_id": doc["current_revision_id"],
                "execute_immediately": True,
            },
        )
    assert req2_resp.status_code == 201, req2_resp.text
    assert req2_resp.json()["status"] == "failed"
    assert req2_resp.json()["error_code"] == "execution_error"
    assert "provider-boom-secret" not in req2_resp.text


# ---------------------------------------------------------------------------
# R-06: Unhandled exception logging (sanitized)
# ---------------------------------------------------------------------------


def test_r06_unhandled_exception_logs_safe_metadata_without_secrets(
    caplog: pytest.LogCaptureFixture,
) -> None:
    app = create_app()
    secret_marker = "SUPER_SECRET_PASSWORD_TOKEN_DOCUMENT_PLAINTEXT"

    @app.get("/api/v1/__test_boom")
    def _boom() -> None:
        raise RuntimeError(secret_marker)

    http_logger = logging.getLogger("vaidh.http")
    orig_disabled = http_logger.disabled
    http_logger.disabled = False
    http_logger.addHandler(caplog.handler)
    try:
        with caplog.at_level(logging.ERROR, logger="vaidh.http"):
            with TestClient(app, raise_server_exceptions=False) as tc:
                resp = tc.get("/api/v1/__test_boom", headers={"X-Request-ID": "req-5a-log-test"})
    finally:
        http_logger.removeHandler(caplog.handler)
        http_logger.disabled = orig_disabled

    assert resp.status_code == 500
    assert resp.json() == {
        "error": {
            "code": "internal_error",
            "message": "Internal server error.",
        }
    }
    assert secret_marker not in resp.text
    assert secret_marker not in caplog.text
    assert "request_id=req-5a-log-test" in caplog.text
    assert "method=GET" in caplog.text
    assert "route=/api/v1/__test_boom" in caplog.text
    assert "exception_type=RuntimeError" in caplog.text


# ---------------------------------------------------------------------------
# Corrective pass: R-04 state-overwrite guards
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "concurrent_status",
    ["waiting_for_review", "accepted", "cancelled", "stale"],
)
def test_r04_exception_handler_never_overwrites_terminal_or_delivered_states(
    client: TestClient,
    db_session: Session,
    test_storage: EncryptedFileStorage,
    concurrent_status: str,
) -> None:
    login_as(client, "maya@mehtarao.example")
    doc = _create_editable_doc(client, title=f"R-04 Guard {concurrent_status}")
    maya = db_session.scalar(select(User).where(User.email == "maya@mehtarao.example"))
    assert maya is not None

    req_resp = client.post(
        f"/api/v1/editable-documents/{doc['id']}/ai/requests",
        json={
            "action": "summarize_document",
            "branch_id": doc["default_branch_id"],
            "base_revision_id": doc["current_revision_id"],
            "execute_immediately": False,
        },
    )
    assert req_resp.status_code == 201, req_resp.text
    req = db_session.get(AIRequest, req_resp.json()["id"])
    assert req is not None
    att_id = req.active_attempt_id
    assert att_id is not None

    def _transition_then_boom(*_args, **_kwargs):
        # Simulate another worker committing a state transition before this worker fails.
        other_req = db_session.get(AIRequest, req.id)
        other_att = db_session.get(AIAttempt, att_id)
        assert other_req is not None and other_att is not None
        other_req.status = concurrent_status
        other_att.status = "succeeded" if concurrent_status in {"waiting_for_review", "accepted", "stale"} else "cancelled"
        db_session.commit()
        raise RuntimeError("late-worker-boom")

    with patch(
        "app.services.ai_workflow._build_context_for_stored_request",
        side_effect=_transition_then_boom,
    ):
        sug, replayed, reason = ai_workflow.deliver_ai_reply(
            db_session,
            test_storage,
            req=req,
            actor_user_id=maya.id,
            authorized_role="partner",
            attempt_id=att_id,
            delivery_idempotency_key=f"race-{concurrent_status}",
        )

    assert sug is None
    assert replayed is False
    assert reason == f"request_{concurrent_status}"

    db_session.refresh(req)
    att = db_session.get(AIAttempt, att_id)
    assert att is not None
    assert req.status == concurrent_status
    assert att.status != "failed"


def test_r04_exception_handler_never_overwrites_newer_active_attempt(
    client: TestClient,
    db_session: Session,
    test_storage: EncryptedFileStorage,
) -> None:
    login_as(client, "maya@mehtarao.example")
    doc = _create_editable_doc(client, title="R-04 Newer Attempt Guard")
    maya = db_session.scalar(select(User).where(User.email == "maya@mehtarao.example"))
    assert maya is not None

    req_resp = client.post(
        f"/api/v1/editable-documents/{doc['id']}/ai/requests",
        json={
            "action": "summarize_document",
            "branch_id": doc["default_branch_id"],
            "base_revision_id": doc["current_revision_id"],
            "execute_immediately": False,
        },
    )
    assert req_resp.status_code == 201, req_resp.text
    req = db_session.get(AIRequest, req_resp.json()["id"])
    assert req is not None
    old_att_id = req.active_attempt_id
    assert old_att_id is not None

    def _retry_then_boom(*_args, **_kwargs):
        new_att = AIAttempt(
            id="aiatt_newer_active",
            ai_request_id=req.id,
            firm_id=req.firm_id,
            matter_id=req.matter_id,
            attempt_number=2,
            prompt_name="summarize_document",
            prompt_version="v1",
            prompt_sha256="0" * 64,
            status="queued",
        )
        old_att = db_session.get(AIAttempt, old_att_id)
        assert old_att is not None
        old_att.status = "superseded"
        db_session.add(new_att)
        req.active_attempt_id = new_att.id
        req.status = "queued"
        db_session.commit()
        raise RuntimeError("stale-attempt-boom")

    with patch(
        "app.services.ai_workflow._build_context_for_stored_request",
        side_effect=_retry_then_boom,
    ):
        sug, replayed, reason = ai_workflow.deliver_ai_reply(
            db_session,
            test_storage,
            req=req,
            actor_user_id=maya.id,
            authorized_role="partner",
            attempt_id=old_att_id,
            delivery_idempotency_key="old-attempt-key",
        )

    assert sug is None
    assert replayed is False
    assert reason == "superseded_attempt"

    db_session.refresh(req)
    new_att = db_session.get(AIAttempt, "aiatt_newer_active")
    old_att = db_session.get(AIAttempt, old_att_id)
    assert req.active_attempt_id == "aiatt_newer_active"
    assert req.status == "queued"
    assert new_att is not None and new_att.status == "queued"
    assert old_att is not None and old_att.status == "superseded"


# ---------------------------------------------------------------------------
# Corrective pass: R-02 remaining decryption paths
# ---------------------------------------------------------------------------


def test_r02_remaining_ai_decrypt_paths_fail_safely(
    client: TestClient,
    db_session: Session,
    test_storage: EncryptedFileStorage,
) -> None:
    from app.ai.context_builder import build_ai_context
    from app.models.branching import DocumentBranch

    login_as(client, "maya@mehtarao.example")
    doc = _create_editable_doc(client, title="R-02 Remaining Paths")
    maya = db_session.scalar(select(User).where(User.email == "maya@mehtarao.example"))
    assert maya is not None

    # 1. update_case_instruction with corrupted ciphertext.
    ins_resp = client.post(
        "/api/v1/matters/A-ACQ-001/ai/instructions",
        json={"title": "Rule Title", "body": "Rule Body"},
    )
    assert ins_resp.status_code == 201, ins_resp.text
    ins = db_session.get(AICaseInstruction, ins_resp.json()["id"])
    assert ins is not None
    orig_body_ct = ins.body_ciphertext_b64
    ins.body_ciphertext_b64 = "corrupted-update-body"
    db_session.commit()

    before = get_metrics().render_prometheus()
    upd = client.patch(
        f"/api/v1/matters/A-ACQ-001/ai/instructions/{ins.id}",
        json={"body": "New Body"},
    )
    assert upd.status_code == 500
    assert "corrupted-update-body" not in upd.text
    assert upd.json()["error"]["message"] == "AI record integrity check failed."
    db_session.refresh(ins)
    assert ins.version == 1
    assert get_metrics().render_prometheus() != before

    # 2. context_builder with corrupted case instruction & unknown key on comparison revision.
    editable_doc = db_session.get(EditableDocument, doc["id"])
    branch = db_session.get(DocumentBranch, doc["default_branch_id"])
    base_rev = db_session.get(DocumentRevision, doc["current_revision_id"])
    assert editable_doc is not None and branch is not None and base_rev is not None

    with pytest.raises(ai_workflow.HTTPException) as exc_ins:
        build_ai_context(
            db_session,
            test_storage,
            firm_id=editable_doc.firm_id,
            matter_id=editable_doc.matter_id,
            user_id=maya.id,
            authorized_role="partner",
            editable_doc=editable_doc,
            branch=branch,
            base_revision=base_rev,
            action="summarize_document",
            selected_block_ids=[],
            case_instruction_ids=[ins.id],
            source_document_ids=[],
        )
    assert exc_ins.value.status_code == 500
    assert exc_ins.value.detail == "AI record integrity check failed."

    # Restore instruction so it doesn't interfere.
    ins.body_ciphertext_b64 = orig_body_ct
    db_session.commit()

    with patch(
        "app.ai.context_builder.decrypt_revision_content",
        side_effect=StorageIntegrityError("cmp-secret-marker"),
    ):
        with pytest.raises(ai_workflow.HTTPException) as exc_cmp:
            build_ai_context(
                db_session,
                test_storage,
                firm_id=editable_doc.firm_id,
                matter_id=editable_doc.matter_id,
                user_id=maya.id,
                authorized_role="partner",
                editable_doc=editable_doc,
                branch=branch,
                base_revision=base_rev,
                action="compare_versions",
                selected_block_ids=[],
                case_instruction_ids=[],
                source_document_ids=[],
                comparison_revision_id=base_rev.id,
            )
    assert exc_cmp.value.status_code == 500
    assert "cmp-secret-marker" not in str(exc_cmp.value.detail)

    # 3. accept_ai_suggestion with corrupted base revision & suggestion result.
    req_resp = client.post(
        f"/api/v1/editable-documents/{doc['id']}/ai/requests",
        json={
            "action": "rewrite_text",
            "branch_id": doc["default_branch_id"],
            "base_revision_id": doc["current_revision_id"],
            "selected_block_ids": ["blk-1"],
            "execute_immediately": True,
        },
    )
    assert req_resp.status_code == 201, req_resp.text
    sug_id = req_resp.json()["suggestions"][0]["id"]
    sug_row = db_session.get(AISuggestion, sug_id)
    assert sug_row is not None

    with patch(
        "app.services.ai_workflow.decrypt_revision_content",
        side_effect=StorageError("accept-base-rev-secret"),
    ):
        bad_acc_rev = client.post(
            f"/api/v1/ai/suggestions/{sug_id}/accept",
            json={"accept_idempotency_key": "acc-fail-rev"},
        )
    assert bad_acc_rev.status_code == 500
    assert "accept-base-rev-secret" not in bad_acc_rev.text
    db_session.refresh(sug_row)
    assert sug_row.decision == "pending"

    orig_sug_key = sug_row.result_key_id
    sug_row.result_key_id = "missing-accept-key"
    db_session.commit()
    bad_acc_sug = client.post(
        f"/api/v1/ai/suggestions/{sug_id}/accept",
        json={"accept_idempotency_key": "acc-fail-sug"},
    )
    assert bad_acc_sug.status_code == 500
    assert "missing-accept-key" not in bad_acc_sug.text
    sug_row.result_key_id = orig_sug_key
    db_session.commit()

    # Accept cleanly, then test undo_ai_suggestion with corrupted base revision.
    ok_acc = client.post(
        f"/api/v1/ai/suggestions/{sug_id}/accept",
        json={"accept_idempotency_key": "acc-ok"},
    )
    assert ok_acc.status_code == 200, ok_acc.text

    with patch(
        "app.services.ai_workflow.decrypt_revision_content",
        side_effect=StorageIntegrityError("undo-base-rev-secret"),
    ):
        bad_undo = client.post(
            f"/api/v1/ai/suggestions/{sug_id}/undo",
            json={"idempotency_key": "undo-fail-rev"},
        )
    assert bad_undo.status_code == 500
    assert "undo-base-rev-secret" not in bad_undo.text
    db_session.refresh(sug_row)
    assert sug_row.decision == "accepted"
    assert sug_row.undo_revision_id is None
