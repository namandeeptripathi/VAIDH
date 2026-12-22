"""Milestone 3 API: structured editable documents, immutable revisions, comments, references."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import logging
import uuid

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.documents import get_storage
from app.db import get_db
from app.models.branching import DocumentBranch
from app.models.document import Document
from app.models.editor import DocumentComment, DocumentReference, DocumentRevision, EditableDocument
from app.models.identity import User
from app.schemas.editor import (
    CommentCreateRequest,
    CommentItem,
    EditableDocumentCreateRequest,
    EditableDocumentDetailResponse,
    EditableDocumentSummaryItem,
    ImportSourceToEditorRequest,
    ReferenceCreateRequest,
    ReferenceItem,
    RevisionDetailResponse,
    RevisionSummaryItem,
    SaveRevisionRequest,
    SaveRevisionResponse,
    StructuredContentSchema,
)
from app.security.audit import record_audit_event
from app.security.auth import get_current_user
from app.security.authorization import AuthorizationService, ROLE_PERMISSIONS, MatterAction
from app.realtime.schemas import ServerEventEnvelope
from app.realtime.sync import bump_sync_seq, publish_document_event
from app.services.branching import ensure_default_branch, supersede_approved_reviews_for_branch
from app.services.editor import (
    build_default_blank_content,
    canonical_content_json,
    comment_aad,
    compute_content_sha256,
    convert_source_bytes_to_structured_content,
    decrypt_comment_body,
    decrypt_reference_note,
    decrypt_revision_content,
    encrypt_revision_content,
    get_block_ids,
    reference_aad,
    safe_metadata_dict,
)
from app.services.storage import EncryptedFileStorage, StorageError, StorageIntegrityError

logger = logging.getLogger(__name__)
router = APIRouter(tags=["editor"])


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _require_editable_doc_action(
    db: Session,
    user: User,
    editable_document_id: str,
    action: MatterAction,
) -> tuple[EditableDocument, str]:
    editable_doc = db.get(EditableDocument, editable_document_id)
    if not editable_doc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Resource not found.")
    ctx = AuthorizationService(db).require_matter_action(user, editable_doc.matter_id, action)
    return editable_doc, ctx.matter_membership.role


def _user_name_map(db: Session, user_ids: set[str | None]) -> dict[str, str]:
    ids = [uid for uid in user_ids if uid]
    if not ids:
        return {}
    rows = db.scalars(select(User).where(User.id.in_(ids))).all()
    return {u.id: u.full_name for u in rows}


def _to_revision_summary(
    rev: DocumentRevision,
    *,
    current_revision_id: str | None,
    author_names: dict[str, str],
) -> RevisionSummaryItem:
    return RevisionSummaryItem(
        id=rev.id,
        editable_document_id=rev.editable_document_id,
        revision_number=rev.revision_number,
        parent_revision_id=rev.parent_revision_id,
        author_id=rev.author_id,
        author_name=author_names.get(rev.author_id) if rev.author_id else None,
        change_summary=rev.change_summary,
        content_sha256=rev.content_sha256,
        block_count=rev.block_count,
        encryption_algorithm=rev.encryption_algorithm,
        is_current=rev.id == current_revision_id,
        metadata=safe_metadata_dict(rev.metadata_json),
        created_at=rev.created_at,
    )


def _to_revision_detail(
    storage: EncryptedFileStorage,
    rev: DocumentRevision,
    *,
    current_revision_id: str | None,
    author_names: dict[str, str],
) -> RevisionDetailResponse:
    try:
        content = decrypt_revision_content(storage, rev)
    except (StorageError, StorageIntegrityError, ValueError) as exc:
        logger.error("Failed to decrypt or verify document revision %s.", rev.id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Document content integrity check failed.",
        ) from exc
    summary = _to_revision_summary(
        rev,
        current_revision_id=current_revision_id,
        author_names=author_names,
    )
    return RevisionDetailResponse(**summary.model_dump(), content=content)


def _to_editable_summary(
    editable_doc: EditableDocument,
    source_doc: Document | None,
) -> EditableDocumentSummaryItem:
    return EditableDocumentSummaryItem(
        id=editable_doc.id,
        matter_id=editable_doc.matter_id,
        source_document_id=editable_doc.source_document_id,
        source_display_name=source_doc.display_name if source_doc else None,
        source_revision=source_doc.source_revision if source_doc else None,
        title=editable_doc.title,
        status=editable_doc.status,
        current_revision_id=editable_doc.current_revision_id,
        current_revision_number=editable_doc.current_revision_number,
        created_by=editable_doc.created_by,
        created_at=editable_doc.created_at,
        updated_at=editable_doc.updated_at,
    )


def _permissions_dict(role: str) -> dict[str, bool]:
    allowed = ROLE_PERMISSIONS.get(role, frozenset())
    return {
        "can_read": MatterAction.READ in allowed,
        "can_edit": MatterAction.EDIT in allowed,
        "can_comment": MatterAction.COMMENT in allowed,
        "can_branch": MatterAction.BRANCH_CREATE in allowed,
        "can_request_review": MatterAction.REVIEW_REQUEST in allowed,
        "can_approve": MatterAction.APPROVE in allowed,
        "can_merge": MatterAction.MERGE in allowed,
    }


def _create_initial_editable_document(
    db: Session,
    storage: EncryptedFileStorage,
    *,
    firm_id: str,
    matter_id: str,
    user: User,
    title: str,
    content: StructuredContentSchema,
    change_summary: str,
    source_document: Document | None = None,
    origin: str = "created_blank",
) -> tuple[EditableDocument, DocumentRevision]:
    now = _utcnow()
    editable_doc_id = str(uuid.uuid4())
    revision_id = str(uuid.uuid4())

    _canonical, digest, encrypted = encrypt_revision_content(
        storage,
        revision_id=revision_id,
        editable_document_id=editable_doc_id,
        matter_id=matter_id,
        firm_id=firm_id,
        content=content,
    )

    editable_doc = EditableDocument(
        id=editable_doc_id,
        firm_id=firm_id,
        matter_id=matter_id,
        source_document_id=source_document.id if source_document else None,
        title=title.strip(),
        status="active",
        current_revision_id=None,
        current_revision_number=0,
        created_by=user.id,
        created_at=now,
        updated_at=now,
    )
    db.add(editable_doc)
    db.flush()

    metadata = {"origin": origin}
    if source_document:
        metadata["source_document_id"] = source_document.id
        if source_document.source_id:
            metadata["source_id"] = source_document.source_id
        if source_document.source_revision is not None:
            metadata["source_revision"] = source_document.source_revision

    revision = DocumentRevision(
        id=revision_id,
        editable_document_id=editable_doc.id,
        firm_id=firm_id,
        matter_id=matter_id,
        revision_number=1,
        parent_revision_id=None,
        author_id=user.id,
        change_summary=change_summary.strip()[:255],
        content_sha256=digest,
        block_count=len(content.blocks),
        content_ciphertext_b64=encrypted.ciphertext_b64,
        content_nonce_b64=encrypted.nonce_b64,
        content_key_id=encrypted.key_id,
        encryption_algorithm=encrypted.algorithm,
        idempotency_key=None,
        metadata_json=json.dumps(metadata, sort_keys=True),
        created_at=now,
    )
    db.add(revision)
    db.flush()

    editable_doc.current_revision_id = revision.id
    editable_doc.current_revision_number = 1
    editable_doc.updated_at = now

    # Automatically create the default `main` branch anchored at Revision 1.
    main_branch = DocumentBranch(
        id=str(uuid.uuid4()),
        editable_document_id=editable_doc.id,
        firm_id=firm_id,
        matter_id=matter_id,
        name="main",
        name_normalized="main",
        is_default=True,
        base_revision_id=revision.id,
        head_revision_id=revision.id,
        head_revision_number=1,
        status="active",
        created_by=user.id,
        created_at=now,
        updated_at=now,
    )
    db.add(main_branch)
    db.flush()
    return editable_doc, revision


# --- Editable Documents ---


@router.get(
    "/matters/{matter_id}/editable-documents",
    response_model=list[EditableDocumentSummaryItem],
)
def list_editable_documents(
    matter_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[EditableDocumentSummaryItem]:
    AuthorizationService(db).require_matter_action(user, matter_id, MatterAction.READ)
    rows = db.scalars(
        select(EditableDocument)
        .where(EditableDocument.matter_id == matter_id)
        .order_by(EditableDocument.updated_at.desc())
    ).all()
    source_ids = {r.source_document_id for r in rows if r.source_document_id}
    source_map: dict[str, Document] = {}
    if source_ids:
        for doc in db.scalars(select(Document).where(Document.id.in_(source_ids))).all():
            source_map[doc.id] = doc
    return [_to_editable_summary(r, source_map.get(r.source_document_id or "")) for r in rows]


@router.post(
    "/matters/{matter_id}/editable-documents",
    response_model=EditableDocumentDetailResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_editable_document(
    matter_id: str,
    payload: EditableDocumentCreateRequest,
    response: Response,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    storage: EncryptedFileStorage = Depends(get_storage),
) -> EditableDocumentDetailResponse:
    ctx = AuthorizationService(db).require_matter_action(user, matter_id, MatterAction.EDIT)
    title = payload.title.strip()
    if not title:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Title cannot be blank.")

    source_doc: Document | None = None
    if payload.source_document_id:
        source_doc = db.get(Document, payload.source_document_id)
        if not source_doc or source_doc.matter_id != matter_id:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Resource not found.")

    content = payload.content or build_default_blank_content(title)
    editable_doc, revision = _create_initial_editable_document(
        db,
        storage,
        firm_id=ctx.matter.firm_id,
        matter_id=matter_id,
        user=user,
        title=title,
        content=content,
        change_summary=payload.change_summary or "Initial draft",
        source_document=source_doc,
        origin="created_blank",
    )
    record_audit_event(
        db,
        actor_user_id=user.id,
        firm_id=ctx.matter.firm_id,
        matter_id=matter_id,
        action="editable_document.created",
        target_type="editable_document",
        target_id=editable_doc.id,
        outcome="succeeded",
        metadata={"revision_id": revision.id, "revision_number": 1},
    )
    db.commit()
    db.refresh(editable_doc)
    db.refresh(revision)

    response.headers["Cache-Control"] = "no-store"
    rev_detail = _to_revision_detail(
        storage,
        revision,
        current_revision_id=editable_doc.current_revision_id,
        author_names={user.id: user.full_name},
    )
    return EditableDocumentDetailResponse(
        **_to_editable_summary(editable_doc, source_doc).model_dump(),
        current_revision=rev_detail,
        permissions=_permissions_dict(ctx.matter_membership.role),
    )


@router.post(
    "/documents/{document_id}/editable-copy",
    response_model=EditableDocumentDetailResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_editable_from_source(
    document_id: str,
    payload: ImportSourceToEditorRequest,
    response: Response,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    storage: EncryptedFileStorage = Depends(get_storage),
) -> EditableDocumentDetailResponse:
    """Create a separate editable working document from an immutable source file."""
    source_doc = db.get(Document, document_id)
    if not source_doc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Resource not found.")
    ctx = AuthorizationService(db).require_matter_action(user, source_doc.matter_id, MatterAction.EDIT)

    try:
        plaintext_bytes = storage.get_bytes(
            source_doc.storage_key,
            nonce_b64=source_doc.encryption_nonce_b64,
            document_id=source_doc.id,
            matter_id=source_doc.matter_id,
            firm_id=source_doc.firm_id,
            expected_sha256=source_doc.sha256_checksum,
            key_id=source_doc.encryption_key_id,
            db=db,
        )
    except (StorageError, StorageIntegrityError) as exc:
        logger.error("Failed to read source document %s for editable import.", source_doc.id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Source document is unavailable or failed integrity verification.",
        ) from exc

    content = convert_source_bytes_to_structured_content(source_doc, plaintext_bytes)
    default_title = source_doc.display_name.rsplit(".", 1)[0]
    title = (payload.title or f"{default_title} (Editable Draft)").strip()

    editable_doc, revision = _create_initial_editable_document(
        db,
        storage,
        firm_id=ctx.matter.firm_id,
        matter_id=source_doc.matter_id,
        user=user,
        title=title,
        content=content,
        change_summary=payload.change_summary or "Imported from source document",
        source_document=source_doc,
        origin="import_source",
    )
    record_audit_event(
        db,
        actor_user_id=user.id,
        firm_id=ctx.matter.firm_id,
        matter_id=source_doc.matter_id,
        action="editable_document.imported_from_source",
        target_type="editable_document",
        target_id=editable_doc.id,
        outcome="succeeded",
        metadata={
            "source_document_id": source_doc.id,
            "revision_id": revision.id,
            "revision_number": 1,
        },
    )
    db.commit()
    db.refresh(editable_doc)
    db.refresh(revision)

    response.headers["Cache-Control"] = "no-store"
    rev_detail = _to_revision_detail(
        storage,
        revision,
        current_revision_id=editable_doc.current_revision_id,
        author_names={user.id: user.full_name},
    )
    return EditableDocumentDetailResponse(
        **_to_editable_summary(editable_doc, source_doc).model_dump(),
        current_revision=rev_detail,
        permissions=_permissions_dict(ctx.matter_membership.role),
    )


@router.get(
    "/editable-documents/{editable_document_id}",
    response_model=EditableDocumentDetailResponse,
)
def get_editable_document(
    editable_document_id: str,
    response: Response,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    storage: EncryptedFileStorage = Depends(get_storage),
) -> EditableDocumentDetailResponse:
    editable_doc, role = _require_editable_doc_action(
        db, user, editable_document_id, MatterAction.READ
    )
    source_doc = (
        db.get(Document, editable_doc.source_document_id)
        if editable_doc.source_document_id
        else None
    )
    current_rev = (
        db.get(DocumentRevision, editable_doc.current_revision_id)
        if editable_doc.current_revision_id
        else None
    )
    author_names = _user_name_map(db, {current_rev.author_id} if current_rev else set())
    response.headers["Cache-Control"] = "no-store"
    return EditableDocumentDetailResponse(
        **_to_editable_summary(editable_doc, source_doc).model_dump(),
        current_revision=(
            _to_revision_detail(
                storage,
                current_rev,
                current_revision_id=editable_doc.current_revision_id,
                author_names=author_names,
            )
            if current_rev
            else None
        ),
        permissions=_permissions_dict(role),
    )


# --- Immutable Revisions & Optimistic Concurrency ---


@router.get(
    "/editable-documents/{editable_document_id}/revisions",
    response_model=list[RevisionSummaryItem],
)
def list_revisions(
    editable_document_id: str,
    response: Response,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[RevisionSummaryItem]:
    editable_doc, _role = _require_editable_doc_action(
        db, user, editable_document_id, MatterAction.READ
    )
    revs = db.scalars(
        select(DocumentRevision)
        .where(DocumentRevision.editable_document_id == editable_doc.id)
        .order_by(DocumentRevision.revision_number.desc())
    ).all()
    author_names = _user_name_map(db, {r.author_id for r in revs})
    response.headers["Cache-Control"] = "no-store"
    return [
        _to_revision_summary(
            r,
            current_revision_id=editable_doc.current_revision_id,
            author_names=author_names,
        )
        for r in revs
    ]


@router.get(
    "/editable-documents/{editable_document_id}/revisions/{revision_id}",
    response_model=RevisionDetailResponse,
)
def get_revision(
    editable_document_id: str,
    revision_id: str,
    response: Response,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    storage: EncryptedFileStorage = Depends(get_storage),
) -> RevisionDetailResponse:
    editable_doc, _role = _require_editable_doc_action(
        db, user, editable_document_id, MatterAction.READ
    )
    rev = db.get(DocumentRevision, revision_id)
    if not rev or rev.editable_document_id != editable_doc.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Resource not found.")
    author_names = _user_name_map(db, {rev.author_id})
    response.headers["Cache-Control"] = "no-store"
    return _to_revision_detail(
        storage,
        rev,
        current_revision_id=editable_doc.current_revision_id,
        author_names=author_names,
    )


def _conflict_response(
    db: Session,
    *,
    editable_doc: EditableDocument,
    base_revision_id: str,
) -> HTTPException:
    current_rev = (
        db.get(DocumentRevision, editable_doc.current_revision_id)
        if editable_doc.current_revision_id
        else None
    )
    author_name: str | None = None
    if current_rev and current_rev.author_id:
        author = db.get(User, current_rev.author_id)
        author_name = author.full_name if author else None
    return HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail={
            "code": "revision_conflict",
            "message": "Document has been updated since you opened this revision.",
            "conflict": {
                "base_revision_id": base_revision_id,
                "current_revision_id": editable_doc.current_revision_id,
                "current_revision_number": editable_doc.current_revision_number,
                "current_author_id": current_rev.author_id if current_rev else None,
                "current_author_name": author_name,
                "current_updated_at": (
                    current_rev.created_at.isoformat() if current_rev else None
                ),
            },
        },
    )


@router.post(
    "/editable-documents/{editable_document_id}/revisions",
    response_model=SaveRevisionResponse,
    status_code=status.HTTP_201_CREATED,
)
def save_revision(
    editable_document_id: str,
    payload: SaveRevisionRequest,
    response: Response,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    storage: EncryptedFileStorage = Depends(get_storage),
) -> SaveRevisionResponse:
    editable_doc, _role = _require_editable_doc_action(
        db, user, editable_document_id, MatterAction.EDIT
    )
    response.headers["Cache-Control"] = "no-store"

    canonical = canonical_content_json(payload.content)
    content_sha256 = compute_content_sha256(canonical)
    idem_key = payload.idempotency_key.strip() if payload.idempotency_key else None
    main_branch = ensure_default_branch(db, editable_doc)

    # 1. Check idempotency key first so safe retries never create duplicate revisions.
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
                or (main_branch is not None and existing.branch_id != main_branch.id)
            ):
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail={
                        "code": "idempotency_key_mismatch",
                        "message": "Idempotency key was already used for a different save payload.",
                    },
                )
            record_audit_event(
                db,
                actor_user_id=user.id,
                firm_id=editable_doc.firm_id,
                matter_id=editable_doc.matter_id,
                action="revision.idempotent_replay",
                target_type="document_revision",
                target_id=existing.id,
                outcome="succeeded",
                metadata={"revision_number": existing.revision_number},
            )
            db.commit()
            response.status_code = status.HTTP_200_OK
            author_names = _user_name_map(db, {existing.author_id})
            return SaveRevisionResponse(
                revision=_to_revision_detail(
                    storage,
                    existing,
                    current_revision_id=editable_doc.current_revision_id,
                    author_names=author_names,
                ),
                replayed=True,
            )

    # 2. Verify base revision exists for this document.
    base_rev = db.get(DocumentRevision, payload.base_revision_id)
    if not base_rev or base_rev.editable_document_id != editable_doc.id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid base_revision_id for this document.",
        )

    # 3. Optimistic concurrency check: reject stale base revision.
    if editable_doc.current_revision_id != payload.base_revision_id:
        record_audit_event(
            db,
            actor_user_id=user.id,
            firm_id=editable_doc.firm_id,
            matter_id=editable_doc.matter_id,
            action="revision.conflict_rejected",
            target_type="editable_document",
            target_id=editable_doc.id,
            outcome="denied",
            metadata={
                "base_revision_id": payload.base_revision_id,
                "current_revision_id": editable_doc.current_revision_id,
            },
        )
        db.commit()
        raise _conflict_response(
            db,
            editable_doc=editable_doc,
            base_revision_id=payload.base_revision_id,
        )

    # 4. Encrypt content and perform atomic compare-and-swap head update.
    now = _utcnow()
    new_revision_id = str(uuid.uuid4())
    # C1 fix: always compute document-wide monotonic revision_number across ALL branches.
    max_rev_num = db.scalar(
        select(func.max(DocumentRevision.revision_number)).where(
            DocumentRevision.editable_document_id == editable_doc.id
        )
    )
    next_rev_num = int(max_rev_num or 0) + 1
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
        branch_id=main_branch.id if main_branch is not None else None,
        author_id=user.id,
        change_summary=payload.change_summary.strip()[:255],
        content_sha256=digest,
        block_count=len(payload.content.blocks),
        content_ciphertext_b64=encrypted.ciphertext_b64,
        content_nonce_b64=encrypted.nonce_b64,
        content_key_id=encrypted.key_id,
        encryption_algorithm=encrypted.algorithm,
        idempotency_key=idem_key,
        metadata_json=json.dumps({"origin": "editor_save"}, sort_keys=True),
        created_at=now,
    )

    try:
        db.add(new_rev)
        db.flush()

        cas_result = db.execute(
            update(EditableDocument)
            .where(
                EditableDocument.id == editable_doc.id,
                EditableDocument.current_revision_id == payload.base_revision_id,
            )
            .values(
                current_revision_id=new_revision_id,
                current_revision_number=next_rev_num,
                updated_at=now,
            )
        )
        if cas_result.rowcount != 1:
            db.rollback()
            fresh_doc = db.get(EditableDocument, editable_document_id)
            if fresh_doc is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND, detail="Resource not found."
                )
            raise _conflict_response(
                db,
                editable_doc=fresh_doc,
                base_revision_id=payload.base_revision_id,
            )

        # Keep the default `main` branch head pointer synchronized atomically with CAS.
        if main_branch is not None:
            branch_cas = db.execute(
                update(DocumentBranch)
                .where(
                    DocumentBranch.id == main_branch.id,
                    DocumentBranch.head_revision_id == payload.base_revision_id,
                    DocumentBranch.status == "active",
                )
                .values(
                    head_revision_id=new_revision_id,
                    head_revision_number=next_rev_num,
                    updated_at=now,
                )
            )
            if branch_cas.rowcount != 1:
                db.rollback()
                fresh_doc = db.get(EditableDocument, editable_document_id)
                if fresh_doc is None:
                    raise HTTPException(
                        status_code=status.HTTP_404_NOT_FOUND, detail="Resource not found."
                    )
                raise _conflict_response(
                    db,
                    editable_doc=fresh_doc,
                    base_revision_id=payload.base_revision_id,
                )
            supersede_approved_reviews_for_branch(db, main_branch.id, new_revision_id)

        record_audit_event(
            db,
            actor_user_id=user.id,
            firm_id=editable_doc.firm_id,
            matter_id=editable_doc.matter_id,
            action="revision.created",
            target_type="document_revision",
            target_id=new_rev.id,
            outcome="succeeded",
            metadata={
                "editable_document_id": editable_doc.id,
                "revision_number": next_rev_num,
                "parent_revision_id": payload.base_revision_id,
            },
        )
        new_sync_seq = bump_sync_seq(db, editable_doc.id)
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        if idem_key:
            existing = db.scalar(
                select(DocumentRevision).where(
                    DocumentRevision.editable_document_id == editable_document_id,
                    DocumentRevision.idempotency_key == idem_key,
                )
            )
            if existing is not None:
                if (
                    existing.parent_revision_id == payload.base_revision_id
                    and existing.content_sha256 == content_sha256
                    and (main_branch is None or existing.branch_id == main_branch.id)
                ):
                    response.status_code = status.HTTP_200_OK
                    author_names = _user_name_map(db, {existing.author_id})
                    return SaveRevisionResponse(
                        revision=_to_revision_detail(
                            storage,
                            existing,
                            current_revision_id=editable_doc.current_revision_id,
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
        fresh_doc = db.get(EditableDocument, editable_document_id)
        if fresh_doc is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Resource not found."
            ) from exc
        raise _conflict_response(
            db,
            editable_doc=fresh_doc,
            base_revision_id=payload.base_revision_id,
        ) from exc

    db.refresh(new_rev)
    db.refresh(editable_doc)
    publish_document_event(
        db,
        ServerEventEnvelope(
            type="revision_saved",
            editable_document_id=editable_doc.id,
            seq=new_sync_seq,
            branch_id=main_branch.id if main_branch is not None else None,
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
            current_revision_id=editable_doc.current_revision_id,
            author_names={user.id: user.full_name},
        ),
        replayed=False,
    )


# --- Comments (encrypted at rest, anchored to revision & optional block_id) ---


def _resolve_anchor_blocks_for_revision(
    db: Session,
    storage: EncryptedFileStorage,
    editable_doc: EditableDocument,
    rev: DocumentRevision | None,
    *,
    cache: dict[str, set[str]] | None = None,
) -> set[str]:
    """Resolve current block IDs on the branch owning `rev` (never trusting client branch IDs).

    For revisions belonging to a branch of `editable_doc`, validates against that
    branch's `head_revision_id`. Falls back to `editable_doc.current_revision_id`
    only for default/legacy revisions without a branch assignment.
    """
    head_rev_id: str | None = editable_doc.current_revision_id
    if rev is not None and rev.editable_document_id == editable_doc.id and rev.branch_id:
        branch = db.get(DocumentBranch, rev.branch_id)
        if branch is not None and branch.editable_document_id == editable_doc.id and branch.head_revision_id:
            head_rev_id = branch.head_revision_id

    if not head_rev_id:
        return set()
    if cache is not None and head_rev_id in cache:
        return cache[head_rev_id]

    head_rev = db.get(DocumentRevision, head_rev_id)
    if head_rev is None or head_rev.editable_document_id != editable_doc.id:
        if cache is not None:
            cache[head_rev_id] = set()
        return set()

    try:
        blocks = get_block_ids(decrypt_revision_content(storage, head_rev))
    except (StorageError, StorageIntegrityError, ValueError) as exc:
        logger.error(
            "Failed to decrypt or verify document revision %s (%s).",
            head_rev.id,
            type(exc).__name__,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Document content integrity check failed.",
        ) from None

    if cache is not None:
        cache[head_rev_id] = blocks
    return blocks


@router.get(
    "/editable-documents/{editable_document_id}/comments",
    response_model=list[CommentItem],
)
def list_comments(
    editable_document_id: str,
    response: Response,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    storage: EncryptedFileStorage = Depends(get_storage),
) -> list[CommentItem]:
    editable_doc, _role = _require_editable_doc_action(
        db, user, editable_document_id, MatterAction.READ
    )
    comments = db.scalars(
        select(DocumentComment)
        .where(DocumentComment.editable_document_id == editable_doc.id)
        .order_by(DocumentComment.created_at.asc())
    ).all()
    if not comments:
        response.headers["Cache-Control"] = "no-store"
        return []

    rev_ids = {c.revision_id for c in comments}
    rev_rows = db.scalars(select(DocumentRevision).where(DocumentRevision.id.in_(rev_ids))).all()
    rev_obj_map = {r.id: r for r in rev_rows}
    rev_map = {r.id: r.revision_number for r in rev_rows}
    anchor_cache: dict[str, set[str]] = {}
    author_names = _user_name_map(db, {c.author_id for c in comments})

    items: list[CommentItem] = []
    for c in comments:
        try:
            body = decrypt_comment_body(storage, c)
        except (StorageError, StorageIntegrityError, ValueError) as exc:
            logger.error("Failed to decrypt comment %s (%s).", c.id, type(exc).__name__)
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Comment integrity check failed.",
            ) from None
        anchor_blocks = (
            set()
            if c.block_id is None
            else _resolve_anchor_blocks_for_revision(
                db,
                storage,
                editable_doc,
                rev_obj_map.get(c.revision_id),
                cache=anchor_cache,
            )
        )
        items.append(
            CommentItem(
                id=c.id,
                editable_document_id=c.editable_document_id,
                revision_id=c.revision_id,
                revision_number=rev_map.get(c.revision_id),
                block_id=c.block_id,
                author_id=c.author_id,
                author_name=author_names.get(c.author_id) if c.author_id else None,
                body=body,
                status=c.status,
                resolved_by=c.resolved_by,
                resolved_at=c.resolved_at,
                anchor_present_in_current=(
                    True if c.block_id is None else c.block_id in anchor_blocks
                ),
                created_at=c.created_at,
                updated_at=c.updated_at,
            )
        )
    response.headers["Cache-Control"] = "no-store"
    return items


@router.post(
    "/editable-documents/{editable_document_id}/comments",
    response_model=CommentItem,
    status_code=status.HTTP_201_CREATED,
)
def create_comment(
    editable_document_id: str,
    payload: CommentCreateRequest,
    response: Response,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    storage: EncryptedFileStorage = Depends(get_storage),
) -> CommentItem:
    editable_doc, _role = _require_editable_doc_action(
        db, user, editable_document_id, MatterAction.COMMENT
    )
    rev = db.get(DocumentRevision, payload.revision_id)
    if not rev or rev.editable_document_id != editable_doc.id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid revision_id for this document.",
        )
    body = payload.body.strip()
    if not body:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Comment cannot be blank.")

    # Verify/decrypt the comment revision's branch head BEFORE mutating DB, committing, or publishing WS events.
    current_blocks = _resolve_anchor_blocks_for_revision(
        db, storage, editable_doc, rev
    )

    block_id = payload.block_id.strip() if payload.block_id and payload.block_id.strip() else None
    comment_id = str(uuid.uuid4())
    encrypted = storage.encrypt_scoped_text(
        body,
        aad=comment_aad(comment_id, editable_doc.id, editable_doc.matter_id, editable_doc.firm_id),
    )
    now = _utcnow()
    comment = DocumentComment(
        id=comment_id,
        editable_document_id=editable_doc.id,
        firm_id=editable_doc.firm_id,
        matter_id=editable_doc.matter_id,
        revision_id=rev.id,
        block_id=block_id,
        author_id=user.id,
        body_ciphertext_b64=encrypted.ciphertext_b64,
        body_nonce_b64=encrypted.nonce_b64,
        body_key_id=encrypted.key_id,
        encryption_algorithm=encrypted.algorithm,
        status="open",
        created_at=now,
        updated_at=now,
    )
    db.add(comment)
    record_audit_event(
        db,
        actor_user_id=user.id,
        firm_id=editable_doc.firm_id,
        matter_id=editable_doc.matter_id,
        action="comment.created",
        target_type="document_comment",
        target_id=comment.id,
        outcome="succeeded",
        metadata={"revision_id": rev.id, "block_id": block_id},
    )
    new_sync_seq = bump_sync_seq(db, editable_doc.id)
    db.commit()
    db.refresh(comment)
    publish_document_event(
        db,
        ServerEventEnvelope(
            type="comment_updated",
            editable_document_id=editable_doc.id,
            seq=new_sync_seq,
            revision_id=rev.id,
            revision_number=rev.revision_number,
            actor_user_id=user.id,
            actor_name=user.full_name,
        ),
    )

    response.headers["Cache-Control"] = "no-store"
    return CommentItem(
        id=comment.id,
        editable_document_id=comment.editable_document_id,
        revision_id=comment.revision_id,
        revision_number=rev.revision_number,
        block_id=comment.block_id,
        author_id=comment.author_id,
        author_name=user.full_name,
        body=body,
        status=comment.status,
        resolved_by=None,
        resolved_at=None,
        anchor_present_in_current=True if block_id is None else block_id in current_blocks,
        created_at=comment.created_at,
        updated_at=comment.updated_at,
    )


def _set_comment_status(
    db: Session,
    storage: EncryptedFileStorage,
    user: User,
    comment_id: str,
    new_status: str,
) -> CommentItem:
    comment = db.get(DocumentComment, comment_id)
    if not comment:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Resource not found.")
    AuthorizationService(db).require_matter_action(user, comment.matter_id, MatterAction.COMMENT)
    editable_doc = db.get(EditableDocument, comment.editable_document_id)
    rev = db.get(DocumentRevision, comment.revision_id)

    # Verify/decrypt the comment revision's branch head and comment body BEFORE mutating DB,
    # committing, or publishing WebSocket events.
    current_blocks = (
        _resolve_anchor_blocks_for_revision(db, storage, editable_doc, rev)
        if editable_doc is not None
        else set()
    )
    try:
        body = decrypt_comment_body(storage, comment)
    except (StorageError, StorageIntegrityError, ValueError) as exc:
        logger.error(
            "Failed to decrypt comment %s (%s).",
            comment.id,
            type(exc).__name__,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Comment integrity check failed.",
        ) from None

    now = _utcnow()
    comment.status = new_status
    comment.resolved_by = user.id if new_status == "resolved" else None
    comment.resolved_at = now if new_status == "resolved" else None
    comment.updated_at = now
    record_audit_event(
        db,
        actor_user_id=user.id,
        firm_id=comment.firm_id,
        matter_id=comment.matter_id,
        action=f"comment.{new_status}",
        target_type="document_comment",
        target_id=comment.id,
        outcome="succeeded",
    )
    new_sync_seq = bump_sync_seq(db, comment.editable_document_id)
    db.commit()
    db.refresh(comment)
    publish_document_event(
        db,
        ServerEventEnvelope(
            type="comment_updated",
            editable_document_id=comment.editable_document_id,
            seq=new_sync_seq,
            revision_id=comment.revision_id,
            actor_user_id=user.id,
            actor_name=user.full_name,
        ),
    )

    author_names = _user_name_map(db, {comment.author_id})
    return CommentItem(
        id=comment.id,
        editable_document_id=comment.editable_document_id,
        revision_id=comment.revision_id,
        revision_number=rev.revision_number if rev else None,
        block_id=comment.block_id,
        author_id=comment.author_id,
        author_name=author_names.get(comment.author_id) if comment.author_id else None,
        body=body,
        status=comment.status,
        resolved_by=comment.resolved_by,
        resolved_at=comment.resolved_at,
        anchor_present_in_current=(
            True if comment.block_id is None else comment.block_id in current_blocks
        ),
        created_at=comment.created_at,
        updated_at=comment.updated_at,
    )


@router.patch("/comments/{comment_id}/resolve", response_model=CommentItem)
def resolve_comment(
    comment_id: str,
    response: Response,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    storage: EncryptedFileStorage = Depends(get_storage),
) -> CommentItem:
    response.headers["Cache-Control"] = "no-store"
    return _set_comment_status(db, storage, user, comment_id, "resolved")


@router.patch("/comments/{comment_id}/reopen", response_model=CommentItem)
def reopen_comment(
    comment_id: str,
    response: Response,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    storage: EncryptedFileStorage = Depends(get_storage),
) -> CommentItem:
    response.headers["Cache-Control"] = "no-store"
    return _set_comment_status(db, storage, user, comment_id, "open")


# --- Document-Linked References ---


@router.get(
    "/editable-documents/{editable_document_id}/references",
    response_model=list[ReferenceItem],
)
def list_references(
    editable_document_id: str,
    response: Response,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    storage: EncryptedFileStorage = Depends(get_storage),
) -> list[ReferenceItem]:
    editable_doc, _role = _require_editable_doc_action(
        db, user, editable_document_id, MatterAction.READ
    )
    refs = db.scalars(
        select(DocumentReference)
        .where(DocumentReference.editable_document_id == editable_doc.id)
        .order_by(DocumentReference.created_at.asc())
    ).all()
    if not refs:
        response.headers["Cache-Control"] = "no-store"
        return []

    source_ids = {r.source_document_id for r in refs}
    source_map = {
        d.id: d for d in db.scalars(select(Document).where(Document.id.in_(source_ids))).all()
    }
    rev_ids = {r.revision_id for r in refs}
    rev_map = {
        r.id: r.revision_number
        for r in db.scalars(select(DocumentRevision).where(DocumentRevision.id.in_(rev_ids))).all()
    }
    user_names = _user_name_map(db, {r.created_by for r in refs})

    items: list[ReferenceItem] = []
    for ref in refs:
        src = source_map.get(ref.source_document_id)
        if src is None:
            continue
        try:
            note = decrypt_reference_note(storage, ref)
        except (StorageError, StorageIntegrityError) as exc:
            logger.error("Failed to decrypt reference note %s.", ref.id)
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Reference integrity check failed.",
            ) from exc
        items.append(
            ReferenceItem(
                id=ref.id,
                editable_document_id=ref.editable_document_id,
                revision_id=ref.revision_id,
                revision_number=rev_map.get(ref.revision_id),
                block_id=ref.block_id,
                source_document_id=src.id,
                source_display_name=src.display_name,
                source_file_type=src.detected_file_type,
                source_status=src.status,
                source_id=src.source_id,
                source_revision=src.source_revision,
                source_location=ref.source_location,
                note=note,
                created_by=ref.created_by,
                created_by_name=user_names.get(ref.created_by) if ref.created_by else None,
                created_at=ref.created_at,
            )
        )
    response.headers["Cache-Control"] = "no-store"
    return items


@router.post(
    "/editable-documents/{editable_document_id}/references",
    response_model=ReferenceItem,
    status_code=status.HTTP_201_CREATED,
)
def create_reference(
    editable_document_id: str,
    payload: ReferenceCreateRequest,
    response: Response,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    storage: EncryptedFileStorage = Depends(get_storage),
) -> ReferenceItem:
    editable_doc, _role = _require_editable_doc_action(
        db, user, editable_document_id, MatterAction.EDIT
    )
    rev = db.get(DocumentRevision, payload.revision_id)
    if not rev or rev.editable_document_id != editable_doc.id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid revision_id for this document.",
        )

    source_doc = db.get(Document, payload.source_document_id)
    if not source_doc or source_doc.matter_id != editable_doc.matter_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Resource not found.")

    ref_id = str(uuid.uuid4())
    note_text = payload.note.strip() if payload.note and payload.note.strip() else None
    note_ct = None
    note_nonce = None
    note_key_id = None
    if note_text is not None:
        enc = storage.encrypt_scoped_text(
            note_text,
            aad=reference_aad(ref_id, editable_doc.id, editable_doc.matter_id, editable_doc.firm_id),
        )
        note_ct = enc.ciphertext_b64
        note_nonce = enc.nonce_b64
        note_key_id = enc.key_id

    ref = DocumentReference(
        id=ref_id,
        editable_document_id=editable_doc.id,
        firm_id=editable_doc.firm_id,
        matter_id=editable_doc.matter_id,
        revision_id=rev.id,
        block_id=payload.block_id.strip() if payload.block_id and payload.block_id.strip() else None,
        source_document_id=source_doc.id,
        source_location=payload.source_location.strip()[:255],
        note_ciphertext_b64=note_ct,
        note_nonce_b64=note_nonce,
        note_key_id=note_key_id,
        encryption_algorithm="AES-256-GCM",
        created_by=user.id,
        created_at=_utcnow(),
    )
    db.add(ref)
    record_audit_event(
        db,
        actor_user_id=user.id,
        firm_id=editable_doc.firm_id,
        matter_id=editable_doc.matter_id,
        action="reference.created",
        target_type="document_reference",
        target_id=ref.id,
        outcome="succeeded",
        metadata={"source_document_id": source_doc.id, "revision_id": rev.id},
    )
    new_sync_seq = bump_sync_seq(db, editable_doc.id)
    db.commit()
    db.refresh(ref)
    publish_document_event(
        db,
        ServerEventEnvelope(
            type="reference_updated",
            editable_document_id=editable_doc.id,
            seq=new_sync_seq,
            revision_id=rev.id,
            revision_number=rev.revision_number,
            actor_user_id=user.id,
            actor_name=user.full_name,
        ),
    )

    response.headers["Cache-Control"] = "no-store"
    return ReferenceItem(
        id=ref.id,
        editable_document_id=ref.editable_document_id,
        revision_id=ref.revision_id,
        revision_number=rev.revision_number,
        block_id=ref.block_id,
        source_document_id=source_doc.id,
        source_display_name=source_doc.display_name,
        source_file_type=source_doc.detected_file_type,
        source_status=source_doc.status,
        source_id=source_doc.source_id,
        source_revision=source_doc.source_revision,
        source_location=ref.source_location,
        note=note_text,
        created_by=ref.created_by,
        created_by_name=user.full_name,
        created_at=ref.created_at,
    )


@router.delete("/references/{reference_id}", status_code=status.HTTP_200_OK)
def delete_reference(
    reference_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, str]:
    ref = db.get(DocumentReference, reference_id)
    if not ref:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Resource not found.")
    AuthorizationService(db).require_matter_action(user, ref.matter_id, MatterAction.EDIT)
    ref_doc_id = ref.editable_document_id
    ref_rev_id = ref.revision_id
    db.delete(ref)
    record_audit_event(
        db,
        actor_user_id=user.id,
        firm_id=ref.firm_id,
        matter_id=ref.matter_id,
        action="reference.deleted",
        target_type="document_reference",
        target_id=ref.id,
        outcome="succeeded",
    )
    new_sync_seq = bump_sync_seq(db, ref_doc_id)
    db.commit()
    publish_document_event(
        db,
        ServerEventEnvelope(
            type="reference_updated",
            editable_document_id=ref_doc_id,
            seq=new_sync_seq,
            revision_id=ref_rev_id,
            actor_user_id=user.id,
            actor_name=user.full_name,
        ),
    )
    return {"status": "deleted", "reference_id": reference_id}
