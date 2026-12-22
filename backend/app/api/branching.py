"""Milestone 4 API: branches, review workflow, partner approvals, and three-way merge."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import logging
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.documents import get_storage
from app.api.editor import _require_editable_doc_action, _to_revision_detail, _to_revision_summary, _user_name_map
from app.db import get_db
from app.models.branching import (
    DocumentBranch,
    MergeRecord,
    ReviewApproval,
    ReviewComment,
    ReviewRequest,
)
from app.models.editor import DocumentRevision, EditableDocument
from app.models.identity import User
from app.schemas.branching import (
    BranchCreateRequest,
    BranchDetailResponse,
    BranchSummaryItem,
    ConflictResolutionInput,
    ExecuteMergeRequest,
    ExecuteMergeResponse,
    MergePreviewRequest,
    MergePreviewResponse,
    MergeRecordItem,
    ReviewApprovalItem,
    ReviewCommentCreateRequest,
    ReviewCommentItem,
    ReviewDecisionRequest,
    ReviewRequestCreateRequest,
    ReviewRequestDetailResponse,
    ReviewRequestItem,
    SaveBranchRevisionRequest,
)
from app.schemas.editor import RevisionSummaryItem, SaveRevisionResponse
from app.security.audit import record_audit_event
from app.security.auth import get_current_user
from app.security.authorization import MatterAction
from app.realtime.schemas import ServerEventEnvelope
from app.realtime.sync import bump_sync_seq, publish_document_event
from app.services.branching import (
    ensure_default_branch,
    get_branch_history,
    supersede_approved_reviews_for_branch,
)
from app.services.editor import (
    canonical_content_json,
    compute_content_sha256,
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
from app.services.storage import EncryptedFileStorage, StorageError, StorageIntegrityError

logger = logging.getLogger(__name__)
router = APIRouter(tags=["branching"])


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _canonical_resolutions_json_and_sha(resolutions: list) -> tuple[str | None, str | None]:
    """Return deterministic (canonical_json, sha256_hex) for a resolutions list."""
    if not resolutions:
        return None, None
    normalized = sorted(
        (r.model_dump(exclude_none=True) for r in resolutions),
        key=lambda item: str(item.get("conflict_id", "")),
    )
    canonical = json.dumps(normalized, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return canonical, hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _rev_number_map(db: Session, rev_ids: set[str | None]) -> dict[str, int]:
    ids = [rid for rid in rev_ids if rid]
    if not ids:
        return {}
    rows = db.execute(
        select(DocumentRevision.id, DocumentRevision.revision_number).where(
            DocumentRevision.id.in_(ids)
        )
    ).all()
    return {row[0]: row[1] for row in rows}


def _to_branch_summary(
    branch: DocumentBranch,
    *,
    rev_numbers: dict[str, int],
    user_names: dict[str, str],
) -> BranchSummaryItem:
    return BranchSummaryItem(
        id=branch.id,
        editable_document_id=branch.editable_document_id,
        name=branch.name,
        is_default=branch.is_default,
        base_revision_id=branch.base_revision_id,
        base_revision_number=rev_numbers.get(branch.base_revision_id),
        head_revision_id=branch.head_revision_id,
        head_revision_number=branch.head_revision_number,
        status=branch.status,
        created_by=branch.created_by,
        created_by_name=user_names.get(branch.created_by) if branch.created_by else None,
        created_at=branch.created_at,
        updated_at=branch.updated_at,
    )


def _to_review_item(
    db: Session,
    req: ReviewRequest,
    *,
    branch_map: dict[str, DocumentBranch],
    rev_numbers: dict[str, int],
    user_names: dict[str, str],
) -> ReviewRequestItem:
    src_branch = branch_map.get(req.source_branch_id)
    tgt_branch = branch_map.get(req.target_branch_id)
    is_stale = bool(
        src_branch
        and req.status in {"draft", "submitted_for_review", "approved"}
        and src_branch.head_revision_id != req.source_revision_id
    )
    target_changed = bool(
        tgt_branch
        and req.status in {"draft", "submitted_for_review", "approved"}
        and tgt_branch.head_revision_id != req.target_revision_id
    )
    comment_count = (
        db.scalar(
            select(func.count()).select_from(ReviewComment).where(
                ReviewComment.review_request_id == req.id
            )
        )
        or 0
    )
    approval_count = (
        db.scalar(
            select(func.count()).select_from(ReviewApproval).where(
                ReviewApproval.review_request_id == req.id
            )
        )
        or 0
    )
    return ReviewRequestItem(
        id=req.id,
        editable_document_id=req.editable_document_id,
        source_branch_id=req.source_branch_id,
        source_branch_name=src_branch.name if src_branch else "",
        target_branch_id=req.target_branch_id,
        target_branch_name=tgt_branch.name if tgt_branch else "",
        source_revision_id=req.source_revision_id,
        source_revision_number=rev_numbers.get(req.source_revision_id),
        target_revision_id=req.target_revision_id,
        target_revision_number=rev_numbers.get(req.target_revision_id),
        status=req.status,
        is_stale=is_stale,
        target_changed=target_changed,
        requested_by=req.requested_by,
        requested_by_name=user_names.get(req.requested_by) if req.requested_by else None,
        summary=req.summary,
        submitted_at=req.submitted_at,
        decided_by=req.decided_by,
        decided_by_name=user_names.get(req.decided_by) if req.decided_by else None,
        decided_at=req.decided_at,
        merged_revision_id=req.merged_revision_id,
        comment_count=comment_count,
        approval_count=approval_count,
        created_at=req.created_at,
        updated_at=req.updated_at,
    )


def _to_merge_record_item(
    storage: EncryptedFileStorage,
    record: MergeRecord,
    *,
    user_names: dict[str, str],
) -> MergeRecordItem:
    resolutions: list[dict] = []
    if record.resolution_ciphertext_b64 and record.resolution_nonce_b64:
        try:
            plaintext = storage.decrypt_scoped_text(
                record.resolution_ciphertext_b64,
                nonce_b64=record.resolution_nonce_b64,
                aad=merge_resolution_aad(
                    record.id,
                    record.editable_document_id,
                    record.matter_id,
                    record.firm_id,
                ),
                key_id=record.resolution_key_id,
            )
            parsed = json.loads(plaintext)
            if isinstance(parsed, list):
                resolutions = parsed
        except (StorageError, StorageIntegrityError, ValueError, json.JSONDecodeError) as exc:
            logger.error("Failed to decrypt merge resolution payload %s.", record.id)
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Merge record integrity check failed.",
            ) from exc

    return MergeRecordItem(
        id=record.id,
        editable_document_id=record.editable_document_id,
        source_branch_id=record.source_branch_id,
        target_branch_id=record.target_branch_id,
        review_request_id=record.review_request_id,
        approval_id=record.approval_id,
        common_ancestor_revision_id=record.common_ancestor_revision_id,
        source_revision_id=record.source_revision_id,
        target_revision_id=record.target_revision_id,
        merged_revision_id=record.merged_revision_id,
        merged_by=record.merged_by,
        merged_by_name=user_names.get(record.merged_by) if record.merged_by else None,
        conflict_count=record.conflict_count,
        resolution_sha256=record.resolution_sha256,
        resolutions=resolutions,
        created_at=record.created_at,
    )


def _next_revision_number(db: Session, editable_document_id: str) -> int:
    max_num = db.scalar(
        select(func.max(DocumentRevision.revision_number)).where(
            DocumentRevision.editable_document_id == editable_document_id
        )
    )
    return int(max_num or 0) + 1


def _record_denied_workflow_event(
    db: Session,
    *,
    actor_user_id: str,
    firm_id: str,
    matter_id: str,
    action: str,
    target_type: str,
    target_id: str,
    reason: str,
    extra_metadata: dict[str, Any] | None = None,
) -> None:
    """Persist a non-sensitive denied workflow audit record (called only before mutations)."""
    metadata: dict[str, Any] = {"reason": reason}
    if extra_metadata:
        metadata.update(extra_metadata)
    record_audit_event(
        db,
        actor_user_id=actor_user_id,
        firm_id=firm_id,
        matter_id=matter_id,
        action=action,
        target_type=target_type,
        target_id=target_id,
        outcome="denied",
        metadata=metadata,
    )
    db.commit()


# --- Branch Endpoints ---


@router.get(
    "/editable-documents/{editable_document_id}/branches",
    response_model=list[BranchSummaryItem],
)
def list_branches(
    editable_document_id: str,
    response: Response,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[BranchSummaryItem]:
    editable_doc, _role = _require_editable_doc_action(
        db, user, editable_document_id, MatterAction.READ
    )
    # M1 fix: read-only GET must not mutate DB state or commit.
    branches = db.scalars(
        select(DocumentBranch)
        .where(DocumentBranch.editable_document_id == editable_doc.id)
        .order_by(DocumentBranch.is_default.desc(), DocumentBranch.created_at.asc())
    ).all()
    rev_ids: set[str | None] = set()
    user_ids: set[str | None] = set()
    for b in branches:
        rev_ids.add(b.base_revision_id)
        rev_ids.add(b.head_revision_id)
        user_ids.add(b.created_by)

    rev_nums = _rev_number_map(db, rev_ids)
    user_names = _user_name_map(db, user_ids)
    response.headers["Cache-Control"] = "no-store"
    return [
        _to_branch_summary(b, rev_numbers=rev_nums, user_names=user_names) for b in branches
    ]


@router.post(
    "/editable-documents/{editable_document_id}/branches",
    response_model=BranchDetailResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_branch(
    editable_document_id: str,
    payload: BranchCreateRequest,
    response: Response,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    storage: EncryptedFileStorage = Depends(get_storage),
) -> BranchDetailResponse:
    editable_doc, _role = _require_editable_doc_action(
        db, user, editable_document_id, MatterAction.BRANCH_CREATE
    )
    response.headers["Cache-Control"] = "no-store"
    ensure_default_branch(db, editable_doc)

    name_norm = payload.name.lower()
    existing = db.scalar(
        select(DocumentBranch).where(
            DocumentBranch.editable_document_id == editable_doc.id,
            DocumentBranch.name_normalized == name_norm,
        )
    )
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "branch_name_exists",
                "message": "A branch with that name already exists on this document.",
            },
        )

    base_rev = db.get(DocumentRevision, payload.base_revision_id)
    if not base_rev or base_rev.editable_document_id != editable_doc.id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid base_revision_id for this document.",
        )

    now = _utcnow()
    branch = DocumentBranch(
        id=str(uuid.uuid4()),
        editable_document_id=editable_doc.id,
        firm_id=editable_doc.firm_id,
        matter_id=editable_doc.matter_id,
        name=payload.name,
        name_normalized=name_norm,
        is_default=False,
        base_revision_id=base_rev.id,
        head_revision_id=base_rev.id,
        head_revision_number=base_rev.revision_number,
        status="active",
        created_by=user.id,
        created_at=now,
        updated_at=now,
    )
    db.add(branch)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "branch_name_exists",
                "message": "A branch with that name already exists on this document.",
            },
        ) from exc

    record_audit_event(
        db,
        actor_user_id=user.id,
        firm_id=editable_doc.firm_id,
        matter_id=editable_doc.matter_id,
        action="branch.created",
        target_type="document_branch",
        target_id=branch.id,
        outcome="succeeded",
        metadata={
            "editable_document_id": editable_doc.id,
            "branch_name": branch.name,
            "base_revision_id": base_rev.id,
        },
    )
    new_sync_seq = bump_sync_seq(db, editable_doc.id)
    db.commit()
    db.refresh(branch)
    publish_document_event(
        db,
        ServerEventEnvelope(
            type="branch_created",
            editable_document_id=editable_doc.id,
            seq=new_sync_seq,
            branch_id=branch.id,
            revision_id=base_rev.id,
            revision_number=base_rev.revision_number,
            actor_user_id=user.id,
            actor_name=user.full_name,
        ),
    )

    rev_nums = {base_rev.id: base_rev.revision_number}
    user_names = _user_name_map(db, {user.id, base_rev.author_id})
    summary = _to_branch_summary(branch, rev_numbers=rev_nums, user_names=user_names)
    head_detail = _to_revision_detail(
        storage,
        base_rev,
        current_revision_id=branch.head_revision_id,
        author_names=user_names,
    )
    return BranchDetailResponse(**summary.model_dump(), head_revision=head_detail)


@router.get(
    "/editable-documents/{editable_document_id}/branches/{branch_id}",
    response_model=BranchDetailResponse,
)
def get_branch_detail(
    editable_document_id: str,
    branch_id: str,
    response: Response,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    storage: EncryptedFileStorage = Depends(get_storage),
) -> BranchDetailResponse:
    editable_doc, _role = _require_editable_doc_action(
        db, user, editable_document_id, MatterAction.READ
    )
    branch = db.get(DocumentBranch, branch_id)
    if not branch or branch.editable_document_id != editable_doc.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Resource not found.")

    head_rev = db.get(DocumentRevision, branch.head_revision_id)
    if not head_rev:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Branch head revision is missing.",
        )

    rev_nums = _rev_number_map(db, {branch.base_revision_id, branch.head_revision_id})
    user_names = _user_name_map(db, {branch.created_by, head_rev.author_id})
    summary = _to_branch_summary(branch, rev_numbers=rev_nums, user_names=user_names)
    head_detail = _to_revision_detail(
        storage,
        head_rev,
        current_revision_id=branch.head_revision_id,
        author_names=user_names,
    )
    response.headers["Cache-Control"] = "no-store"
    return BranchDetailResponse(**summary.model_dump(), head_revision=head_detail)


@router.get(
    "/editable-documents/{editable_document_id}/branches/{branch_id}/revisions",
    response_model=list[RevisionSummaryItem],
)
def list_branch_revisions(
    editable_document_id: str,
    branch_id: str,
    response: Response,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[RevisionSummaryItem]:
    editable_doc, _role = _require_editable_doc_action(
        db, user, editable_document_id, MatterAction.READ
    )
    branch = db.get(DocumentBranch, branch_id)
    if not branch or branch.editable_document_id != editable_doc.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Resource not found.")

    history = get_branch_history(db, editable_doc.id, branch.head_revision_id)
    author_names = _user_name_map(db, {r.author_id for r in history})
    response.headers["Cache-Control"] = "no-store"
    return [
        _to_revision_summary(
            r,
            current_revision_id=branch.head_revision_id,
            author_names=author_names,
        )
        for r in history
    ]


@router.post(
    "/editable-documents/{editable_document_id}/branches/{branch_id}/revisions",
    response_model=SaveRevisionResponse,
    status_code=status.HTTP_201_CREATED,
)
def save_branch_revision(
    editable_document_id: str,
    branch_id: str,
    payload: SaveBranchRevisionRequest,
    response: Response,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    storage: EncryptedFileStorage = Depends(get_storage),
) -> SaveRevisionResponse:
    editable_doc, _role = _require_editable_doc_action(
        db, user, editable_document_id, MatterAction.EDIT
    )
    response.headers["Cache-Control"] = "no-store"

    branch = db.get(DocumentBranch, branch_id)
    if not branch or branch.editable_document_id != editable_doc.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Resource not found.")

    if branch.status != "active":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "branch_not_active",
                "message": "Cannot edit a branch that has already been merged or archived.",
            },
        )

    canonical = canonical_content_json(payload.content)
    content_sha256 = compute_content_sha256(canonical)
    idem_key = payload.idempotency_key.strip() if payload.idempotency_key else None

    if idem_key:
        existing = db.scalar(
            select(DocumentRevision).where(
                DocumentRevision.editable_document_id == editable_doc.id,
                DocumentRevision.idempotency_key == idem_key,
            )
        )
        if existing is not None:
            if (
                existing.parent_revision_id != payload.base_revision_id
                or existing.content_sha256 != content_sha256
                or existing.branch_id != branch.id
            ):
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail={
                        "code": "idempotency_key_mismatch",
                        "message": "Idempotency key was already used for a different save payload.",
                    },
                )
            response.status_code = status.HTTP_200_OK
            author_names = _user_name_map(db, {existing.author_id})
            return SaveRevisionResponse(
                revision=_to_revision_detail(
                    storage,
                    existing,
                    current_revision_id=branch.head_revision_id,
                    author_names=author_names,
                ),
                replayed=True,
            )

    base_rev = db.get(DocumentRevision, payload.base_revision_id)
    if not base_rev or base_rev.editable_document_id != editable_doc.id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid base_revision_id for this document.",
        )

    if branch.head_revision_id != payload.base_revision_id:
        head_rev = db.get(DocumentRevision, branch.head_revision_id)
        author_name: str | None = None
        if head_rev and head_rev.author_id:
            author = db.get(User, head_rev.author_id)
            author_name = author.full_name if author else None
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "revision_conflict",
                "message": "Branch has been updated since you opened this revision.",
                "conflict": {
                    "base_revision_id": payload.base_revision_id,
                    "current_revision_id": branch.head_revision_id,
                    "current_revision_number": branch.head_revision_number,
                    "current_author_id": head_rev.author_id if head_rev else None,
                    "current_author_name": author_name,
                    "current_updated_at": head_rev.created_at.isoformat() if head_rev else None,
                },
            },
        )

    now = _utcnow()
    new_revision_id = str(uuid.uuid4())
    next_rev_num = _next_revision_number(db, editable_doc.id)
    _canonical, digest, encrypted = encrypt_revision_content(
        storage,
        revision_id=new_revision_id,
        editable_document_id=editable_doc.id,
        matter_id=editable_doc.matter_id,
        firm_id=editable_doc.firm_id,
        content=payload.content,
    )
    new_rev = DocumentRevision(
        id=new_revision_id,
        editable_document_id=editable_doc.id,
        firm_id=editable_doc.firm_id,
        matter_id=editable_doc.matter_id,
        revision_number=next_rev_num,
        parent_revision_id=payload.base_revision_id,
        second_parent_revision_id=None,
        branch_id=branch.id,
        author_id=user.id,
        change_summary=payload.change_summary.strip()[:255],
        content_sha256=digest,
        block_count=len(payload.content.blocks),
        content_ciphertext_b64=encrypted.ciphertext_b64,
        content_nonce_b64=encrypted.nonce_b64,
        content_key_id=encrypted.key_id,
        encryption_algorithm=encrypted.algorithm,
        idempotency_key=idem_key,
        metadata_json=json.dumps({"origin": "branch_save", "branch_name": branch.name}, sort_keys=True),
        created_at=now,
    )

    try:
        db.add(new_rev)
        db.flush()

        cas_result = db.execute(
            update(DocumentBranch)
            .where(
                DocumentBranch.id == branch.id,
                DocumentBranch.head_revision_id == payload.base_revision_id,
                DocumentBranch.status == "active",
            )
            .values(
                head_revision_id=new_revision_id,
                head_revision_number=next_rev_num,
                updated_at=now,
            )
        )
        if cas_result.rowcount != 1:
            db.rollback()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "code": "revision_conflict",
                    "message": "Branch has been updated concurrently. Please reload.",
                },
            )

        if branch.is_default:
            db.execute(
                update(EditableDocument)
                .where(EditableDocument.id == editable_doc.id)
                .values(
                    current_revision_id=new_revision_id,
                    current_revision_number=next_rev_num,
                    updated_at=now,
                )
            )

        # Invalidate any previously approved review request for this branch so old
        # approvals cannot silently apply to this newer revision.
        supersede_approved_reviews_for_branch(db, branch.id, new_revision_id)

        record_audit_event(
            db,
            actor_user_id=user.id,
            firm_id=editable_doc.firm_id,
            matter_id=editable_doc.matter_id,
            action="branch.revision_created",
            target_type="document_revision",
            target_id=new_rev.id,
            outcome="succeeded",
            metadata={
                "editable_document_id": editable_doc.id,
                "branch_id": branch.id,
                "branch_name": branch.name,
                "revision_number": next_rev_num,
            },
        )
        new_sync_seq = bump_sync_seq(db, editable_doc.id)
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        if idem_key:
            existing = db.scalar(
                select(DocumentRevision).where(
                    DocumentRevision.editable_document_id == editable_doc.id,
                    DocumentRevision.idempotency_key == idem_key,
                )
            )
            if existing is not None:
                if (
                    existing.parent_revision_id == payload.base_revision_id
                    and existing.content_sha256 == content_sha256
                    and existing.branch_id == branch.id
                ):
                    response.status_code = status.HTTP_200_OK
                    author_names = _user_name_map(db, {existing.author_id})
                    return SaveRevisionResponse(
                        revision=_to_revision_detail(
                            storage,
                            existing,
                            current_revision_id=branch.head_revision_id,
                            author_names=author_names,
                        ),
                        replayed=True,
                    )
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail={
                        "code": "idempotency_key_mismatch",
                        "message": "Idempotency key was already used for a different save payload.",
                    },
                ) from exc
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "revision_conflict",
                "message": "Concurrent revision conflict or duplicate idempotency key.",
            },
        ) from exc

    db.refresh(new_rev)
    db.refresh(branch)
    publish_document_event(
        db,
        ServerEventEnvelope(
            type="revision_saved",
            editable_document_id=editable_doc.id,
            seq=new_sync_seq,
            branch_id=branch.id,
            revision_id=new_rev.id,
            revision_number=new_rev.revision_number,
            actor_user_id=user.id,
            actor_name=user.full_name,
        ),
    )
    return SaveRevisionResponse(
        revision=_to_revision_detail(
            storage,
            new_rev,
            current_revision_id=branch.head_revision_id,
            author_names={user.id: user.full_name},
        ),
        replayed=False,
    )


# --- Review Workflow Endpoints ---


@router.get(
    "/editable-documents/{editable_document_id}/reviews",
    response_model=list[ReviewRequestItem],
)
def list_reviews(
    editable_document_id: str,
    response: Response,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[ReviewRequestItem]:
    editable_doc, _role = _require_editable_doc_action(
        db, user, editable_document_id, MatterAction.READ
    )
    reviews = db.scalars(
        select(ReviewRequest)
        .where(ReviewRequest.editable_document_id == editable_doc.id)
        .order_by(ReviewRequest.created_at.desc())
    ).all()
    branches = db.scalars(
        select(DocumentBranch).where(DocumentBranch.editable_document_id == editable_doc.id)
    ).all()
    branch_map = {b.id: b for b in branches}
    rev_ids: set[str | None] = set()
    user_ids: set[str | None] = set()
    for r in reviews:
        rev_ids.add(r.source_revision_id)
        rev_ids.add(r.target_revision_id)
        user_ids.add(r.requested_by)
        user_ids.add(r.decided_by)
    rev_nums = _rev_number_map(db, rev_ids)
    user_names = _user_name_map(db, user_ids)
    response.headers["Cache-Control"] = "no-store"
    return [
        _to_review_item(
            db, r, branch_map=branch_map, rev_numbers=rev_nums, user_names=user_names
        )
        for r in reviews
    ]


@router.post(
    "/editable-documents/{editable_document_id}/reviews",
    response_model=ReviewRequestItem,
    status_code=status.HTTP_201_CREATED,
)
def create_review_request(
    editable_document_id: str,
    payload: ReviewRequestCreateRequest,
    response: Response,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ReviewRequestItem:
    editable_doc, _role = _require_editable_doc_action(
        db, user, editable_document_id, MatterAction.REVIEW_REQUEST
    )
    response.headers["Cache-Control"] = "no-store"
    ensure_default_branch(db, editable_doc)

    idem_key = payload.idempotency_key.strip() if payload.idempotency_key else None
    if idem_key:
        existing = db.scalar(
            select(ReviewRequest).where(
                ReviewRequest.editable_document_id == editable_doc.id,
                ReviewRequest.idempotency_key == idem_key,
            )
        )
        if existing is not None:
            # M3 fix: reject idempotency key reuse with a different payload.
            expected_target_id = payload.target_branch_id
            if not expected_target_id:
                default_branch = db.scalar(
                    select(DocumentBranch).where(
                        DocumentBranch.editable_document_id == editable_doc.id,
                        DocumentBranch.is_default.is_(True),
                    )
                )
                expected_target_id = default_branch.id if default_branch else None
            if (
                existing.source_branch_id != payload.source_branch_id
                or (expected_target_id and existing.target_branch_id != expected_target_id)
                or existing.summary != payload.summary.strip()[:255]
            ):
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail={
                        "code": "idempotency_key_mismatch",
                        "message": "Idempotency key was already used for a different review request.",
                    },
                )
            branches = db.scalars(
                select(DocumentBranch).where(DocumentBranch.editable_document_id == editable_doc.id)
            ).all()
            bmap = {b.id: b for b in branches}
            rev_nums = _rev_number_map(db, {existing.source_revision_id, existing.target_revision_id})
            user_names = _user_name_map(db, {existing.requested_by, existing.decided_by})
            response.status_code = status.HTTP_200_OK
            return _to_review_item(
                db, existing, branch_map=bmap, rev_numbers=rev_nums, user_names=user_names
            )

    source_branch = db.get(DocumentBranch, payload.source_branch_id)
    if not source_branch or source_branch.editable_document_id != editable_doc.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Resource not found.")

    if source_branch.status != "active":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "branch_not_active",
                "message": "Only active branches can be submitted for review.",
            },
        )

    if payload.target_branch_id:
        target_branch = db.get(DocumentBranch, payload.target_branch_id)
        if not target_branch or target_branch.editable_document_id != editable_doc.id:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Resource not found.")
    else:
        target_branch = ensure_default_branch(db, editable_doc)
        if target_branch is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Document has no default target branch.",
            )

    # C2 fix: reject inactive target branch on review creation.
    if target_branch.status != "active":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "branch_not_active",
                "message": "Target branch is no longer active.",
            },
        )

    if source_branch.id == target_branch.id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Source and target branches must be different.",
        )

    now = _utcnow()
    initial_status = "submitted_for_review" if payload.submit_immediately else "draft"
    review = ReviewRequest(
        id=str(uuid.uuid4()),
        editable_document_id=editable_doc.id,
        firm_id=editable_doc.firm_id,
        matter_id=editable_doc.matter_id,
        source_branch_id=source_branch.id,
        target_branch_id=target_branch.id,
        source_revision_id=source_branch.head_revision_id,
        target_revision_id=target_branch.head_revision_id,
        status=initial_status,
        requested_by=user.id,
        summary=payload.summary.strip()[:255],
        idempotency_key=idem_key,
        submitted_at=now if payload.submit_immediately else None,
        created_at=now,
        updated_at=now,
    )
    db.add(review)
    record_audit_event(
        db,
        actor_user_id=user.id,
        firm_id=editable_doc.firm_id,
        matter_id=editable_doc.matter_id,
        action="review.created",
        target_type="review_request",
        target_id=review.id,
        outcome="succeeded",
        metadata={
            "source_branch_id": source_branch.id,
            "target_branch_id": target_branch.id,
            "source_revision_id": review.source_revision_id,
            "target_revision_id": review.target_revision_id,
            "status": initial_status,
        },
    )
    new_sync_seq = bump_sync_seq(db, editable_doc.id)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        if idem_key:
            existing = db.scalar(
                select(ReviewRequest).where(
                    ReviewRequest.editable_document_id == editable_doc.id,
                    ReviewRequest.idempotency_key == idem_key,
                )
            )
            if existing is not None:
                if (
                    existing.source_branch_id != payload.source_branch_id
                    or existing.target_branch_id != target_branch.id
                    or existing.summary != payload.summary.strip()[:255]
                ):
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail={
                            "code": "idempotency_key_mismatch",
                            "message": "Idempotency key was already used for a different review request.",
                        },
                    ) from None
                branches = db.scalars(
                    select(DocumentBranch).where(DocumentBranch.editable_document_id == editable_doc.id)
                ).all()
                bmap = {b.id: b for b in branches}
                rev_nums = _rev_number_map(db, {existing.source_revision_id, existing.target_revision_id})
                user_names = _user_name_map(db, {existing.requested_by, existing.decided_by})
                response.status_code = status.HTTP_200_OK
                return _to_review_item(
                    db, existing, branch_map=bmap, rev_numbers=rev_nums, user_names=user_names
                )
        raise
    db.refresh(review)
    publish_document_event(
        db,
        ServerEventEnvelope(
            type="review_updated",
            editable_document_id=editable_doc.id,
            seq=new_sync_seq,
            branch_id=source_branch.id,
            revision_id=review.source_revision_id,
            review_request_id=review.id,
            actor_user_id=user.id,
            actor_name=user.full_name,
        ),
    )

    bmap = {source_branch.id: source_branch, target_branch.id: target_branch}
    rev_nums = _rev_number_map(db, {review.source_revision_id, review.target_revision_id})
    user_names = _user_name_map(db, {user.id})
    return _to_review_item(db, review, branch_map=bmap, rev_numbers=rev_nums, user_names=user_names)


@router.get("/reviews/{review_id}", response_model=ReviewRequestDetailResponse)
def get_review_detail(
    review_id: str,
    response: Response,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    storage: EncryptedFileStorage = Depends(get_storage),
) -> ReviewRequestDetailResponse:
    review = db.get(ReviewRequest, review_id)
    if not review:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Resource not found.")
    editable_doc, _role = _require_editable_doc_action(
        db, user, review.editable_document_id, MatterAction.READ
    )

    branches = db.scalars(
        select(DocumentBranch).where(DocumentBranch.editable_document_id == editable_doc.id)
    ).all()
    bmap = {b.id: b for b in branches}
    src_branch = bmap.get(review.source_branch_id)

    comments = db.scalars(
        select(ReviewComment)
        .where(ReviewComment.review_request_id == review.id)
        .order_by(ReviewComment.created_at.asc())
    ).all()
    approvals = db.scalars(
        select(ReviewApproval)
        .where(ReviewApproval.review_request_id == review.id)
        .order_by(ReviewApproval.created_at.asc())
    ).all()

    rev_ids: set[str | None] = {review.source_revision_id, review.target_revision_id}
    user_ids: set[str | None] = {review.requested_by, review.decided_by}
    for c in comments:
        rev_ids.add(c.revision_id)
        user_ids.add(c.author_id)
    for a in approvals:
        rev_ids.add(a.source_revision_id)
        rev_ids.add(a.target_revision_id)
        user_ids.add(a.reviewer_id)

    rev_nums = _rev_number_map(db, rev_ids)
    user_names = _user_name_map(db, user_ids)

    comment_items: list[ReviewCommentItem] = []
    for c in comments:
        try:
            body = storage.decrypt_scoped_text(
                c.body_ciphertext_b64,
                nonce_b64=c.body_nonce_b64,
                aad=review_comment_aad(
                    c.id, review.id, review.editable_document_id, review.matter_id, review.firm_id
                ),
                key_id=c.body_key_id,
            )
        except (StorageError, StorageIntegrityError, ValueError) as exc:
            logger.error("Failed to decrypt review comment %s (%s).", c.id, type(exc).__name__)
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Review comment integrity check failed.",
            ) from None
        comment_items.append(
            ReviewCommentItem(
                id=c.id,
                review_request_id=c.review_request_id,
                revision_id=c.revision_id,
                revision_number=rev_nums.get(c.revision_id),
                author_id=c.author_id,
                author_name=user_names.get(c.author_id) if c.author_id else None,
                body=body,
                created_at=c.created_at,
            )
        )

    approval_items: list[ReviewApprovalItem] = []
    for a in approvals:
        note: str | None = None
        if a.note_ciphertext_b64 and a.note_nonce_b64:
            try:
                note = storage.decrypt_scoped_text(
                    a.note_ciphertext_b64,
                    nonce_b64=a.note_nonce_b64,
                    aad=review_approval_note_aad(
                        a.id, review.id, review.editable_document_id, review.matter_id, review.firm_id
                    ),
                    key_id=a.note_key_id,
                )
            except (StorageError, StorageIntegrityError, ValueError) as exc:
                logger.error("Failed to decrypt approval note %s (%s).", a.id, type(exc).__name__)
                raise HTTPException(
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    detail="Review approval integrity check failed.",
                ) from None
        approval_items.append(
            ReviewApprovalItem(
                id=a.id,
                review_request_id=a.review_request_id,
                source_revision_id=a.source_revision_id,
                source_revision_number=rev_nums.get(a.source_revision_id),
                target_revision_id=a.target_revision_id,
                target_revision_number=rev_nums.get(a.target_revision_id),
                resolved_content_sha256=a.resolved_content_sha256,
                decision=a.decision,  # type: ignore[arg-type]
                reviewer_id=a.reviewer_id,
                reviewer_name=user_names.get(a.reviewer_id) if a.reviewer_id else None,
                note=note,
                is_stale=bool(src_branch and src_branch.head_revision_id != a.source_revision_id),
                created_at=a.created_at,
            )
        )

    base_item = _to_review_item(
        db, review, branch_map=bmap, rev_numbers=rev_nums, user_names=user_names
    )
    response.headers["Cache-Control"] = "no-store"
    return ReviewRequestDetailResponse(
        **base_item.model_dump(),
        comments=comment_items,
        approvals=approval_items,
    )


@router.post("/reviews/{review_id}/submit", response_model=ReviewRequestItem)
def submit_review_request(
    review_id: str,
    response: Response,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ReviewRequestItem:
    review = db.get(ReviewRequest, review_id)
    if not review:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Resource not found.")
    editable_doc, _role = _require_editable_doc_action(
        db, user, review.editable_document_id, MatterAction.REVIEW_REQUEST
    )
    response.headers["Cache-Control"] = "no-store"

    if review.status not in {"draft", "changes_requested"}:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "invalid_review_transition",
                "message": f"Cannot submit review from status '{review.status}'.",
            },
        )

    src_branch = db.get(DocumentBranch, review.source_branch_id)
    tgt_branch = db.get(DocumentBranch, review.target_branch_id)
    if not src_branch or not tgt_branch:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Resource not found.")

    if src_branch.status != "active":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "branch_not_active",
                "message": "Source branch is no longer active.",
            },
        )
    if tgt_branch.status != "active":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "branch_not_active",
                "message": "Target branch is no longer active.",
            },
        )

    now = _utcnow()
    cas_submit = db.execute(
        update(ReviewRequest)
        .where(
            ReviewRequest.id == review.id,
            ReviewRequest.status.in_(("draft", "changes_requested")),
        )
        .values(
            source_revision_id=src_branch.head_revision_id,
            target_revision_id=tgt_branch.head_revision_id,
            status="submitted_for_review",
            submitted_at=now,
            updated_at=now,
        )
        .execution_options(synchronize_session=False)
    )
    if cas_submit.rowcount != 1:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "invalid_review_transition",
                "message": "Review status changed concurrently and can no longer be submitted.",
            },
        )

    record_audit_event(
        db,
        actor_user_id=user.id,
        firm_id=editable_doc.firm_id,
        matter_id=editable_doc.matter_id,
        action="review.submitted",
        target_type="review_request",
        target_id=review.id,
        outcome="succeeded",
        metadata={
            "source_revision_id": src_branch.head_revision_id,
            "target_revision_id": tgt_branch.head_revision_id,
        },
    )
    new_sync_seq = bump_sync_seq(db, editable_doc.id)
    db.commit()
    db.refresh(review)
    publish_document_event(
        db,
        ServerEventEnvelope(
            type="review_updated",
            editable_document_id=editable_doc.id,
            seq=new_sync_seq,
            branch_id=src_branch.id,
            revision_id=review.source_revision_id,
            review_request_id=review.id,
            actor_user_id=user.id,
            actor_name=user.full_name,
        ),
    )

    bmap = {src_branch.id: src_branch, tgt_branch.id: tgt_branch}
    rev_nums = _rev_number_map(db, {review.source_revision_id, review.target_revision_id})
    user_names = _user_name_map(db, {review.requested_by, review.decided_by})
    return _to_review_item(db, review, branch_map=bmap, rev_numbers=rev_nums, user_names=user_names)


@router.post(
    "/reviews/{review_id}/comments",
    response_model=ReviewCommentItem,
    status_code=status.HTTP_201_CREATED,
)
def add_review_comment(
    review_id: str,
    payload: ReviewCommentCreateRequest,
    response: Response,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    storage: EncryptedFileStorage = Depends(get_storage),
) -> ReviewCommentItem:
    review = db.get(ReviewRequest, review_id)
    if not review:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Resource not found.")
    editable_doc, _role = _require_editable_doc_action(
        db, user, review.editable_document_id, MatterAction.COMMENT
    )
    response.headers["Cache-Control"] = "no-store"

    body = payload.body.strip()
    if not body:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Comment cannot be blank.")

    comment_id = str(uuid.uuid4())
    encrypted = storage.encrypt_scoped_text(
        body,
        aad=review_comment_aad(
            comment_id, review.id, editable_doc.id, editable_doc.matter_id, editable_doc.firm_id
        ),
    )
    now = _utcnow()
    comment = ReviewComment(
        id=comment_id,
        review_request_id=review.id,
        editable_document_id=editable_doc.id,
        firm_id=editable_doc.firm_id,
        matter_id=editable_doc.matter_id,
        revision_id=review.source_revision_id,
        author_id=user.id,
        body_ciphertext_b64=encrypted.ciphertext_b64,
        body_nonce_b64=encrypted.nonce_b64,
        body_key_id=encrypted.key_id,
        encryption_algorithm=encrypted.algorithm,
        created_at=now,
    )
    db.add(comment)
    record_audit_event(
        db,
        actor_user_id=user.id,
        firm_id=editable_doc.firm_id,
        matter_id=editable_doc.matter_id,
        action="review.comment_added",
        target_type="review_comment",
        target_id=comment.id,
        outcome="succeeded",
        metadata={"review_request_id": review.id, "revision_id": review.source_revision_id},
    )
    new_sync_seq = bump_sync_seq(db, editable_doc.id)
    db.commit()
    db.refresh(comment)
    publish_document_event(
        db,
        ServerEventEnvelope(
            type="review_updated",
            editable_document_id=editable_doc.id,
            seq=new_sync_seq,
            revision_id=review.source_revision_id,
            review_request_id=review.id,
            actor_user_id=user.id,
            actor_name=user.full_name,
        ),
    )

    rev_nums = _rev_number_map(db, {comment.revision_id})
    return ReviewCommentItem(
        id=comment.id,
        review_request_id=comment.review_request_id,
        revision_id=comment.revision_id,
        revision_number=rev_nums.get(comment.revision_id),
        author_id=user.id,
        author_name=user.full_name,
        body=body,
        created_at=comment.created_at,
    )


@router.post("/reviews/{review_id}/decision", response_model=ReviewApprovalItem, status_code=status.HTTP_201_CREATED)
def decide_review(
    review_id: str,
    payload: ReviewDecisionRequest,
    response: Response,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    storage: EncryptedFileStorage = Depends(get_storage),
) -> ReviewApprovalItem:
    review = db.get(ReviewRequest, review_id)
    if not review:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Resource not found.")
    editable_doc, _role = _require_editable_doc_action(
        db, user, review.editable_document_id, MatterAction.APPROVE
    )
    response.headers["Cache-Control"] = "no-store"

    idem_key = payload.idempotency_key.strip() if payload.idempotency_key else None
    if idem_key:
        existing = db.scalar(
            select(ReviewApproval).where(
                ReviewApproval.review_request_id == review.id,
                ReviewApproval.idempotency_key == idem_key,
            )
        )
        if existing is not None:
            if (
                existing.decision != payload.decision
                or existing.source_revision_id != payload.expected_source_revision_id
                or existing.target_revision_id != payload.expected_target_revision_id
                or (
                    payload.expected_resolved_content_sha256 is not None
                    and existing.resolved_content_sha256 != payload.expected_resolved_content_sha256
                )
            ):
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail={
                        "code": "idempotency_key_mismatch",
                        "message": "Idempotency key already used for a different decision.",
                    },
                )
            note: str | None = None
            if existing.note_ciphertext_b64 and existing.note_nonce_b64:
                try:
                    note = storage.decrypt_scoped_text(
                        existing.note_ciphertext_b64,
                        nonce_b64=existing.note_nonce_b64,
                        aad=review_approval_note_aad(
                            existing.id,
                            review.id,
                            editable_doc.id,
                            editable_doc.matter_id,
                            editable_doc.firm_id,
                        ),
                        key_id=existing.note_key_id,
                    )
                except (StorageError, StorageIntegrityError, ValueError) as exc:
                    logger.error(
                        "Failed to decrypt approval note %s (%s).",
                        existing.id,
                        type(exc).__name__,
                    )
                    raise HTTPException(
                        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                        detail="Review approval integrity check failed.",
                    ) from None
            src_branch = db.get(DocumentBranch, review.source_branch_id)
            rev_nums = _rev_number_map(db, {existing.source_revision_id, existing.target_revision_id})
            user_names = _user_name_map(db, {existing.reviewer_id})
            response.status_code = status.HTTP_200_OK
            return ReviewApprovalItem(
                id=existing.id,
                review_request_id=existing.review_request_id,
                source_revision_id=existing.source_revision_id,
                source_revision_number=rev_nums.get(existing.source_revision_id),
                target_revision_id=existing.target_revision_id,
                target_revision_number=rev_nums.get(existing.target_revision_id),
                resolved_content_sha256=existing.resolved_content_sha256,
                decision=existing.decision,  # type: ignore[arg-type]
                reviewer_id=existing.reviewer_id,
                reviewer_name=user_names.get(existing.reviewer_id) if existing.reviewer_id else None,
                note=note,
                is_stale=bool(src_branch and src_branch.head_revision_id != existing.source_revision_id),
                created_at=existing.created_at,
            )

    if review.status != "submitted_for_review":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "invalid_review_transition",
                "message": f"Review in status '{review.status}' cannot be decided.",
            },
        )

    src_branch = db.get(DocumentBranch, review.source_branch_id)
    tgt_branch = db.get(DocumentBranch, review.target_branch_id)
    if not src_branch or not tgt_branch:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Resource not found.")

    if src_branch.status != "active":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "branch_not_active",
                "message": "Source branch is no longer active.",
            },
        )
    if tgt_branch.status != "active":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "branch_not_active",
                "message": "Target branch is no longer active.",
            },
        )

    # Verify the review decision targets the exact submitted revisions and current heads.
    if (
        review.source_revision_id != payload.expected_source_revision_id
        or src_branch.head_revision_id != review.source_revision_id
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "stale_review_revision",
                "message": "Source branch changed after submission. Resubmit before deciding.",
            },
        )
    if (
        review.target_revision_id != payload.expected_target_revision_id
        or tgt_branch.head_revision_id != review.target_revision_id
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "target_changed",
                "message": "Target branch changed after submission. Resubmit before deciding.",
            },
        )

    # H4 fix: bind partner approvals to the canonical SHA-256 of the exact combined/resolved text.
    bound_resolved_sha: str | None = None
    if payload.decision == "approved":
        all_revs = list(
            db.scalars(
                select(DocumentRevision).where(DocumentRevision.editable_document_id == editable_doc.id)
            ).all()
        )
        rev_map = {r.id: r for r in all_revs}
        lca = find_lowest_common_ancestor(
            all_revs, review.source_revision_id, review.target_revision_id
        )
        if lca.status == "missing" or lca.ancestor_id is None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "code": "missing_ancestor",
                    "message": "No common ancestor exists between source and target branches.",
                },
            )
        if lca.status == "ambiguous":
            _record_denied_workflow_event(
                db,
                actor_user_id=user.id,
                firm_id=editable_doc.firm_id,
                matter_id=editable_doc.matter_id,
                action="review.decision_rejected",
                target_type="review_request",
                target_id=review.id,
                reason="ambiguous_ancestor",
                extra_metadata={
                    "source_revision_id": review.source_revision_id,
                    "target_revision_id": review.target_revision_id,
                },
            )
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "code": "ambiguous_ancestor",
                    "message": "Ambiguous common ancestor detected. Cannot approve automatic merge.",
                },
            )
        base_rev = rev_map[lca.ancestor_id]
        src_rev = rev_map[review.source_revision_id]
        tgt_rev = rev_map[review.target_revision_id]
        try:
            base_content = decrypt_revision_content(storage, base_rev)
            src_content = decrypt_revision_content(storage, src_rev)
            tgt_content = decrypt_revision_content(storage, tgt_rev)
        except (StorageError, StorageIntegrityError, ValueError) as exc:
            logger.error("Failed to decrypt revisions during review decision on doc %s.", editable_doc.id)
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Document content integrity check failed.",
            ) from exc

        preview_res = three_way_merge(base_content, src_content, tgt_content)
        if preview_res.status == "clean":
            assert preview_res.merged_content is not None
            clean_sha = compute_content_sha256(canonical_content_json(preview_res.merged_content))
            if (
                payload.expected_resolved_content_sha256
                and payload.expected_resolved_content_sha256 != clean_sha
            ):
                _record_denied_workflow_event(
                    db,
                    actor_user_id=user.id,
                    firm_id=editable_doc.firm_id,
                    matter_id=editable_doc.matter_id,
                    action="review.decision_rejected",
                    target_type="review_request",
                    target_id=review.id,
                    reason="approval_content_mismatch",
                    extra_metadata={
                        "source_revision_id": review.source_revision_id,
                        "target_revision_id": review.target_revision_id,
                    },
                )
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail={
                        "code": "approval_content_mismatch",
                        "message": "Approved content hash does not match the clean merged result.",
                    },
                )
            bound_resolved_sha = clean_sha
        else:
            if not payload.expected_resolved_content_sha256:
                _record_denied_workflow_event(
                    db,
                    actor_user_id=user.id,
                    firm_id=editable_doc.firm_id,
                    matter_id=editable_doc.matter_id,
                    action="review.decision_rejected",
                    target_type="review_request",
                    target_id=review.id,
                    reason="resolved_content_hash_required",
                    extra_metadata={
                        "source_revision_id": review.source_revision_id,
                        "target_revision_id": review.target_revision_id,
                    },
                )
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail={
                        "code": "resolved_content_hash_required",
                        "message": (
                            "This merge has conflicts. Partner approval must bind to the exact "
                            "resolved combined text via expected_resolved_content_sha256."
                        ),
                    },
                )
            bound_resolved_sha = payload.expected_resolved_content_sha256

    now = _utcnow()
    approval_id = str(uuid.uuid4())
    note_clean = payload.note.strip()
    note_ct = note_nonce = note_kid = None
    if note_clean:
        enc_note = storage.encrypt_scoped_text(
            note_clean,
            aad=review_approval_note_aad(
                approval_id, review.id, editable_doc.id, editable_doc.matter_id, editable_doc.firm_id
            ),
        )
        note_ct = enc_note.ciphertext_b64
        note_nonce = enc_note.nonce_b64
        note_kid = enc_note.key_id

    # H1 fix: claim the status transition with a conditional CAS UPDATE BEFORE
    # inserting the immutable ReviewApproval row.
    claim = db.execute(
        update(ReviewRequest)
        .where(
            ReviewRequest.id == review.id,
            ReviewRequest.status == "submitted_for_review",
            ReviewRequest.source_revision_id == payload.expected_source_revision_id,
            ReviewRequest.target_revision_id == payload.expected_target_revision_id,
        )
        .values(
            status=payload.decision,
            decided_by=user.id,
            decided_at=now,
            updated_at=now,
        )
    )
    if claim.rowcount != 1:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "invalid_review_transition",
                "message": "Review status changed concurrently and can no longer be decided.",
            },
        )

    approval = ReviewApproval(
        id=approval_id,
        review_request_id=review.id,
        editable_document_id=editable_doc.id,
        firm_id=editable_doc.firm_id,
        matter_id=editable_doc.matter_id,
        source_revision_id=review.source_revision_id,
        target_revision_id=review.target_revision_id,
        resolved_content_sha256=bound_resolved_sha,
        decision=payload.decision,
        reviewer_id=user.id,
        note_ciphertext_b64=note_ct,
        note_nonce_b64=note_nonce,
        note_key_id=note_kid,
        encryption_algorithm="AES-256-GCM",
        idempotency_key=idem_key,
        created_at=now,
    )
    db.add(approval)

    record_audit_event(
        db,
        actor_user_id=user.id,
        firm_id=editable_doc.firm_id,
        matter_id=editable_doc.matter_id,
        action=f"review.{payload.decision}",
        target_type="review_approval",
        target_id=approval.id,
        outcome="succeeded",
        metadata={
            "review_request_id": review.id,
            "source_revision_id": review.source_revision_id,
            "target_revision_id": review.target_revision_id,
            "resolved_content_sha256": bound_resolved_sha,
        },
    )
    new_sync_seq = bump_sync_seq(db, editable_doc.id)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        if idem_key:
            existing = db.scalar(
                select(ReviewApproval).where(
                    ReviewApproval.review_request_id == review.id,
                    ReviewApproval.idempotency_key == idem_key,
                )
            )
            if existing is not None:
                if (
                    existing.decision != payload.decision
                    or existing.source_revision_id != payload.expected_source_revision_id
                    or existing.target_revision_id != payload.expected_target_revision_id
                    or (
                        payload.expected_resolved_content_sha256 is not None
                        and existing.resolved_content_sha256 != payload.expected_resolved_content_sha256
                    )
                ):
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail={
                            "code": "idempotency_key_mismatch",
                            "message": "Idempotency key already used for a different decision.",
                        },
                    ) from None
                replay_note: str | None = None
                if existing.note_ciphertext_b64 and existing.note_nonce_b64:
                    try:
                        replay_note = storage.decrypt_scoped_text(
                            existing.note_ciphertext_b64,
                            nonce_b64=existing.note_nonce_b64,
                            aad=review_approval_note_aad(
                                existing.id,
                                review.id,
                                editable_doc.id,
                                editable_doc.matter_id,
                                editable_doc.firm_id,
                            ),
                            key_id=existing.note_key_id,
                        )
                    except (StorageError, StorageIntegrityError, ValueError) as exc:
                        logger.error(
                            "Failed to decrypt approval note %s (%s).",
                            existing.id,
                            type(exc).__name__,
                        )
                        raise HTTPException(
                            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                            detail="Review approval integrity check failed.",
                        ) from None
                src_branch = db.get(DocumentBranch, review.source_branch_id)
                rev_nums = _rev_number_map(db, {existing.source_revision_id, existing.target_revision_id})
                user_names = _user_name_map(db, {existing.reviewer_id})
                response.status_code = status.HTTP_200_OK
                return ReviewApprovalItem(
                    id=existing.id,
                    review_request_id=existing.review_request_id,
                    source_revision_id=existing.source_revision_id,
                    source_revision_number=rev_nums.get(existing.source_revision_id),
                    target_revision_id=existing.target_revision_id,
                    target_revision_number=rev_nums.get(existing.target_revision_id),
                    resolved_content_sha256=existing.resolved_content_sha256,
                    decision=existing.decision,  # type: ignore[arg-type]
                    reviewer_id=existing.reviewer_id,
                    reviewer_name=user_names.get(existing.reviewer_id) if existing.reviewer_id else None,
                    note=replay_note,
                    is_stale=bool(src_branch and src_branch.head_revision_id != existing.source_revision_id),
                    created_at=existing.created_at,
                )
        raise
    db.refresh(approval)
    publish_document_event(
        db,
        ServerEventEnvelope(
            type="review_updated",
            editable_document_id=editable_doc.id,
            seq=new_sync_seq,
            branch_id=review.source_branch_id,
            revision_id=review.source_revision_id,
            review_request_id=review.id,
            actor_user_id=user.id,
            actor_name=user.full_name,
        ),
    )

    rev_nums = _rev_number_map(db, {approval.source_revision_id, approval.target_revision_id})
    return ReviewApprovalItem(
        id=approval.id,
        review_request_id=approval.review_request_id,
        source_revision_id=approval.source_revision_id,
        source_revision_number=rev_nums.get(approval.source_revision_id),
        target_revision_id=approval.target_revision_id,
        target_revision_number=rev_nums.get(approval.target_revision_id),
        resolved_content_sha256=approval.resolved_content_sha256,
        decision=approval.decision,  # type: ignore[arg-type]
        reviewer_id=user.id,
        reviewer_name=user.full_name,
        note=note_clean or None,
        is_stale=False,
        created_at=approval.created_at,
    )


# --- Three-Way Merge Endpoints ---


def _build_merge_preview(
    editable_document_id: str,
    response: Response,
    source_branch_id: str,
    target_branch_id: str,
    resolutions: list[ConflictResolutionInput],
    user: User,
    db: Session,
    storage: EncryptedFileStorage,
) -> MergePreviewResponse:
    editable_doc, _role = _require_editable_doc_action(
        db, user, editable_document_id, MatterAction.READ
    )
    response.headers["Cache-Control"] = "no-store"

    if source_branch_id == target_branch_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Source and target branches must be different.",
        )

    src_branch = db.get(DocumentBranch, source_branch_id)
    tgt_branch = db.get(DocumentBranch, target_branch_id)
    if (
        not src_branch
        or not tgt_branch
        or src_branch.editable_document_id != editable_doc.id
        or tgt_branch.editable_document_id != editable_doc.id
    ):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Resource not found.")

    # C2 fix: reject inactive source or target branches on merge preview.
    if src_branch.status != "active" or tgt_branch.status != "active":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "branch_not_active",
                "message": "Both source and target branches must be active to preview a merge.",
            },
        )

    all_revs = list(
        db.scalars(
            select(DocumentRevision).where(DocumentRevision.editable_document_id == editable_doc.id)
        ).all()
    )
    rev_map = {r.id: r for r in all_revs}
    src_rev = rev_map.get(src_branch.head_revision_id)
    tgt_rev = rev_map.get(tgt_branch.head_revision_id)
    if not src_rev or not tgt_rev:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Branch head revision is missing.",
        )

    lca = find_lowest_common_ancestor(all_revs, src_rev.id, tgt_rev.id)

    # Check whether an eligible approved review exists for this exact (source_head, target_head).
    eligible_review = db.scalar(
        select(ReviewRequest)
        .where(
            ReviewRequest.editable_document_id == editable_doc.id,
            ReviewRequest.source_branch_id == src_branch.id,
            ReviewRequest.target_branch_id == tgt_branch.id,
            ReviewRequest.status == "approved",
            ReviewRequest.source_revision_id == src_rev.id,
            ReviewRequest.target_revision_id == tgt_rev.id,
        )
        .order_by(ReviewRequest.decided_at.desc())
        .limit(1)
    )

    if lca.status == "missing" or lca.ancestor_id is None:
        return MergePreviewResponse(
            editable_document_id=editable_doc.id,
            source_branch_id=src_branch.id,
            source_branch_name=src_branch.name,
            source_revision_id=src_rev.id,
            source_revision_number=src_rev.revision_number,
            target_branch_id=tgt_branch.id,
            target_branch_name=tgt_branch.name,
            target_revision_id=tgt_rev.id,
            target_revision_number=tgt_rev.revision_number,
            status="missing_ancestor",
            common_ancestor_revision_id=None,
            common_ancestor_revision_number=None,
            eligible_review_request_id=eligible_review.id if eligible_review else None,
            has_valid_approval=eligible_review is not None,
        )

    if lca.status == "ambiguous":
        return MergePreviewResponse(
            editable_document_id=editable_doc.id,
            source_branch_id=src_branch.id,
            source_branch_name=src_branch.name,
            source_revision_id=src_rev.id,
            source_revision_number=src_rev.revision_number,
            target_branch_id=tgt_branch.id,
            target_branch_name=tgt_branch.name,
            target_revision_id=tgt_rev.id,
            target_revision_number=tgt_rev.revision_number,
            status="ambiguous_ancestor",
            common_ancestor_revision_id=None,
            common_ancestor_revision_number=None,
            ambiguous_ancestor_ids=lca.candidates,
            eligible_review_request_id=eligible_review.id if eligible_review else None,
            has_valid_approval=eligible_review is not None,
        )

    base_rev = rev_map[lca.ancestor_id]
    try:
        base_content = decrypt_revision_content(storage, base_rev)
        src_content = decrypt_revision_content(storage, src_rev)
        tgt_content = decrypt_revision_content(storage, tgt_rev)
    except (StorageError, StorageIntegrityError, ValueError) as exc:
        logger.error("Failed to decrypt revisions for merge preview on doc %s.", editable_doc.id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Document content integrity check failed.",
        ) from exc

    result = three_way_merge(base_content, src_content, tgt_content)
    merged_content = result.merged_content
    if result.status == "clean" and resolutions:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "unexpected_resolutions",
                "message": "Conflict resolutions are not permitted for a clean merge.",
            },
        )
    if result.status == "conflicts" and resolutions:
        resolved_content, errors = apply_conflict_resolutions(result, resolutions)
        if resolved_content is None or errors:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "code": "unresolved_conflicts",
                    "message": "; ".join(errors) or "All merge conflicts must be explicitly resolved.",
                },
            )
        merged_content = resolved_content

    merged_sha = (
        compute_content_sha256(canonical_content_json(merged_content))
        if merged_content is not None
        else None
    )
    return MergePreviewResponse(
        editable_document_id=editable_doc.id,
        source_branch_id=src_branch.id,
        source_branch_name=src_branch.name,
        source_revision_id=src_rev.id,
        source_revision_number=src_rev.revision_number,
        target_branch_id=tgt_branch.id,
        target_branch_name=tgt_branch.name,
        target_revision_id=tgt_rev.id,
        target_revision_number=tgt_rev.revision_number,
        status=result.status,
        common_ancestor_revision_id=base_rev.id,
        common_ancestor_revision_number=base_rev.revision_number,
        merged_content=merged_content,
        merged_content_sha256=merged_sha,
        conflicts=result.conflicts,
        concurrent_insertions=result.concurrent_insertions,
        reordered=result.reordered,
        auto_merged_block_ids=result.auto_merged_block_ids,
        eligible_review_request_id=eligible_review.id if eligible_review else None,
        has_valid_approval=eligible_review is not None,
    )


@router.get(
    "/editable-documents/{editable_document_id}/merge-preview",
    response_model=MergePreviewResponse,
)
def merge_preview(
    editable_document_id: str,
    response: Response,
    source_branch_id: str = Query(..., min_length=1),
    target_branch_id: str = Query(..., min_length=1),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    storage: EncryptedFileStorage = Depends(get_storage),
) -> MergePreviewResponse:
    return _build_merge_preview(
        editable_document_id=editable_document_id,
        response=response,
        source_branch_id=source_branch_id,
        target_branch_id=target_branch_id,
        resolutions=[],
        user=user,
        db=db,
        storage=storage,
    )


@router.post(
    "/editable-documents/{editable_document_id}/merge-preview",
    response_model=MergePreviewResponse,
)
def merge_preview_resolved(
    editable_document_id: str,
    payload: MergePreviewRequest,
    response: Response,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    storage: EncryptedFileStorage = Depends(get_storage),
) -> MergePreviewResponse:
    return _build_merge_preview(
        editable_document_id=editable_document_id,
        response=response,
        source_branch_id=payload.source_branch_id,
        target_branch_id=payload.target_branch_id,
        resolutions=payload.resolutions,
        user=user,
        db=db,
        storage=storage,
    )


@router.post(
    "/editable-documents/{editable_document_id}/merge",
    response_model=ExecuteMergeResponse,
    status_code=status.HTTP_201_CREATED,
)
def execute_merge(
    editable_document_id: str,
    payload: ExecuteMergeRequest,
    response: Response,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    storage: EncryptedFileStorage = Depends(get_storage),
) -> ExecuteMergeResponse:
    editable_doc, _role = _require_editable_doc_action(
        db, user, editable_document_id, MatterAction.MERGE
    )
    response.headers["Cache-Control"] = "no-store"

    # 1. Idempotency check first (H2 fix: include ancestor & canonical resolutions hash).
    serialized_res, res_sha256 = _canonical_resolutions_json_and_sha(payload.resolutions)
    idem_key = payload.idempotency_key.strip() if payload.idempotency_key else None
    if idem_key:
        existing_record = db.scalar(
            select(MergeRecord).where(
                MergeRecord.editable_document_id == editable_doc.id,
                MergeRecord.idempotency_key == idem_key,
            )
        )
        if existing_record is not None:
            if (
                existing_record.source_branch_id != payload.source_branch_id
                or existing_record.target_branch_id != payload.target_branch_id
                or existing_record.review_request_id != payload.review_request_id
                or existing_record.source_revision_id != payload.expected_source_revision_id
                or existing_record.target_revision_id != payload.expected_target_revision_id
                or existing_record.common_ancestor_revision_id != payload.expected_common_ancestor_revision_id
                or existing_record.resolution_sha256 != res_sha256
            ):
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail={
                        "code": "idempotency_key_mismatch",
                        "message": "Idempotency key was already used for a different merge payload.",
                    },
                )
            merged_rev = db.get(DocumentRevision, existing_record.merged_revision_id)
            if not merged_rev:
                raise HTTPException(
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    detail="Merged revision record missing.",
                )
            user_names = _user_name_map(db, {existing_record.merged_by, merged_rev.author_id})
            tgt_branch = db.get(DocumentBranch, existing_record.target_branch_id)
            response.status_code = status.HTTP_200_OK
            return ExecuteMergeResponse(
                merge_record=_to_merge_record_item(storage, existing_record, user_names=user_names),
                merged_revision=_to_revision_detail(
                    storage,
                    merged_rev,
                    current_revision_id=tgt_branch.head_revision_id if tgt_branch else None,
                    author_names=user_names,
                ),
                replayed=True,
            )

    # 2. Load branches and review request.
    if payload.source_branch_id == payload.target_branch_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Source and target branches must be different.",
        )

    src_branch = db.get(DocumentBranch, payload.source_branch_id)
    tgt_branch = db.get(DocumentBranch, payload.target_branch_id)
    if (
        not src_branch
        or not tgt_branch
        or src_branch.editable_document_id != editable_doc.id
        or tgt_branch.editable_document_id != editable_doc.id
    ):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Resource not found.")

    if src_branch.status != "active":
        _record_denied_workflow_event(
            db,
            actor_user_id=user.id,
            firm_id=editable_doc.firm_id,
            matter_id=editable_doc.matter_id,
            action="merge.rejected",
            target_type="editable_document",
            target_id=editable_doc.id,
            reason="branch_not_active",
            extra_metadata={
                "editable_document_id": editable_doc.id,
                "source_branch_id": src_branch.id,
                "target_branch_id": tgt_branch.id,
            },
        )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "branch_not_active",
                "message": "Source branch is already merged or archived.",
            },
        )
    # C2 fix: reject inactive target branch on merge execution.
    if tgt_branch.status != "active":
        _record_denied_workflow_event(
            db,
            actor_user_id=user.id,
            firm_id=editable_doc.firm_id,
            matter_id=editable_doc.matter_id,
            action="merge.rejected",
            target_type="editable_document",
            target_id=editable_doc.id,
            reason="branch_not_active",
            extra_metadata={
                "editable_document_id": editable_doc.id,
                "source_branch_id": src_branch.id,
                "target_branch_id": tgt_branch.id,
            },
        )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "branch_not_active",
                "message": "Target branch is already merged or archived.",
            },
        )

    review = db.get(ReviewRequest, payload.review_request_id)
    if not review or review.editable_document_id != editable_doc.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Resource not found.")

    if (
        review.source_branch_id != src_branch.id
        or review.target_branch_id != tgt_branch.id
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "approval_required",
                "message": "A partner-approved review for this source and target branch is required before merging.",
            },
        )
    if (
        review.status == "superseded"
        and tgt_branch.head_revision_id != payload.expected_target_revision_id
    ):
        _record_denied_workflow_event(
            db,
            actor_user_id=user.id,
            firm_id=editable_doc.firm_id,
            matter_id=editable_doc.matter_id,
            action="merge.rejected",
            target_type="review_request",
            target_id=review.id,
            reason="target_changed",
            extra_metadata={
                "editable_document_id": editable_doc.id,
                "source_branch_id": src_branch.id,
                "target_branch_id": tgt_branch.id,
                "target_revision_id": tgt_branch.head_revision_id,
            },
        )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "target_changed",
                "message": "Target branch has changed since the merge was prepared. Refresh preview and re-approve.",
            },
        )
    if review.status != "approved":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "approval_required",
                "message": "A partner-approved review for this source and target branch is required before merging.",
            },
        )

    # 3. Verify approval is bound to the exact current source branch head.
    if (
        src_branch.head_revision_id != review.source_revision_id
        or src_branch.head_revision_id != payload.expected_source_revision_id
    ):
        _record_denied_workflow_event(
            db,
            actor_user_id=user.id,
            firm_id=editable_doc.firm_id,
            matter_id=editable_doc.matter_id,
            action="merge.rejected",
            target_type="review_request",
            target_id=review.id,
            reason="stale_approval",
            extra_metadata={
                "editable_document_id": editable_doc.id,
                "source_branch_id": src_branch.id,
                "target_branch_id": tgt_branch.id,
                "source_revision_id": review.source_revision_id,
                "target_revision_id": review.target_revision_id,
            },
        )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "stale_approval",
                "message": "Source branch has changed since approval. Obtain a new approval for the current head.",
            },
        )

    # 4. Verify target branch has not changed since merge was prepared/approved.
    if tgt_branch.head_revision_id != payload.expected_target_revision_id:
        _record_denied_workflow_event(
            db,
            actor_user_id=user.id,
            firm_id=editable_doc.firm_id,
            matter_id=editable_doc.matter_id,
            action="merge.rejected",
            target_type="review_request",
            target_id=review.id,
            reason="target_changed",
            extra_metadata={
                "editable_document_id": editable_doc.id,
                "source_branch_id": src_branch.id,
                "target_branch_id": tgt_branch.id,
                "target_revision_id": tgt_branch.head_revision_id,
            },
        )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "target_changed",
                "message": "Target branch has changed since the merge was prepared. Refresh preview and re-approve.",
            },
        )
    if review.target_revision_id != tgt_branch.head_revision_id:
        _record_denied_workflow_event(
            db,
            actor_user_id=user.id,
            firm_id=editable_doc.firm_id,
            matter_id=editable_doc.matter_id,
            action="merge.rejected",
            target_type="review_request",
            target_id=review.id,
            reason="stale_approval",
            extra_metadata={
                "editable_document_id": editable_doc.id,
                "source_branch_id": src_branch.id,
                "target_branch_id": tgt_branch.id,
                "source_revision_id": review.source_revision_id,
                "target_revision_id": review.target_revision_id,
            },
        )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "stale_approval",
                "message": "Target branch moved since approval. Obtain a new approval before merging.",
            },
        )

    # 5. Locate matching immutable approval row.
    approval = db.scalar(
        select(ReviewApproval)
        .where(
            ReviewApproval.review_request_id == review.id,
            ReviewApproval.decision == "approved",
            ReviewApproval.source_revision_id == src_branch.head_revision_id,
            ReviewApproval.target_revision_id == tgt_branch.head_revision_id,
        )
        .order_by(ReviewApproval.created_at.desc())
        .limit(1)
    )
    if approval is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "approval_required",
                "message": "No valid approval exists for the exact source and target revisions.",
            },
        )

    # 6. Validate unique lowest common ancestor.
    all_revs = list(
        db.scalars(
            select(DocumentRevision).where(DocumentRevision.editable_document_id == editable_doc.id)
        ).all()
    )
    rev_map = {r.id: r for r in all_revs}
    lca = find_lowest_common_ancestor(
        all_revs, src_branch.head_revision_id, tgt_branch.head_revision_id
    )
    if lca.status == "missing" or lca.ancestor_id is None:
        _record_denied_workflow_event(
            db,
            actor_user_id=user.id,
            firm_id=editable_doc.firm_id,
            matter_id=editable_doc.matter_id,
            action="merge.rejected",
            target_type="review_request",
            target_id=review.id,
            reason="missing_ancestor",
            extra_metadata={
                "editable_document_id": editable_doc.id,
                "source_branch_id": src_branch.id,
                "target_branch_id": tgt_branch.id,
            },
        )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "missing_ancestor",
                "message": "No common ancestor exists between source and target branches.",
            },
        )
    if lca.status == "ambiguous":
        _record_denied_workflow_event(
            db,
            actor_user_id=user.id,
            firm_id=editable_doc.firm_id,
            matter_id=editable_doc.matter_id,
            action="merge.rejected",
            target_type="review_request",
            target_id=review.id,
            reason="ambiguous_ancestor",
            extra_metadata={
                "editable_document_id": editable_doc.id,
                "source_branch_id": src_branch.id,
                "target_branch_id": tgt_branch.id,
            },
        )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "ambiguous_ancestor",
                "message": "Ambiguous common ancestor detected. Automatic merge is refused.",
            },
        )
    if lca.ancestor_id != payload.expected_common_ancestor_revision_id:
        _record_denied_workflow_event(
            db,
            actor_user_id=user.id,
            firm_id=editable_doc.firm_id,
            matter_id=editable_doc.matter_id,
            action="merge.rejected",
            target_type="review_request",
            target_id=review.id,
            reason="ancestor_mismatch",
            extra_metadata={
                "editable_document_id": editable_doc.id,
                "source_branch_id": src_branch.id,
                "target_branch_id": tgt_branch.id,
            },
        )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "ancestor_mismatch",
                "message": "Common ancestor changed since preview. Refresh merge preview.",
            },
        )

    base_rev = rev_map[lca.ancestor_id]
    src_rev = rev_map[src_branch.head_revision_id]
    tgt_rev = rev_map[tgt_branch.head_revision_id]

    try:
        base_content = decrypt_revision_content(storage, base_rev)
        src_content = decrypt_revision_content(storage, src_rev)
        tgt_content = decrypt_revision_content(storage, tgt_rev)
    except (StorageError, StorageIntegrityError, ValueError) as exc:
        logger.error("Failed to decrypt revisions for merge execution on doc %s.", editable_doc.id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Document content integrity check failed.",
        ) from exc

    # 7. Run three-way merge & enforce explicit resolution of all conflicts.
    merge_res = three_way_merge(base_content, src_content, tgt_content)
    if merge_res.status == "conflicts":
        final_content, errors = apply_conflict_resolutions(merge_res, payload.resolutions)
        if final_content is None or errors:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "code": "unresolved_conflicts",
                    "message": "; ".join(errors) or "All merge conflicts must be explicitly resolved.",
                },
            )
    else:
        # H3 fix: reject spurious/fabricated resolutions on a clean merge.
        if payload.resolutions:
            _record_denied_workflow_event(
                db,
                actor_user_id=user.id,
                firm_id=editable_doc.firm_id,
                matter_id=editable_doc.matter_id,
                action="merge.rejected",
                target_type="review_request",
                target_id=review.id,
                reason="unexpected_resolutions",
                extra_metadata={
                    "editable_document_id": editable_doc.id,
                    "source_branch_id": src_branch.id,
                    "target_branch_id": tgt_branch.id,
                },
            )
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "code": "unexpected_resolutions",
                    "message": "Conflict resolutions are not permitted for a clean merge.",
                },
            )
        assert merge_res.merged_content is not None
        final_content = merge_res.merged_content

    # H4 fix: verify the exact resolved combined content matches the partner-approved hash.
    final_canonical = canonical_content_json(final_content)
    final_sha256 = compute_content_sha256(final_canonical)
    if approval.resolved_content_sha256 != final_sha256:
        _record_denied_workflow_event(
            db,
            actor_user_id=user.id,
            firm_id=editable_doc.firm_id,
            matter_id=editable_doc.matter_id,
            action="merge.rejected",
            target_type="review_request",
            target_id=review.id,
            reason="approval_content_mismatch",
            extra_metadata={
                "editable_document_id": editable_doc.id,
                "source_branch_id": src_branch.id,
                "target_branch_id": tgt_branch.id,
                "source_revision_id": review.source_revision_id,
                "target_revision_id": review.target_revision_id,
            },
        )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "approval_content_mismatch",
                "message": (
                    "The resolved merge content does not match the exact content approved "
                    "by the partner. Obtain a new approval for this resolved wording."
                ),
            },
        )

    # 8. Atomic single-transaction commit: merged revision + CAS target head + branch status +
    #    review status + encrypted merge record + audit event.
    now = _utcnow()
    merged_rev_id = str(uuid.uuid4())
    merge_record_id = str(uuid.uuid4())
    next_rev_num = _next_revision_number(db, editable_doc.id)
    summary_text = (
        payload.change_summary.strip()
        or f"Merge branch '{src_branch.name}' into '{tgt_branch.name}'"
    )[:255]

    _canonical, digest, encrypted = encrypt_revision_content(
        storage,
        revision_id=merged_rev_id,
        editable_document_id=editable_doc.id,
        matter_id=editable_doc.matter_id,
        firm_id=editable_doc.firm_id,
        content=final_content,
    )
    merged_rev = DocumentRevision(
        id=merged_rev_id,
        editable_document_id=editable_doc.id,
        firm_id=editable_doc.firm_id,
        matter_id=editable_doc.matter_id,
        revision_number=next_rev_num,
        parent_revision_id=tgt_rev.id,
        second_parent_revision_id=src_rev.id,
        branch_id=tgt_branch.id,
        author_id=user.id,
        change_summary=summary_text,
        content_sha256=digest,
        block_count=len(final_content.blocks),
        content_ciphertext_b64=encrypted.ciphertext_b64,
        content_nonce_b64=encrypted.nonce_b64,
        content_key_id=encrypted.key_id,
        encryption_algorithm=encrypted.algorithm,
        idempotency_key=None,
        metadata_json=json.dumps(
            {
                "origin": "three_way_merge",
                "source_branch_id": src_branch.id,
                "target_branch_id": tgt_branch.id,
                "common_ancestor_revision_id": base_rev.id,
                "conflict_count": len(merge_res.conflicts),
            },
            sort_keys=True,
        ),
        created_at=now,
    )

    res_ct = res_nonce = res_kid = None
    if serialized_res is not None:
        enc_res = storage.encrypt_scoped_text(
            serialized_res,
            aad=merge_resolution_aad(
                merge_record_id,
                editable_doc.id,
                editable_doc.matter_id,
                editable_doc.firm_id,
            ),
        )
        res_ct = enc_res.ciphertext_b64
        res_nonce = enc_res.nonce_b64
        res_kid = enc_res.key_id

    merge_record = MergeRecord(
        id=merge_record_id,
        editable_document_id=editable_doc.id,
        firm_id=editable_doc.firm_id,
        matter_id=editable_doc.matter_id,
        source_branch_id=src_branch.id,
        target_branch_id=tgt_branch.id,
        review_request_id=review.id,
        approval_id=approval.id,
        common_ancestor_revision_id=base_rev.id,
        source_revision_id=src_rev.id,
        target_revision_id=tgt_rev.id,
        merged_revision_id=merged_rev.id,
        merged_by=user.id,
        conflict_count=len(merge_res.conflicts),
        resolution_sha256=res_sha256,
        resolution_ciphertext_b64=res_ct,
        resolution_nonce_b64=res_nonce,
        resolution_key_id=res_kid,
        encryption_algorithm="AES-256-GCM",
        idempotency_key=idem_key,
        created_at=now,
    )

    try:
        db.add(merged_rev)
        db.flush()

        # C3 fix: conditionally claim the source branch transition inside the same transaction.
        cas_src = db.execute(
            update(DocumentBranch)
            .where(
                DocumentBranch.id == src_branch.id,
                DocumentBranch.status == "active",
                DocumentBranch.head_revision_id == src_rev.id,
            )
            .values(
                status="merged",
                updated_at=now,
            )
        )
        if cas_src.rowcount != 1:
            db.rollback()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "code": "branch_not_active",
                    "message": "Source branch changed or was already merged concurrently. Merge aborted.",
                },
            )

        cas_tgt = db.execute(
            update(DocumentBranch)
            .where(
                DocumentBranch.id == tgt_branch.id,
                DocumentBranch.status == "active",
                DocumentBranch.head_revision_id == tgt_rev.id,
            )
            .values(
                head_revision_id=merged_rev.id,
                head_revision_number=next_rev_num,
                updated_at=now,
            )
        )
        if cas_tgt.rowcount != 1:
            db.rollback()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "code": "target_changed",
                    "message": "Target branch changed concurrently during merge. Merge aborted.",
                },
            )

        if tgt_branch.is_default:
            db.execute(
                update(EditableDocument)
                .where(EditableDocument.id == editable_doc.id)
                .values(
                    current_revision_id=merged_rev.id,
                    current_revision_number=next_rev_num,
                    updated_at=now,
                )
            )

        cas_review = db.execute(
            update(ReviewRequest)
            .where(
                ReviewRequest.id == review.id,
                ReviewRequest.status == "approved",
            )
            .values(
                status="merged",
                merged_revision_id=merged_rev.id,
                updated_at=now,
            )
        )
        if cas_review.rowcount != 1:
            db.rollback()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "code": "approval_required",
                    "message": "Review request status changed concurrently. Merge aborted.",
                },
            )

        # Supersede any approved reviews whose source or target branch is the branch we just advanced.
        supersede_approved_reviews_for_branch(db, tgt_branch.id, merged_rev.id)

        db.add(merge_record)
        record_audit_event(
            db,
            actor_user_id=user.id,
            firm_id=editable_doc.firm_id,
            matter_id=editable_doc.matter_id,
            action="merge.executed",
            target_type="merge_record",
            target_id=merge_record.id,
            outcome="succeeded",
            metadata={
                "source_branch_id": src_branch.id,
                "target_branch_id": tgt_branch.id,
                "review_request_id": review.id,
                "approval_id": approval.id,
                "common_ancestor_revision_id": base_rev.id,
                "merged_revision_id": merged_rev.id,
                "conflict_count": len(merge_res.conflicts),
            },
        )
        new_sync_seq = bump_sync_seq(db, editable_doc.id)
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        if idem_key:
            existing_record = db.scalar(
                select(MergeRecord).where(
                    MergeRecord.editable_document_id == editable_doc.id,
                    MergeRecord.idempotency_key == idem_key,
                )
            )
            if existing_record is not None:
                if (
                    existing_record.source_branch_id == payload.source_branch_id
                    and existing_record.target_branch_id == payload.target_branch_id
                    and existing_record.review_request_id == payload.review_request_id
                    and existing_record.source_revision_id == payload.expected_source_revision_id
                    and existing_record.target_revision_id == payload.expected_target_revision_id
                    and existing_record.common_ancestor_revision_id == payload.expected_common_ancestor_revision_id
                    and existing_record.resolution_sha256 == res_sha256
                ):
                    merged_rev_existing = db.get(DocumentRevision, existing_record.merged_revision_id)
                    if merged_rev_existing:
                        user_names = _user_name_map(
                            db, {existing_record.merged_by, merged_rev_existing.author_id}
                        )
                        tgt_existing = db.get(DocumentBranch, existing_record.target_branch_id)
                        response.status_code = status.HTTP_200_OK
                        return ExecuteMergeResponse(
                            merge_record=_to_merge_record_item(
                                storage, existing_record, user_names=user_names
                            ),
                            merged_revision=_to_revision_detail(
                                storage,
                                merged_rev_existing,
                                current_revision_id=tgt_existing.head_revision_id if tgt_existing else None,
                                author_names=user_names,
                            ),
                            replayed=True,
                        )
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail={
                        "code": "idempotency_key_mismatch",
                        "message": "Idempotency key was already used for a different merge payload.",
                    },
                ) from exc
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "merge_conflict",
                "message": "Merge could not be completed due to a concurrent update.",
            },
        ) from exc

    db.refresh(merge_record)
    db.refresh(merged_rev)
    db.refresh(tgt_branch)
    publish_document_event(
        db,
        ServerEventEnvelope(
            type="branch_merged",
            editable_document_id=editable_doc.id,
            seq=new_sync_seq,
            branch_id=tgt_branch.id,
            revision_id=merged_rev.id,
            revision_number=merged_rev.revision_number,
            review_request_id=review.id,
            actor_user_id=user.id,
            actor_name=user.full_name,
        ),
    )
    user_names = {user.id: user.full_name}
    return ExecuteMergeResponse(
        merge_record=_to_merge_record_item(storage, merge_record, user_names=user_names),
        merged_revision=_to_revision_detail(
            storage,
            merged_rev,
            current_revision_id=tgt_branch.head_revision_id,
            author_names=user_names,
        ),
        replayed=False,
    )


@router.get(
    "/editable-documents/{editable_document_id}/merges",
    response_model=list[MergeRecordItem],
)
def list_merges(
    editable_document_id: str,
    response: Response,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    storage: EncryptedFileStorage = Depends(get_storage),
) -> list[MergeRecordItem]:
    editable_doc, _role = _require_editable_doc_action(
        db, user, editable_document_id, MatterAction.READ
    )
    records = db.scalars(
        select(MergeRecord)
        .where(MergeRecord.editable_document_id == editable_doc.id)
        .order_by(MergeRecord.created_at.desc())
    ).all()
    user_names = _user_name_map(db, {r.merged_by for r in records})
    response.headers["Cache-Control"] = "no-store"
    return [_to_merge_record_item(storage, r, user_names=user_names) for r in records]
