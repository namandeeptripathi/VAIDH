"""Milestone 6 REST API: AI-assisted legal document intelligence."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.documents import get_storage
from app.api.editor import _require_editable_doc_action
from app.config import get_settings
from app.db import get_db
from app.models.ai import AICaseInstruction, AIRequest, AISuggestion
from app.models.branching import DocumentBranch
from app.models.editor import DocumentRevision
from app.models.identity import User
from app.schemas.ai import (
    AcceptAISuggestionRequest,
    AcceptAISuggestionResponse,
    AICaseInstructionCreateRequest,
    AICaseInstructionItem,
    AICaseInstructionUpdateRequest,
    AIFeedbackCreateRequest,
    AIRequestItem,
    AISuggestionItem,
    CreateAIRequestPayload,
    DeliverAIReplyPayload,
    RejectAISuggestionRequest,
    UndoAISuggestionRequest,
    UndoAISuggestionResponse,
)
from app.security.auth import get_current_user
from app.security.authorization import AuthorizationService, MatterAction
from app.services.ai_workflow import (
    accept_ai_suggestion,
    add_ai_feedback,
    cancel_ai_request,
    create_ai_request,
    create_case_instruction,
    delete_case_instruction,
    deliver_ai_reply,
    reject_ai_suggestion,
    retry_ai_request,
    serialize_case_instruction,
    serialize_request,
    serialize_suggestion,
    undo_ai_suggestion,
    update_case_instruction,
)
from app.services.storage import EncryptedFileStorage

def _set_no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


router = APIRouter(tags=["ai"], dependencies=[Depends(_set_no_store)])


# ---------------------------------------------------------------------------
# Case instructions CRUD (matter-scoped)
# ---------------------------------------------------------------------------


@router.get(
    "/matters/{matter_id}/ai/instructions",
    response_model=list[AICaseInstructionItem],
)
def list_instructions(
    matter_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    storage: EncryptedFileStorage = Depends(get_storage),
) -> list[AICaseInstructionItem]:
    ctx = AuthorizationService(db).require_matter_action(user, matter_id, MatterAction.READ)
    rows = db.scalars(
        select(AICaseInstruction)
        .where(
            AICaseInstruction.firm_id == ctx.matter.firm_id,
            AICaseInstruction.matter_id == ctx.matter.id,
            AICaseInstruction.status == "active",
        )
        .order_by(AICaseInstruction.updated_at.desc())
    ).all()
    return [serialize_case_instruction(storage, r) for r in rows]


@router.post(
    "/matters/{matter_id}/ai/instructions",
    response_model=AICaseInstructionItem,
    status_code=status.HTTP_201_CREATED,
)
def create_instruction(
    matter_id: str,
    payload: AICaseInstructionCreateRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    storage: EncryptedFileStorage = Depends(get_storage),
) -> AICaseInstructionItem:
    ctx = AuthorizationService(db).require_matter_action(user, matter_id, MatterAction.EDIT)
    row = create_case_instruction(
        db,
        storage,
        firm_id=ctx.matter.firm_id,
        matter_id=ctx.matter.id,
        user_id=user.id,
        title=payload.title,
        body=payload.body,
        source_document_id=payload.source_document_id,
    )
    return serialize_case_instruction(storage, row)


@router.patch(
    "/matters/{matter_id}/ai/instructions/{instruction_id}",
    response_model=AICaseInstructionItem,
)
def patch_instruction(
    matter_id: str,
    instruction_id: str,
    payload: AICaseInstructionUpdateRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    storage: EncryptedFileStorage = Depends(get_storage),
) -> AICaseInstructionItem:
    ctx = AuthorizationService(db).require_matter_action(user, matter_id, MatterAction.EDIT)
    row = db.get(AICaseInstruction, instruction_id)
    if (
        not row
        or row.firm_id != ctx.matter.firm_id
        or row.matter_id != ctx.matter.id
        or row.status != "active"
    ):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Resource not found.")
    updated = update_case_instruction(
        db,
        storage,
        row=row,
        user_id=user.id,
        title=payload.title,
        body=payload.body,
    )
    return serialize_case_instruction(storage, updated)


@router.delete(
    "/matters/{matter_id}/ai/instructions/{instruction_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def remove_instruction(
    matter_id: str,
    instruction_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> None:
    ctx = AuthorizationService(db).require_matter_action(user, matter_id, MatterAction.EDIT)
    row = db.get(AICaseInstruction, instruction_id)
    if (
        not row
        or row.firm_id != ctx.matter.firm_id
        or row.matter_id != ctx.matter.id
        or row.status != "active"
    ):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Resource not found.")
    delete_case_instruction(db, row=row, user_id=user.id)


# ---------------------------------------------------------------------------
# AI requests & lifecycle
# ---------------------------------------------------------------------------


@router.get(
    "/editable-documents/{editable_document_id}/ai/requests",
    response_model=list[AIRequestItem],
)
def list_ai_requests(
    editable_document_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    storage: EncryptedFileStorage = Depends(get_storage),
) -> list[AIRequestItem]:
    editable_doc, _role = _require_editable_doc_action(
        db, user, editable_document_id, MatterAction.READ
    )
    rows = db.scalars(
        select(AIRequest)
        .where(
            AIRequest.editable_document_id == editable_doc.id,
            AIRequest.firm_id == editable_doc.firm_id,
            AIRequest.matter_id == editable_doc.matter_id,
        )
        .order_by(AIRequest.created_at.desc())
        .limit(50)
    ).all()
    return [serialize_request(db, storage, r) for r in rows]


@router.post(
    "/editable-documents/{editable_document_id}/ai/requests",
    response_model=AIRequestItem,
    status_code=status.HTTP_201_CREATED,
)
def submit_ai_request(
    editable_document_id: str,
    payload: CreateAIRequestPayload,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    storage: EncryptedFileStorage = Depends(get_storage),
) -> AIRequestItem:
    # Rewrite produces edit proposals -> requires EDIT permission.
    # Read-only actions (summarize, identify_issues, compare_versions) allow READ.
    required_action = MatterAction.EDIT if payload.action == "rewrite_text" else MatterAction.READ
    editable_doc, role = _require_editable_doc_action(
        db, user, editable_document_id, required_action
    )
    branch = db.get(DocumentBranch, payload.branch_id)
    if (
        not branch
        or branch.editable_document_id != editable_doc.id
        or branch.firm_id != editable_doc.firm_id
        or branch.matter_id != editable_doc.matter_id
    ):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Resource not found.")

    base_rev_id = payload.base_revision_id or branch.head_revision_id
    base_rev = db.get(DocumentRevision, base_rev_id)
    if (
        not base_rev
        or base_rev.editable_document_id != editable_doc.id
        or base_rev.firm_id != editable_doc.firm_id
        or base_rev.matter_id != editable_doc.matter_id
    ):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Resource not found.")

    req, _replayed = create_ai_request(
        db,
        storage,
        firm_id=editable_doc.firm_id,
        matter_id=editable_doc.matter_id,
        user_id=user.id,
        authorized_role=role,
        editable_doc=editable_doc,
        branch=branch,
        base_revision=base_rev,
        action=payload.action,
        selected_block_ids=payload.selected_block_ids,
        user_instruction=payload.instruction,
        case_instruction_ids=payload.case_instruction_ids,
        source_document_ids=payload.source_document_ids,
        comparison_revision_id=payload.comparison_revision_id,
        comparison_source_document_id=payload.comparison_source_document_id,
        idempotency_key=payload.idempotency_key,
        execute_immediately=payload.execute_immediately,
    )
    return serialize_request(db, storage, req)


def _require_ai_request(
    db: Session,
    user: User,
    request_id: str,
    action: MatterAction,
) -> tuple[AIRequest, str]:
    req = db.get(AIRequest, request_id)
    if not req:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Resource not found.")
    ctx = AuthorizationService(db).require_matter_action(user, req.matter_id, action)
    return req, ctx.matter_membership.role


def _require_ai_suggestion(
    db: Session,
    user: User,
    suggestion_id: str,
    action: MatterAction,
) -> tuple[AIRequest, AISuggestion, str]:
    sug = db.get(AISuggestion, suggestion_id)
    if not sug:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Resource not found.")
    ctx = AuthorizationService(db).require_matter_action(user, sug.matter_id, action)
    req = db.get(AIRequest, sug.ai_request_id)
    if not req:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Resource not found.")
    return req, sug, ctx.matter_membership.role


@router.get("/ai/requests/{request_id}", response_model=AIRequestItem)
def get_ai_request(
    request_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    storage: EncryptedFileStorage = Depends(get_storage),
) -> AIRequestItem:
    req, _ = _require_ai_request(db, user, request_id, MatterAction.READ)
    return serialize_request(db, storage, req)


def _require_ai_request_mutator(
    db: Session,
    user: User,
    request_id: str,
) -> tuple[AIRequest, str]:
    """Require active EDIT permission, and requester ownership or partner role to mutate a request."""
    req = db.get(AIRequest, request_id)
    if not req:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Resource not found.")
    ctx = AuthorizationService(db).require_matter_action(user, req.matter_id, MatterAction.EDIT)
    role = ctx.matter_membership.role
    if role != "partner" and req.requested_by != user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the request owner or a partner may modify this AI request.",
        )
    return req, role


@router.post("/ai/requests/{request_id}/deliver")
def deliver_reply_endpoint(
    request_id: str,
    payload: DeliverAIReplyPayload,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    storage: EncryptedFileStorage = Depends(get_storage),
) -> dict:
    req, role = _require_ai_request_mutator(db, user, request_id)
    has_simulation_fields = any(
        val is not None
        for val in (
            payload.proposed_text,
            payload.simulate_error_code,
            payload.simulate_error_message,
        )
    )
    if has_simulation_fields and get_settings().env not in {"development", "test"}:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Simulated AI delivery fields are disabled outside development and test environments.",
        )
    sug, replayed, reason = deliver_ai_reply(
        db,
        storage,
        req=req,
        actor_user_id=user.id,
        authorized_role=role,
        attempt_id=payload.attempt_id,
        delivery_idempotency_key=payload.delivery_idempotency_key,
        override_proposed_text=payload.proposed_text,
        simulate_error_code=payload.simulate_error_code,
        simulate_error_message=payload.simulate_error_message,
    )
    db.refresh(req)
    return {
        "request": serialize_request(db, storage, req).model_dump(mode="json"),
        "suggestion": serialize_suggestion(db, storage, req, sug).model_dump(mode="json")
        if sug
        else None,
        "replayed": replayed,
        "reason": reason,
    }


@router.post("/ai/requests/{request_id}/cancel", response_model=AIRequestItem)
def cancel_request_endpoint(
    request_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    storage: EncryptedFileStorage = Depends(get_storage),
) -> AIRequestItem:
    req, _ = _require_ai_request_mutator(db, user, request_id)
    updated = cancel_ai_request(db, req=req, user_id=user.id)
    return serialize_request(db, storage, updated)


@router.post("/ai/requests/{request_id}/retry", response_model=AIRequestItem)
def retry_request_endpoint(
    request_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    storage: EncryptedFileStorage = Depends(get_storage),
) -> AIRequestItem:
    req, _ = _require_ai_request_mutator(db, user, request_id)
    updated, _new_att = retry_ai_request(db, req=req, user_id=user.id)
    return serialize_request(db, storage, updated)


# ---------------------------------------------------------------------------
# Suggestion accept / reject / undo / feedback
# ---------------------------------------------------------------------------


@router.post(
    "/ai/suggestions/{suggestion_id}/accept",
    response_model=AcceptAISuggestionResponse,
)
def accept_suggestion_endpoint(
    suggestion_id: str,
    payload: AcceptAISuggestionRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    storage: EncryptedFileStorage = Depends(get_storage),
) -> AcceptAISuggestionResponse:
    # Fresh live permission check on acceptance (ACCESS_REMOVED & invited_reviewer -> blocked).
    req, sug, _ = _require_ai_suggestion(db, user, suggestion_id, MatterAction.EDIT)
    updated_sug, new_rev, replayed = accept_ai_suggestion(
        db,
        storage,
        req=req,
        sug=sug,
        user_id=user.id,
        accept_idempotency_key=payload.accept_idempotency_key,
        change_summary=payload.change_summary,
    )
    return AcceptAISuggestionResponse(
        suggestion=serialize_suggestion(db, storage, req, updated_sug),
        revision_id=new_rev.id,
        revision_number=new_rev.revision_number,
        replayed=replayed,
    )


@router.post(
    "/ai/suggestions/{suggestion_id}/reject",
    response_model=AISuggestionItem,
)
def reject_suggestion_endpoint(
    suggestion_id: str,
    _payload: RejectAISuggestionRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    storage: EncryptedFileStorage = Depends(get_storage),
) -> AISuggestionItem:
    req, sug, _ = _require_ai_suggestion(db, user, suggestion_id, MatterAction.EDIT)
    updated_sug = reject_ai_suggestion(db, req=req, sug=sug, user_id=user.id)
    return serialize_suggestion(db, storage, req, updated_sug)


@router.post(
    "/ai/suggestions/{suggestion_id}/undo",
    response_model=UndoAISuggestionResponse,
)
def undo_suggestion_endpoint(
    suggestion_id: str,
    payload: UndoAISuggestionRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    storage: EncryptedFileStorage = Depends(get_storage),
) -> UndoAISuggestionResponse:
    req, sug, _ = _require_ai_suggestion(db, user, suggestion_id, MatterAction.EDIT)
    updated_sug, undo_rev, replayed = undo_ai_suggestion(
        db,
        storage,
        req=req,
        sug=sug,
        user_id=user.id,
        idempotency_key=payload.idempotency_key,
    )
    return UndoAISuggestionResponse(
        suggestion=serialize_suggestion(db, storage, req, updated_sug),
        undo_revision_id=undo_rev.id,
        undo_revision_number=undo_rev.revision_number,
        replayed=replayed,
    )


@router.post(
    "/ai/suggestions/{suggestion_id}/feedback",
    status_code=status.HTTP_201_CREATED,
)
def feedback_suggestion_endpoint(
    suggestion_id: str,
    payload: AIFeedbackCreateRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    storage: EncryptedFileStorage = Depends(get_storage),
) -> dict:
    _req, sug, _ = _require_ai_suggestion(db, user, suggestion_id, MatterAction.READ)
    fb = add_ai_feedback(
        db,
        storage,
        sug=sug,
        user_id=user.id,
        rating=payload.rating,
        note=payload.note,
    )
    return {"id": fb.id, "rating": fb.rating, "created_at": fb.created_at.isoformat()}
