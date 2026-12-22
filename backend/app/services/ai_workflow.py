"""Core Milestone 6 AI workflow engine.

Enforces:
- Deny-by-default authorization re-checked on EVERY operation (including accept/undo/delivery).
- Zero silent edits: only explicit human `accept_ai_suggestion()` creates a revision.
- Attempt fencing: late replies from old attempts are rejected/superseded.
- Stale-context detection: changed branch head, changed selected block text, or
  edited/deleted case instructions block silent application with `409 Conflict`.
- Idempotency on request creation, reply delivery, and suggestion acceptance.
- Standard revision integrity: CAS branch head update, `supersede_approved_reviews_for_branch`,
  `bump_sync_seq`, metadata-only WebSocket signal, and non-sensitive audit logging.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import logging
import re
import uuid
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.ai.context_builder import (
    BuiltAIContext,
    build_ai_context,
    selected_text_digest,
)
from app.ai.crypto import (
    ai_feedback_note_aad,
    ai_instruction_body_aad,
    ai_instruction_title_aad,
    ai_request_instruction_aad,
    ai_suggestion_result_aad,
    sha256_text,
)
from app.ai.guardrails import AIGuardrailError, PROMPT_FILE_MAP, validate_ai_result
from app.ai.prompts.loader import load_prompt
from app.ai.providers.local_deterministic import LocalDeterministicAIProvider
from app.models.ai import (
    AIAttempt,
    AICaseInstruction,
    AIFeedback,
    AIRequest,
    AISuggestion,
)
from app.models.branching import DocumentBranch
from app.models.document import Document
from app.models.editor import DocumentRevision, EditableDocument
from app.observability.metrics import get_metrics
from app.realtime.schemas import ServerEventEnvelope
from app.realtime.sync import bump_sync_seq, publish_document_event
from app.schemas.ai import (
    AIAttemptItem,
    AICaseInstructionItem,
    AIRequestItem,
    AISuggestionItem,
)
from app.schemas.editor import DocumentBlockSchema, StructuredContentSchema
from app.security.audit import record_audit_event
from app.services.branching import supersede_approved_reviews_for_branch
from app.services.editor import (
    decrypt_revision_content,
    encrypt_revision_content,
)
from app.services.storage import (
    EncryptedFileStorage,
    StorageError,
    StorageIntegrityError,
)

logger = logging.getLogger(__name__)

_PROVIDER = LocalDeterministicAIProvider()
_SAFE_ERROR_CODE_RE = re.compile(r"^[a-zA-Z0-9_.-]{1,64}$")

RETRY_ALLOWED_REQUEST_STATES = frozenset({"failed", "cancelled", "stale"})
DELIVER_ALLOWED_REQUEST_STATES = frozenset({"queued", "running", "retrying"})
REJECT_ALLOWED_SUGGESTION_STATES = frozenset({"pending", "stale"})


def _sanitize_error_code_and_message(code: str, _raw_message: str | None) -> tuple[str, str]:
    """Never persist arbitrary caller-supplied error text that could contain legal content."""
    clean_code = code.strip() if code and _SAFE_ERROR_CODE_RE.match(code.strip()) else "provider_error"
    safe_messages = {
        "provider_timeout": "Simulated provider timeout. Current draft was not modified.",
        "provider_error": "AI execution failed safely. Current draft was not modified.",
        "provider_unavailable": "AI provider is unavailable. Retry when ready.",
    }
    return clean_code, safe_messages.get(
        clean_code,
        f"AI execution failed ({clean_code}). Current draft was not modified.",
    )


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _json_loads_safe(raw: str, default: Any) -> Any:
    try:
        return json.loads(raw)
    except Exception:
        return default


# ---------------------------------------------------------------------------
# Case instructions (encrypted, versioned)
# ---------------------------------------------------------------------------


def _decrypt_ai_text_safe(
    storage: EncryptedFileStorage,
    ciphertext_b64: str,
    *,
    nonce_b64: str,
    aad: str,
    key_id: str | None,
    record_type: str,
    record_id: str,
) -> str:
    """Decrypt an AI record field without leaking ciphertext, plaintext, keys, or details."""
    try:
        return storage.decrypt_scoped_text(
            ciphertext_b64,
            nonce_b64=nonce_b64,
            aad=aad,
            key_id=key_id,
        )
    except (StorageError, StorageIntegrityError) as exc:
        get_metrics().inc_storage_failure()
        logger.error(
            "Failed to decrypt AI %s %s (%s).",
            record_type,
            record_id,
            type(exc).__name__,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="AI record integrity check failed.",
        ) from None


def serialize_case_instruction(
    storage: EncryptedFileStorage,
    row: AICaseInstruction,
) -> AICaseInstructionItem:
    title = _decrypt_ai_text_safe(
        storage,
        row.title_ciphertext_b64,
        nonce_b64=row.title_nonce_b64,
        aad=ai_instruction_title_aad(row.id, row.matter_id, row.firm_id),
        key_id=row.key_id,
        record_type="instruction_title",
        record_id=row.id,
    )
    body = _decrypt_ai_text_safe(
        storage,
        row.body_ciphertext_b64,
        nonce_b64=row.body_nonce_b64,
        aad=ai_instruction_body_aad(row.id, row.matter_id, row.firm_id),
        key_id=row.key_id,
        record_type="instruction_body",
        record_id=row.id,
    )
    return AICaseInstructionItem(
        id=row.id,
        matter_id=row.matter_id,
        source_document_id=row.source_document_id,
        source_revision=row.source_revision,
        title=title,
        body=body,
        version=row.version,
        status=row.status,
        content_sha256=row.content_sha256,
        created_by=row.created_by,
        updated_by=row.updated_by,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def create_case_instruction(
    db: Session,
    storage: EncryptedFileStorage,
    *,
    firm_id: str,
    matter_id: str,
    user_id: str,
    title: str,
    body: str,
    source_document_id: str | None = None,
) -> AICaseInstruction:
    source_rev: int | None = None
    if source_document_id:
        src = db.get(Document, source_document_id)
        if not src or src.firm_id != firm_id or src.matter_id != matter_id:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Resource not found.")
        source_rev = src.source_revision

    ins_id = f"ains_{uuid.uuid4().hex[:16]}"
    enc_title = storage.encrypt_scoped_text(
        title.strip(),
        aad=ai_instruction_title_aad(ins_id, matter_id, firm_id),
    )
    enc_body = storage.encrypt_scoped_text(
        body.strip(),
        aad=ai_instruction_body_aad(ins_id, matter_id, firm_id),
    )
    content_hash = sha256_text(f"{title.strip()}\n---\n{body.strip()}")
    now = utcnow()
    row = AICaseInstruction(
        id=ins_id,
        firm_id=firm_id,
        matter_id=matter_id,
        source_document_id=source_document_id,
        source_revision=source_rev,
        title_ciphertext_b64=enc_title.ciphertext_b64,
        title_nonce_b64=enc_title.nonce_b64,
        body_ciphertext_b64=enc_body.ciphertext_b64,
        body_nonce_b64=enc_body.nonce_b64,
        key_id=enc_body.key_id,
        encryption_algorithm=enc_body.algorithm,
        content_sha256=content_hash,
        version=1,
        status="active",
        created_by=user_id,
        updated_by=user_id,
        created_at=now,
        updated_at=now,
    )
    db.add(row)
    record_audit_event(
        db,
        actor_user_id=user_id,
        firm_id=firm_id,
        matter_id=matter_id,
        action="ai.instruction.create",
        target_type="ai_case_instruction",
        target_id=ins_id,
        outcome="succeeded",
        metadata={"version": 1, "content_sha256": content_hash},
    )
    db.commit()
    db.refresh(row)
    return row


def update_case_instruction(
    db: Session,
    storage: EncryptedFileStorage,
    *,
    row: AICaseInstruction,
    user_id: str,
    title: str | None,
    body: str | None,
) -> AICaseInstruction:
    current_title = _decrypt_ai_text_safe(
        storage,
        row.title_ciphertext_b64,
        nonce_b64=row.title_nonce_b64,
        aad=ai_instruction_title_aad(row.id, row.matter_id, row.firm_id),
        key_id=row.key_id,
        record_type="instruction_title",
        record_id=row.id,
    )
    current_body = _decrypt_ai_text_safe(
        storage,
        row.body_ciphertext_b64,
        nonce_b64=row.body_nonce_b64,
        aad=ai_instruction_body_aad(row.id, row.matter_id, row.firm_id),
        key_id=row.key_id,
        record_type="instruction_body",
        record_id=row.id,
    )
    new_title = title.strip() if title is not None else current_title
    new_body = body.strip() if body is not None else current_body
    enc_title = storage.encrypt_scoped_text(
        new_title, aad=ai_instruction_title_aad(row.id, row.matter_id, row.firm_id)
    )
    enc_body = storage.encrypt_scoped_text(
        new_body, aad=ai_instruction_body_aad(row.id, row.matter_id, row.firm_id)
    )
    row.title_ciphertext_b64 = enc_title.ciphertext_b64
    row.title_nonce_b64 = enc_title.nonce_b64
    row.body_ciphertext_b64 = enc_body.ciphertext_b64
    row.body_nonce_b64 = enc_body.nonce_b64
    row.content_sha256 = sha256_text(f"{new_title}\n---\n{new_body}")
    row.version += 1
    row.updated_by = user_id
    row.updated_at = utcnow()
    record_audit_event(
        db,
        actor_user_id=user_id,
        firm_id=row.firm_id,
        matter_id=row.matter_id,
        action="ai.instruction.update",
        target_type="ai_case_instruction",
        target_id=row.id,
        outcome="succeeded",
        metadata={"version": row.version, "content_sha256": row.content_sha256},
    )
    db.commit()
    db.refresh(row)
    return row


def delete_case_instruction(
    db: Session,
    *,
    row: AICaseInstruction,
    user_id: str,
) -> AICaseInstruction:
    row.status = "deleted"
    row.version += 1
    row.updated_by = user_id
    row.updated_at = utcnow()
    record_audit_event(
        db,
        actor_user_id=user_id,
        firm_id=row.firm_id,
        matter_id=row.matter_id,
        action="ai.instruction.delete",
        target_type="ai_case_instruction",
        target_id=row.id,
        outcome="succeeded",
        metadata={"version": row.version},
    )
    db.commit()
    db.refresh(row)
    return row


# ---------------------------------------------------------------------------
# Staleness & context-change checks
# ---------------------------------------------------------------------------


def evaluate_request_freshness(
    db: Session,
    storage: EncryptedFileStorage,
    req: AIRequest,
) -> tuple[bool, bool, str | None]:
    """Return `(is_stale, context_changed, reason)` evaluated against live DB state."""
    is_stale = False
    context_changed = False
    reasons: list[str] = []

    branch = db.get(DocumentBranch, req.branch_id)
    if not branch or branch.head_revision_id != req.base_revision_id:
        is_stale = True
        reasons.append("branch_head_changed")
        # Even finer check: check if selected blocks changed on current head
        if branch and req.selected_text_sha256:
            head_rev = db.get(DocumentRevision, branch.head_revision_id)
            if head_rev:
                try:
                    head_content = decrypt_revision_content(storage, head_rev)
                    selected_ids = set(_json_loads_safe(req.selected_block_ids_json, []))
                    matching = [b for b in head_content.blocks if b.block_id in selected_ids]
                    if selected_text_digest(matching) != req.selected_text_sha256:
                        reasons.append("selected_text_changed")
                except Exception:
                    reasons.append("selected_text_unverifiable")

    snapshot = _json_loads_safe(req.instruction_snapshot_json, [])
    if snapshot:
        ids = [item["id"] for item in snapshot]
        live_rows = {
            r.id: r
            for r in db.scalars(
                select(AICaseInstruction).where(
                    AICaseInstruction.id.in_(ids),
                    AICaseInstruction.firm_id == req.firm_id,
                    AICaseInstruction.matter_id == req.matter_id,
                )
            ).all()
        }
        for item in snapshot:
            live = live_rows.get(item["id"])
            if (
                live is None
                or live.status != "active"
                or live.version != item["version"]
                or live.content_sha256 != item["content_sha256"]
            ):
                context_changed = True
                reasons.append("case_instruction_changed")
                break

    reason = ";".join(dict.fromkeys(reasons)) if reasons else None
    return is_stale, context_changed, reason


# ---------------------------------------------------------------------------
# Serialization helpers
# ---------------------------------------------------------------------------


def serialize_suggestion(
    db: Session,
    storage: EncryptedFileStorage,
    req: AIRequest,
    sug: AISuggestion,
) -> AISuggestionItem:
    is_stale_live, ctx_changed_live, stale_reason = evaluate_request_freshness(db, storage, req)
    payload_raw = _decrypt_ai_text_safe(
        storage,
        sug.result_ciphertext_b64,
        nonce_b64=sug.result_nonce_b64,
        aad=ai_suggestion_result_aad(
            sug.id,
            sug.ai_request_id,
            sug.editable_document_id,
            sug.matter_id,
            sug.firm_id,
        ),
        key_id=sug.result_key_id,
        record_type="suggestion_result",
        record_id=sug.id,
    )
    envelope = _json_loads_safe(payload_raw, {})
    return AISuggestionItem(
        id=sug.id,
        ai_request_id=sug.ai_request_id,
        attempt_id=sug.attempt_id,
        editable_document_id=sug.editable_document_id,
        branch_id=sug.branch_id,
        base_revision_id=sug.base_revision_id,
        action=sug.action,
        uncertainty_level=sug.uncertainty_level,
        prompt_version=sug.prompt_version,
        provider_id=sug.provider_id,
        evidence_links=_json_loads_safe(sug.evidence_links_json, []),
        context_changed=bool(sug.context_changed or ctx_changed_live),
        is_stale=bool(sug.is_stale or (is_stale_live and sug.decision == "pending")),
        stale_reason=stale_reason if (is_stale_live or ctx_changed_live) else None,
        decision=sug.decision,
        decided_by=sug.decided_by,
        decided_at=sug.decided_at,
        applied_revision_id=sug.applied_revision_id,
        undo_revision_id=sug.undo_revision_id,
        result=envelope.get("result", {}),
        warnings=envelope.get("warnings", []),
        created_at=sug.created_at,
        updated_at=sug.updated_at,
    )


def serialize_request(
    db: Session,
    storage: EncryptedFileStorage,
    req: AIRequest,
) -> AIRequestItem:
    is_stale_live, ctx_changed_live, _ = evaluate_request_freshness(db, storage, req)
    attempts = list(
        db.scalars(
            select(AIAttempt)
            .where(AIAttempt.ai_request_id == req.id)
            .order_by(AIAttempt.attempt_number.asc())
        ).all()
    )
    suggestions = list(
        db.scalars(
            select(AISuggestion)
            .where(AISuggestion.ai_request_id == req.id)
            .order_by(AISuggestion.created_at.desc())
        ).all()
    )
    return AIRequestItem(
        id=req.id,
        matter_id=req.matter_id,
        editable_document_id=req.editable_document_id,
        branch_id=req.branch_id,
        base_revision_id=req.base_revision_id,
        action=req.action,
        status=req.status,
        requested_by=req.requested_by,
        active_attempt_number=req.active_attempt_number,
        active_attempt_id=req.active_attempt_id,
        selected_block_ids=_json_loads_safe(req.selected_block_ids_json, []),
        context_changed=ctx_changed_live,
        is_stale=is_stale_live,
        error_code=req.error_code,
        error_message=req.error_message,
        attempts=[
            AIAttemptItem(
                id=a.id,
                attempt_number=a.attempt_number,
                provider_id=a.provider_id,
                prompt_name=a.prompt_name,
                prompt_version=a.prompt_version,
                prompt_sha256=a.prompt_sha256,
                status=a.status,
                error_code=a.error_code,
                error_message=a.error_message,
                started_at=a.started_at,
                completed_at=a.completed_at,
                created_at=a.created_at,
            )
            for a in attempts
        ],
        suggestions=[serialize_suggestion(db, storage, req, s) for s in suggestions],
        created_at=req.created_at,
        updated_at=req.updated_at,
    )


# ---------------------------------------------------------------------------
# Request creation, execution, delivery, cancel, retry
# ---------------------------------------------------------------------------


def _build_context_for_stored_request(
    db: Session,
    storage: EncryptedFileStorage,
    req: AIRequest,
    *,
    role: str,
) -> BuiltAIContext:
    editable_doc = db.get(EditableDocument, req.editable_document_id)
    branch = db.get(DocumentBranch, req.branch_id)
    base_rev = db.get(DocumentRevision, req.base_revision_id)
    if not editable_doc or not branch or not base_rev:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Resource not found.")

    user_instruction: str | None = None
    if req.instruction_ciphertext_b64 and req.instruction_nonce_b64:
        user_instruction = _decrypt_ai_text_safe(
            storage,
            req.instruction_ciphertext_b64,
            nonce_b64=req.instruction_nonce_b64,
            aad=ai_request_instruction_aad(
                req.id, req.editable_document_id, req.matter_id, req.firm_id
            ),
            key_id=req.instruction_key_id,
            record_type="request_instruction",
            record_id=req.id,
        )

    ins_snapshot = _json_loads_safe(req.instruction_snapshot_json, [])
    ins_ids = [item["id"] for item in ins_snapshot]
    # Only load instructions that are still active when executing; if deleted,
    # context builder wouldn't find them so we pass empty and mark context_changed.
    active_ins_ids = list(
        db.scalars(
            select(AICaseInstruction.id).where(
                AICaseInstruction.id.in_(ins_ids),
                AICaseInstruction.firm_id == req.firm_id,
                AICaseInstruction.matter_id == req.matter_id,
                AICaseInstruction.status == "active",
            )
        ).all()
    ) if ins_ids else []

    src_snapshot = _json_loads_safe(req.source_snapshot_json, [])
    src_ids = [item["document_id"] for item in src_snapshot]

    return build_ai_context(
        db,
        storage,
        firm_id=req.firm_id,
        matter_id=req.matter_id,
        user_id=req.requested_by or "unknown",
        authorized_role=role,
        editable_doc=editable_doc,
        branch=branch,
        base_revision=base_rev,
        action=req.action,
        selected_block_ids=_json_loads_safe(req.selected_block_ids_json, []),
        case_instruction_ids=active_ins_ids,
        source_document_ids=src_ids,
        comparison_revision_id=req.comparison_revision_id,
        comparison_source_document_id=req.comparison_source_document_id,
        user_instruction=user_instruction,
    )


def create_ai_request(
    db: Session,
    storage: EncryptedFileStorage,
    *,
    firm_id: str,
    matter_id: str,
    user_id: str,
    authorized_role: str,
    editable_doc: EditableDocument,
    branch: DocumentBranch,
    base_revision: DocumentRevision,
    action: str,
    selected_block_ids: list[str],
    user_instruction: str | None,
    case_instruction_ids: list[str],
    source_document_ids: list[str],
    comparison_revision_id: str | None = None,
    comparison_source_document_id: str | None = None,
    idempotency_key: str | None = None,
    execute_immediately: bool = True,
) -> tuple[AIRequest, bool]:
    """Create a queued AIRequest + initial AIAttempt. Returns `(request, replayed)`."""
    if idempotency_key:
        existing = db.scalar(
            select(AIRequest).where(
                AIRequest.matter_id == matter_id,
                AIRequest.idempotency_key == idempotency_key,
            )
        )
        if existing:
            if existing.editable_document_id != editable_doc.id or existing.action != action:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail={
                        "code": "ai_idempotency_conflict",
                        "message": "Idempotency key is already bound to a different document or action.",
                    },
                )
            return existing, True

    ctx = build_ai_context(
        db,
        storage,
        firm_id=firm_id,
        matter_id=matter_id,
        user_id=user_id,
        authorized_role=authorized_role,
        editable_doc=editable_doc,
        branch=branch,
        base_revision=base_revision,
        action=action,
        selected_block_ids=selected_block_ids,
        case_instruction_ids=case_instruction_ids,
        source_document_ids=source_document_ids,
        comparison_revision_id=comparison_revision_id,
        comparison_source_document_id=comparison_source_document_id,
        user_instruction=user_instruction,
    )

    prompt_file = PROMPT_FILE_MAP[action]
    prompt_tpl = load_prompt(prompt_file)

    req_id = f"aireq_{uuid.uuid4().hex[:16]}"
    attempt_id = f"aiatt_{uuid.uuid4().hex[:16]}"
    now = utcnow()

    enc_ins_ct = None
    enc_ins_nonce = None
    enc_ins_key = None
    if user_instruction and user_instruction.strip():
        enc = storage.encrypt_scoped_text(
            user_instruction.strip(),
            aad=ai_request_instruction_aad(req_id, editable_doc.id, matter_id, firm_id),
        )
        enc_ins_ct = enc.ciphertext_b64
        enc_ins_nonce = enc.nonce_b64
        enc_ins_key = enc.key_id

    req = AIRequest(
        id=req_id,
        firm_id=firm_id,
        matter_id=matter_id,
        editable_document_id=editable_doc.id,
        branch_id=branch.id,
        base_revision_id=base_revision.id,
        comparison_revision_id=comparison_revision_id,
        comparison_source_document_id=comparison_source_document_id,
        base_content_sha256=base_revision.content_sha256,
        selected_block_ids_json=json.dumps(ctx.selected_block_ids),
        selected_text_sha256=ctx.selected_text_sha256,
        instruction_snapshot_json=json.dumps(ctx.instruction_snapshot, sort_keys=True),
        instruction_snapshot_sha256=ctx.instruction_snapshot_sha256,
        source_snapshot_json=json.dumps(ctx.source_snapshot, sort_keys=True),
        action=action,
        status="queued",
        requested_by=user_id,
        active_attempt_number=1,
        active_attempt_id=attempt_id,
        idempotency_key=idempotency_key,
        instruction_ciphertext_b64=enc_ins_ct,
        instruction_nonce_b64=enc_ins_nonce,
        instruction_key_id=enc_ins_key,
        created_at=now,
        updated_at=now,
    )
    attempt = AIAttempt(
        id=attempt_id,
        ai_request_id=req_id,
        firm_id=firm_id,
        matter_id=matter_id,
        attempt_number=1,
        provider_id=_PROVIDER.provider_id,
        prompt_name=prompt_tpl.name,
        prompt_version=prompt_tpl.version,
        prompt_sha256=prompt_tpl.sha256,
        status="queued",
        created_at=now,
    )
    db.add(req)
    db.flush()
    db.add(attempt)
    record_audit_event(
        db,
        actor_user_id=user_id,
        firm_id=firm_id,
        matter_id=matter_id,
        action="ai.request.create",
        target_type="ai_request",
        target_id=req_id,
        outcome="succeeded",
        metadata={
            "ai_action": action,
            "base_revision_id": base_revision.id,
            "branch_id": branch.id,
            "attempt_id": attempt_id,
            "prompt_version": prompt_tpl.version,
        },
    )
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        if idempotency_key:
            existing = db.scalar(
                select(AIRequest).where(
                    AIRequest.matter_id == matter_id,
                    AIRequest.idempotency_key == idempotency_key,
                )
            )
            if existing:
                if existing.editable_document_id != editable_doc.id or existing.action != action:
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail={
                            "code": "ai_idempotency_conflict",
                            "message": "Idempotency key is already bound to a different document or action.",
                        },
                    )
                return existing, True
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": "ai_request_conflict", "message": "Concurrent request conflict; please retry."},
        )
    db.refresh(req)

    if execute_immediately:
        deliver_ai_reply(
            db,
            storage,
            req=req,
            actor_user_id=user_id,
            authorized_role=authorized_role,
            attempt_id=attempt_id,
            delivery_idempotency_key=f"auto_{attempt_id}",
        )
        db.refresh(req)

    return req, False


def deliver_ai_reply(
    db: Session,
    storage: EncryptedFileStorage,
    *,
    req: AIRequest,
    actor_user_id: str,
    authorized_role: str,
    attempt_id: str | None = None,
    delivery_idempotency_key: str | None = None,
    override_proposed_text: str | None = None,
    simulate_error_code: str | None = None,
    simulate_error_message: str | None = None,
) -> tuple[AISuggestion | None, bool, str]:
    """Deliver a provider reply (normal, delayed, duplicate, failed, or old-attempt).

    Returns `(suggestion_or_none, replayed, status_reason)`.
    """
    target_attempt_id = attempt_id or req.active_attempt_id
    attempt = db.get(AIAttempt, target_attempt_id) if target_attempt_id else None
    if not attempt or attempt.ai_request_id != req.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Resource not found.")

    delivery_key = delivery_idempotency_key or f"deliv_{attempt.id}"

    # Duplicate delivery idempotency check.
    existing_sug = db.scalar(
        select(AISuggestion).where(
            AISuggestion.ai_request_id == req.id,
            AISuggestion.attempt_id == attempt.id,
            AISuggestion.delivery_idempotency_key == delivery_key,
        )
    )
    if existing_sug:
        return existing_sug, True, "duplicate_replayed"

    now = utcnow()

    # Fence 1: terminal requests (cancelled, accepted, rejected, stale) must never accept a reply.
    if req.status not in DELIVER_ALLOWED_REQUEST_STATES:
        if req.status == "cancelled":
            attempt.status = "cancelled"
        elif attempt.status in {"queued", "running"}:
            attempt.status = "superseded"
        attempt.completed_at = attempt.completed_at or now
        record_audit_event(
            db,
            actor_user_id=actor_user_id,
            firm_id=req.firm_id,
            matter_id=req.matter_id,
            action=f"ai.reply.ignored_{req.status}",
            target_type="ai_request",
            target_id=req.id,
            outcome="denied",
            metadata={"attempt_id": attempt.id, "request_status": req.status},
        )
        db.commit()
        return None, False, f"request_{req.status}"

    # Fence 2: old retry attempt must never overwrite a newer attempt.
    if target_attempt_id != req.active_attempt_id or attempt.attempt_number != req.active_attempt_number:
        attempt.status = "superseded"
        attempt.completed_at = now
        record_audit_event(
            db,
            actor_user_id=actor_user_id,
            firm_id=req.firm_id,
            matter_id=req.matter_id,
            action="ai.reply.ignored_superseded_attempt",
            target_type="ai_request",
            target_id=req.id,
            outcome="denied",
            metadata={
                "attempt_id": attempt.id,
                "active_attempt_id": req.active_attempt_id,
            },
        )
        db.commit()
        return None, False, "superseded_attempt"

    # Simulated / provider failure (sanitized error message; never persists arbitrary caller text).
    if simulate_error_code:
        clean_code, safe_message = _sanitize_error_code_and_message(
            simulate_error_code, simulate_error_message
        )
        attempt.status = "failed"
        attempt.error_code = clean_code
        attempt.error_message = safe_message[:255]
        attempt.completed_at = now
        req.status = "failed"
        req.error_code = clean_code
        req.error_message = safe_message[:255]
        req.updated_at = now
        record_audit_event(
            db,
            actor_user_id=actor_user_id,
            firm_id=req.firm_id,
            matter_id=req.matter_id,
            action="ai.reply.failed",
            target_type="ai_request",
            target_id=req.id,
            outcome="failed",
            metadata={"attempt_id": attempt.id, "error_code": clean_code},
        )
        db.commit()
        return None, False, "provider_failed"

    req_id = req.id
    req_firm_id = req.firm_id
    req_matter_id = req.matter_id
    att_id = attempt.id
    attempt.status = "running"
    attempt.started_at = attempt.started_at or now
    req.status = "running"
    req.updated_at = now
    db.flush()

    try:
        ctx = _build_context_for_stored_request(db, storage, req, role=authorized_role)
        output = _PROVIDER.execute(
            req.action,
            ctx,
            override_proposed_text=override_proposed_text,
        )
        validated_result = validate_ai_result(req.action, output.result, ctx)
    except AIGuardrailError as exc:
        attempt.status = "failed"
        attempt.error_code = exc.code
        attempt.error_message = exc.message[:255]
        attempt.completed_at = utcnow()
        req.status = "failed"
        req.error_code = exc.code
        req.error_message = exc.message[:255]
        req.updated_at = utcnow()
        record_audit_event(
            db,
            actor_user_id=actor_user_id,
            firm_id=req_firm_id,
            matter_id=req_matter_id,
            action="ai.reply.guardrail_rejected",
            target_type="ai_request",
            target_id=req_id,
            outcome="failed",
            metadata={"attempt_id": att_id, "error_code": exc.code},
        )
        db.commit()
        return None, False, exc.code
    except Exception as exc:
        if isinstance(exc, (StorageError, StorageIntegrityError)):
            get_metrics().inc_storage_failure()
        logger.error(
            "Unexpected AI execution failure for request %s attempt %s (%s).",
            req_id,
            att_id,
            type(exc).__name__,
        )
        db.rollback()
        fail_now = utcnow()
        safe_msg = "AI execution failed safely. Current draft was not modified."

        # Atomic guarded updates prevent overwriting terminal, already-delivered,
        # or newer-attempt state if another worker changed the row concurrently.
        attempt_update = db.execute(
            update(AIAttempt)
            .where(
                AIAttempt.id == att_id,
                AIAttempt.status.in_(("queued", "running")),
            )
            .values(
                status="failed",
                error_code="execution_error",
                error_message=safe_msg[:255],
                completed_at=fail_now,
            )
            .execution_options(synchronize_session=False)
        )
        req_update = db.execute(
            update(AIRequest)
            .where(
                AIRequest.id == req_id,
                AIRequest.active_attempt_id == att_id,
                AIRequest.status.in_(tuple(DELIVER_ALLOWED_REQUEST_STATES)),
            )
            .values(
                status="failed",
                error_code="execution_error",
                error_message=safe_msg[:255],
                updated_at=fail_now,
            )
            .execution_options(synchronize_session=False)
        )
        if attempt_update.rowcount == 1 or req_update.rowcount == 1:
            record_audit_event(
                db,
                actor_user_id=actor_user_id,
                firm_id=req_firm_id,
                matter_id=req_matter_id,
                action="ai.reply.failed",
                target_type="ai_request",
                target_id=req_id,
                outcome="failed",
                metadata={
                    "attempt_id": att_id,
                    "error_code": "execution_error",
                    "request_transitioned": req_update.rowcount == 1,
                },
            )
            db.commit()
            if req_update.rowcount == 1:
                return None, False, "execution_error"

        db.rollback()
        live_req = db.get(AIRequest, req_id)
        if live_req is not None and live_req.active_attempt_id != att_id:
            return None, False, "superseded_attempt"
        if live_req is not None and live_req.status not in DELIVER_ALLOWED_REQUEST_STATES:
            return None, False, f"request_{live_req.status}"
        return None, False, "execution_error"

    is_stale_live, ctx_changed_live, _ = evaluate_request_freshness(db, storage, req)
    sug_id = f"aisug_{uuid.uuid4().hex[:16]}"
    envelope_json = json.dumps(
        {"result": validated_result, "warnings": output.warnings},
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    enc = storage.encrypt_scoped_text(
        envelope_json,
        aad=ai_suggestion_result_aad(
            sug_id,
            req.id,
            req.editable_document_id,
            req.matter_id,
            req.firm_id,
        ),
    )

    # Non-sensitive provenance links only (zero plaintext quotes stored unencrypted).
    evidence_links = [
        {
            "document_id": s.get("document_id"),
            "source_id": s.get("source_id"),
            "source_revision": s.get("source_revision"),
            "status": s.get("status"),
            "superseded": s.get("superseded", False),
        }
        for s in _json_loads_safe(req.source_snapshot_json, [])
    ]

    suggestion = AISuggestion(
        id=sug_id,
        ai_request_id=req.id,
        attempt_id=attempt.id,
        firm_id=req.firm_id,
        matter_id=req.matter_id,
        editable_document_id=req.editable_document_id,
        branch_id=req.branch_id,
        base_revision_id=req.base_revision_id,
        base_content_sha256=req.base_content_sha256,
        selected_text_sha256=req.selected_text_sha256,
        action=req.action,
        uncertainty_level=output.uncertainty_level,
        prompt_version=attempt.prompt_version,
        provider_id=output.provider_id,
        delivery_idempotency_key=delivery_key,
        evidence_links_json=json.dumps(evidence_links, sort_keys=True),
        context_changed=ctx_changed_live,
        is_stale=is_stale_live,
        result_ciphertext_b64=enc.ciphertext_b64,
        result_nonce_b64=enc.nonce_b64,
        result_key_id=enc.key_id,
        encryption_algorithm=enc.algorithm,
        result_sha256=sha256_text(envelope_json),
        decision="stale" if is_stale_live else "pending",
        created_at=now,
        updated_at=now,
    )
    attempt.status = "succeeded"
    attempt.completed_at = now
    req.status = "stale" if is_stale_live else "waiting_for_review"
    req.error_code = None
    req.error_message = None
    req.updated_at = now

    db.add(suggestion)
    record_audit_event(
        db,
        actor_user_id=actor_user_id,
        firm_id=req.firm_id,
        matter_id=req.matter_id,
        action="ai.reply.delivered",
        target_type="ai_suggestion",
        target_id=sug_id,
        outcome="succeeded",
        metadata={
            "request_id": req.id,
            "attempt_id": attempt.id,
            "is_stale": is_stale_live,
            "context_changed": ctx_changed_live,
            "result_sha256": suggestion.result_sha256,
        },
    )
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        existing = db.scalar(
            select(AISuggestion).where(
                AISuggestion.ai_request_id == req_id,
                AISuggestion.attempt_id == att_id,
                AISuggestion.delivery_idempotency_key == delivery_key,
            )
        )
        if existing is not None:
            return existing, True, "duplicate_replayed"
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "ai_request_conflict",
                "message": "Concurrent AI delivery conflict; please retry.",
            },
        ) from None
    db.refresh(suggestion)
    return suggestion, False, "delivered_stale" if is_stale_live else "delivered"


def cancel_ai_request(db: Session, *, req: AIRequest, user_id: str) -> AIRequest:
    if req.status in {"accepted", "rejected"}:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Cannot cancel an AI request that has already been decided.",
        )
    now = utcnow()
    req.status = "cancelled"
    req.cancelled_by = user_id
    req.cancelled_at = now
    req.updated_at = now
    if req.active_attempt_id:
        active_att = db.get(AIAttempt, req.active_attempt_id)
        if active_att and active_att.status in {"queued", "running"}:
            active_att.status = "cancelled"
            active_att.completed_at = now
    db.execute(
        update(AISuggestion)
        .where(AISuggestion.ai_request_id == req.id, AISuggestion.decision == "pending")
        .values(decision="ignored", updated_at=now)
    )
    record_audit_event(
        db,
        actor_user_id=user_id,
        firm_id=req.firm_id,
        matter_id=req.matter_id,
        action="ai.request.cancel",
        target_type="ai_request",
        target_id=req.id,
        outcome="succeeded",
    )
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": "ai_request_conflict", "message": "Concurrent request conflict; please retry."},
        )
    db.refresh(req)
    return req


def retry_ai_request(
    db: Session,
    *,
    req: AIRequest,
    user_id: str,
) -> tuple[AIRequest, AIAttempt]:
    if req.status not in RETRY_ALLOWED_REQUEST_STATES:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "ai_invalid_transition",
                "message": f"Cannot retry an AI request in '{req.status}' state.",
            },
        )
    now = utcnow()
    if req.active_attempt_id:
        prev_att = db.get(AIAttempt, req.active_attempt_id)
        if prev_att and prev_att.status in {"queued", "running"}:
            prev_att.status = "superseded"
            prev_att.completed_at = now

    prompt_tpl = load_prompt(PROMPT_FILE_MAP[req.action])
    new_num = req.active_attempt_number + 1
    new_att_id = f"aiatt_{uuid.uuid4().hex[:16]}"
    new_att = AIAttempt(
        id=new_att_id,
        ai_request_id=req.id,
        firm_id=req.firm_id,
        matter_id=req.matter_id,
        attempt_number=new_num,
        provider_id=_PROVIDER.provider_id,
        prompt_name=prompt_tpl.name,
        prompt_version=prompt_tpl.version,
        prompt_sha256=prompt_tpl.sha256,
        status="queued",
        created_at=now,
    )
    req.active_attempt_number = new_num
    req.active_attempt_id = new_att_id
    req.status = "queued"
    req.error_code = None
    req.error_message = None
    req.cancelled_by = None
    req.cancelled_at = None
    req.updated_at = now
    db.add(new_att)
    record_audit_event(
        db,
        actor_user_id=user_id,
        firm_id=req.firm_id,
        matter_id=req.matter_id,
        action="ai.request.retry",
        target_type="ai_request",
        target_id=req.id,
        outcome="succeeded",
        metadata={"new_attempt_id": new_att_id, "attempt_number": new_num},
    )
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": "ai_request_conflict", "message": "Concurrent request conflict; please retry."},
        )
    db.refresh(req)
    db.refresh(new_att)
    return req, new_att


# ---------------------------------------------------------------------------
# Explicit human acceptance, rejection, undo & feedback
# ---------------------------------------------------------------------------


def accept_ai_suggestion(
    db: Session,
    storage: EncryptedFileStorage,
    *,
    req: AIRequest,
    sug: AISuggestion,
    user_id: str,
    accept_idempotency_key: str | None = None,
    change_summary: str | None = None,
) -> tuple[AISuggestion, DocumentRevision, bool]:
    """Explicitly accept a rewrite suggestion, creating ONE normal immutable branch revision."""
    if sug.action != "rewrite_text":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Only rewrite_text suggestions can be applied to a document.",
        )

    # Idempotency: repeating acceptance returns the original applied revision.
    if sug.decision == "accepted" and sug.applied_revision_id:
        applied = db.get(DocumentRevision, sug.applied_revision_id)
        if applied:
            return sug, applied, True

    if req.status == "cancelled" or sug.decision == "ignored":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": "ai_request_cancelled", "message": "This AI request was cancelled and cannot be applied."},
        )

    if sug.decision == "rejected":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": "ai_suggestion_rejected", "message": "Rejected suggestions cannot be accepted."},
        )

    if sug.decision == "undone":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": "ai_suggestion_undone", "message": "Undone suggestions cannot be re-accepted. Request a fresh proposal."},
        )

    if sug.decision == "stale":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "ai_suggestion_stale",
                "message": "The document branch changed since this suggestion was generated. Generate a fresh proposal.",
            },
        )

    if sug.decision != "pending":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "ai_invalid_transition",
                "message": f"Suggestion in '{sug.decision}' state cannot be accepted.",
            },
        )

    is_stale, context_changed, reason = evaluate_request_freshness(db, storage, req)
    if is_stale:
        sug.is_stale = True
        sug.decision = "stale"
        sug.updated_at = utcnow()
        req.status = "stale"
        req.updated_at = utcnow()
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "ai_suggestion_stale",
                "message": "The document branch changed since this suggestion was generated. Generate a fresh proposal.",
                "reason": reason,
            },
        )

    if context_changed:
        sug.context_changed = True
        sug.updated_at = utcnow()
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "ai_context_changed",
                "message": "Case instructions referenced by this suggestion were modified or deleted. Review and request a fresh proposal.",
                "reason": reason,
            },
        )

    editable_doc = db.get(EditableDocument, sug.editable_document_id)
    branch = db.get(DocumentBranch, sug.branch_id)
    base_rev = db.get(DocumentRevision, sug.base_revision_id)
    if not editable_doc or not branch or not base_rev:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Resource not found.")

    try:
        base_content = decrypt_revision_content(storage, base_rev)
    except (StorageError, StorageIntegrityError, ValueError) as exc:
        get_metrics().inc_storage_failure()
        logger.error(
            "Failed to decrypt AI base revision %s (%s).",
            base_rev.id,
            type(exc).__name__,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="AI record integrity check failed.",
        ) from None
    payload_raw = _decrypt_ai_text_safe(
        storage,
        sug.result_ciphertext_b64,
        nonce_b64=sug.result_nonce_b64,
        aad=ai_suggestion_result_aad(
            sug.id, sug.ai_request_id, sug.editable_document_id, sug.matter_id, sug.firm_id
        ),
        key_id=sug.result_key_id,
        record_type="suggestion_result",
        record_id=sug.id,
    )
    envelope = _json_loads_safe(payload_raw, {})
    changes = envelope.get("result", {}).get("proposed_changes", [])
    replacements = {c["block_id"]: c["proposed_text"] for c in changes if "block_id" in c and "proposed_text" in c}
    if not replacements:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Suggestion contains no applicable changes.")

    new_blocks: list[DocumentBlockSchema] = []
    for blk in base_content.blocks:
        if blk.block_id in replacements:
            new_blocks.append(
                DocumentBlockSchema(
                    block_id=blk.block_id,
                    kind=blk.kind,
                    level=blk.level,
                    text=replacements[blk.block_id],
                    runs=None,
                )
            )
        else:
            new_blocks.append(blk)

    new_content = StructuredContentSchema(blocks=new_blocks)
    max_num = db.scalar(
        select(func.max(DocumentRevision.revision_number)).where(
            DocumentRevision.editable_document_id == editable_doc.id
        )
    ) or 0
    new_rev_id = f"rev_{uuid.uuid4().hex[:16]}"
    new_rev_num = max_num + 1
    _, digest, encrypted = encrypt_revision_content(
        storage,
        revision_id=new_rev_id,
        editable_document_id=editable_doc.id,
        matter_id=editable_doc.matter_id,
        firm_id=editable_doc.firm_id,
        content=new_content,
    )
    now = utcnow()
    idem_key = accept_idempotency_key or f"ai_accept_{sug.id}"
    new_rev = DocumentRevision(
        id=new_rev_id,
        editable_document_id=editable_doc.id,
        firm_id=editable_doc.firm_id,
        matter_id=editable_doc.matter_id,
        revision_number=new_rev_num,
        parent_revision_id=base_rev.id,
        branch_id=branch.id,
        author_id=user_id,
        change_summary=(change_summary or "Accepted AI rewrite suggestion")[:255],
        content_sha256=digest,
        block_count=len(new_content.blocks),
        content_ciphertext_b64=encrypted.ciphertext_b64,
        content_nonce_b64=encrypted.nonce_b64,
        content_key_id=encrypted.key_id,
        encryption_algorithm=encrypted.algorithm,
        idempotency_key=idem_key,
        metadata_json=json.dumps(
            {
                "origin": "ai_suggestion_accepted",
                "ai_suggestion_id": sug.id,
                "ai_request_id": req.id,
                "base_revision_id": base_rev.id,
            },
            sort_keys=True,
        ),
        created_at=now,
    )
    db.add(new_rev)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "ai_idempotency_conflict",
                "message": "Acceptance idempotency key is already used by another revision on this document.",
            },
        )

    # Atomic CAS update on branch head (require branch remains active).
    cas = db.execute(
        update(DocumentBranch)
        .where(
            DocumentBranch.id == branch.id,
            DocumentBranch.head_revision_id == base_rev.id,
            DocumentBranch.status == "active",
        )
        .values(
            head_revision_id=new_rev_id,
            head_revision_number=new_rev_num,
            updated_at=now,
        )
    )
    if cas.rowcount != 1:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": "ai_suggestion_stale", "message": "Branch head changed concurrently."},
        )

    if branch.is_default:
        editable_doc.current_revision_id = new_rev_id
        editable_doc.current_revision_number = new_rev_num
        editable_doc.updated_at = now

    # Accepting AI suggestions follows normal review rules: prior approvals are invalidated.
    supersede_approved_reviews_for_branch(db, branch.id, new_rev_id)

    sug.decision = "accepted"
    sug.decided_by = user_id
    sug.decided_at = now
    sug.accept_idempotency_key = idem_key
    sug.applied_revision_id = new_rev_id
    sug.updated_at = now
    req.status = "accepted"
    req.updated_at = now

    sync_seq = bump_sync_seq(db, editable_doc.id)
    record_audit_event(
        db,
        actor_user_id=user_id,
        firm_id=req.firm_id,
        matter_id=req.matter_id,
        action="ai.suggestion.accept",
        target_type="ai_suggestion",
        target_id=sug.id,
        outcome="succeeded",
        metadata={
            "request_id": req.id,
            "base_revision_id": base_rev.id,
            "applied_revision_id": new_rev_id,
            "branch_id": branch.id,
        },
    )
    db.commit()
    db.refresh(sug)
    db.refresh(new_rev)

    publish_document_event(
        db,
        ServerEventEnvelope(
            type="revision_saved",
            editable_document_id=editable_doc.id,
            seq=sync_seq,
            branch_id=branch.id,
            revision_id=new_rev_id,
            revision_number=new_rev_num,
            actor_user_id=user_id,
        ),
    )
    return sug, new_rev, False


def reject_ai_suggestion(
    db: Session,
    *,
    req: AIRequest,
    sug: AISuggestion,
    user_id: str,
) -> AISuggestion:
    if sug.decision not in REJECT_ALLOWED_SUGGESTION_STATES:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "ai_invalid_transition",
                "message": f"Suggestion in '{sug.decision}' state cannot be rejected.",
            },
        )
    now = utcnow()
    sug.decision = "rejected"
    sug.decided_by = user_id
    sug.decided_at = now
    sug.updated_at = now
    req.status = "rejected"
    req.updated_at = now
    record_audit_event(
        db,
        actor_user_id=user_id,
        firm_id=req.firm_id,
        matter_id=req.matter_id,
        action="ai.suggestion.reject",
        target_type="ai_suggestion",
        target_id=sug.id,
        outcome="succeeded",
        metadata={"request_id": req.id},
    )
    db.commit()
    db.refresh(sug)
    return sug


def undo_ai_suggestion(
    db: Session,
    storage: EncryptedFileStorage,
    *,
    req: AIRequest,
    sug: AISuggestion,
    user_id: str,
    idempotency_key: str | None = None,
) -> tuple[AISuggestion, DocumentRevision, bool]:
    """Create a new immutable revision restoring pre-accept content (never deletes history)."""
    if sug.decision == "undone" and sug.undo_revision_id:
        existing = db.get(DocumentRevision, sug.undo_revision_id)
        if existing:
            return sug, existing, True

    if sug.decision != "accepted" or not sug.applied_revision_id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Only an accepted suggestion can be undone.",
        )

    editable_doc = db.get(EditableDocument, sug.editable_document_id)
    branch = db.get(DocumentBranch, sug.branch_id)
    base_rev = db.get(DocumentRevision, sug.base_revision_id)
    if not editable_doc or not branch or not base_rev:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Resource not found.")

    if branch.status != "active":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "branch_not_active",
                "message": "Cannot undo an AI suggestion on a branch that is no longer active.",
            },
        )

    if branch.head_revision_id != sug.applied_revision_id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Cannot undo automatically because newer revisions exist on the branch.",
        )

    try:
        base_content = decrypt_revision_content(storage, base_rev)
    except (StorageError, StorageIntegrityError, ValueError) as exc:
        get_metrics().inc_storage_failure()
        logger.error(
            "Failed to decrypt AI undo base revision %s (%s).",
            base_rev.id,
            type(exc).__name__,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="AI record integrity check failed.",
        ) from None
    max_num = db.scalar(
        select(func.max(DocumentRevision.revision_number)).where(
            DocumentRevision.editable_document_id == editable_doc.id
        )
    ) or 0
    undo_rev_id = f"rev_{uuid.uuid4().hex[:16]}"
    undo_rev_num = max_num + 1
    _, digest, encrypted = encrypt_revision_content(
        storage,
        revision_id=undo_rev_id,
        editable_document_id=editable_doc.id,
        matter_id=editable_doc.matter_id,
        firm_id=editable_doc.firm_id,
        content=base_content,
    )
    now = utcnow()
    undo_rev = DocumentRevision(
        id=undo_rev_id,
        editable_document_id=editable_doc.id,
        firm_id=editable_doc.firm_id,
        matter_id=editable_doc.matter_id,
        revision_number=undo_rev_num,
        parent_revision_id=sug.applied_revision_id,
        branch_id=branch.id,
        author_id=user_id,
        change_summary=f"Undo AI suggestion (restored rev {base_rev.revision_number})",
        content_sha256=digest,
        block_count=len(base_content.blocks),
        content_ciphertext_b64=encrypted.ciphertext_b64,
        content_nonce_b64=encrypted.nonce_b64,
        content_key_id=encrypted.key_id,
        encryption_algorithm=encrypted.algorithm,
        idempotency_key=idempotency_key or f"ai_undo_{sug.id}",
        metadata_json=json.dumps(
            {
                "origin": "ai_suggestion_undone",
                "ai_suggestion_id": sug.id,
                "reverted_revision_id": sug.applied_revision_id,
                "restored_revision_id": base_rev.id,
            },
            sort_keys=True,
        ),
        created_at=now,
    )
    db.add(undo_rev)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "ai_idempotency_conflict",
                "message": "Undo idempotency key is already used by another revision on this document.",
            },
        )

    cas = db.execute(
        update(DocumentBranch)
        .where(
            DocumentBranch.id == branch.id,
            DocumentBranch.head_revision_id == sug.applied_revision_id,
            DocumentBranch.status == "active",
        )
        .values(
            head_revision_id=undo_rev_id,
            head_revision_number=undo_rev_num,
            updated_at=now,
        )
    )
    if cas.rowcount != 1:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "ai_suggestion_stale",
                "message": "Branch head changed or is no longer active.",
            },
        )

    if branch.is_default:
        editable_doc.current_revision_id = undo_rev_id
        editable_doc.current_revision_number = undo_rev_num
        editable_doc.updated_at = now

    supersede_approved_reviews_for_branch(db, branch.id, undo_rev_id)

    sug.decision = "undone"
    sug.undo_revision_id = undo_rev_id
    sug.updated_at = now

    sync_seq = bump_sync_seq(db, editable_doc.id)
    record_audit_event(
        db,
        actor_user_id=user_id,
        firm_id=req.firm_id,
        matter_id=req.matter_id,
        action="ai.suggestion.undo",
        target_type="ai_suggestion",
        target_id=sug.id,
        outcome="succeeded",
        metadata={"undo_revision_id": undo_rev_id},
    )
    db.commit()
    db.refresh(sug)
    db.refresh(undo_rev)

    publish_document_event(
        db,
        ServerEventEnvelope(
            type="revision_saved",
            editable_document_id=editable_doc.id,
            seq=sync_seq,
            branch_id=branch.id,
            revision_id=undo_rev_id,
            revision_number=undo_rev_num,
            actor_user_id=user_id,
        ),
    )
    return sug, undo_rev, False


def add_ai_feedback(
    db: Session,
    storage: EncryptedFileStorage,
    *,
    sug: AISuggestion,
    user_id: str,
    rating: str,
    note: str | None = None,
) -> AIFeedback:
    fb_id = f"aifb_{uuid.uuid4().hex[:16]}"
    ct = nonce = key_id = None
    if note and note.strip():
        enc = storage.encrypt_scoped_text(
            note.strip(),
            aad=ai_feedback_note_aad(fb_id, sug.id, sug.matter_id, sug.firm_id),
        )
        ct, nonce, key_id = enc.ciphertext_b64, enc.nonce_b64, enc.key_id
    fb = AIFeedback(
        id=fb_id,
        ai_suggestion_id=sug.id,
        firm_id=sug.firm_id,
        matter_id=sug.matter_id,
        author_id=user_id,
        rating=rating,
        note_ciphertext_b64=ct,
        note_nonce_b64=nonce,
        note_key_id=key_id,
    )
    db.add(fb)
    record_audit_event(
        db,
        actor_user_id=user_id,
        firm_id=sug.firm_id,
        matter_id=sug.matter_id,
        action="ai.suggestion.feedback",
        target_type="ai_suggestion",
        target_id=sug.id,
        outcome="succeeded",
        metadata={"rating": rating},
    )
    db.commit()
    db.refresh(fb)
    return fb
