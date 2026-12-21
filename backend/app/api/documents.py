"""Authorized document workspace routes: folders, upload, search, preview, download."""

from __future__ import annotations

import logging
import re
from urllib.parse import quote
import uuid

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile, status
from fastapi.responses import JSONResponse, Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.models.document import Document, Folder
from app.models.identity import FirmMembership, User
from app.models.matter import Matter, MatterMembership
from app.schemas.document import (
    BreadcrumbItem,
    DocumentItem,
    DocumentMoveRequest,
    DocumentRenameRequest,
    DocxPreviewResponse,
    FolderCreateRequest,
    FolderItem,
    FolderMoveRequest,
    FolderRenameRequest,
    SearchResponse,
    SearchResultItem,
    WorkspaceListingResponse,
)
from app.security.audit import record_audit_event
from app.security.auth import get_current_user
from app.security.authorization import AuthorizationService, MatterAction
from app.services.extraction import extract_docx_preview_blocks, extract_text_from_bytes
from app.services.storage import (
    EncryptedFileStorage,
    StorageBusyError,
    StorageError,
    StorageIntegrityError,
    blob_mutation_lock,
)
from app.services.validation import FileValidationError, normalize_filename, validate_upload_bytes
from app.services.workspace import (
    build_breadcrumbs,
    build_safe_snippet,
    ensure_no_folder_cycle,
    normalize_folder_name,
    require_folder_in_matter,
    resolve_collision_safe_display_name,
)

logger = logging.getLogger(__name__)
router = APIRouter(tags=["documents"])


_HEADER_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]+")


def _content_disposition_header(disposition: str, filename: str) -> str:
    """Build a safe RFC 5987 Content-Disposition header without CR/LF or quote injection."""
    cleaned = _HEADER_CTRL_RE.sub("", filename).replace('"', "").replace("\\", "").strip()
    if not cleaned:
        cleaned = "document"
    ascii_fallback = cleaned.encode("ascii", errors="ignore").decode("ascii").strip() or "document"
    if ascii_fallback == cleaned:
        return f'{disposition}; filename="{ascii_fallback}"'
    encoded = quote(cleaned, safe="")
    return f"{disposition}; filename=\"{ascii_fallback}\"; filename*=UTF-8''{encoded}"


def get_storage() -> EncryptedFileStorage:
    return EncryptedFileStorage()


def _to_folder_item(folder: Folder) -> FolderItem:
    return FolderItem(
        id=folder.id,
        matter_id=folder.matter_id,
        parent_id=folder.parent_id,
        name=folder.name,
        created_at=folder.created_at,
        updated_at=folder.updated_at,
    )


def _to_document_item(doc: Document) -> DocumentItem:
    return DocumentItem(
        id=doc.id,
        matter_id=doc.matter_id,
        folder_id=doc.folder_id,
        original_filename=doc.original_filename,
        display_name=doc.display_name,
        detected_file_type=doc.detected_file_type,
        detected_mime_type=doc.detected_mime_type,
        size_bytes=doc.size_bytes,
        sha256_checksum=doc.sha256_checksum,
        status=doc.status,
        source_id=doc.source_id,
        source_revision=doc.source_revision,
        replaces_source_revision=doc.replaces_source_revision,
        extraction_status=doc.extraction_status,
        encryption_algorithm=doc.encryption_algorithm,
        created_at=doc.created_at,
        updated_at=doc.updated_at,
    )


def _require_document_action(
    db: Session,
    user: User,
    document_id: str,
    action: MatterAction,
) -> Document:
    doc = db.get(Document, document_id)
    if not doc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Resource not found.")
    AuthorizationService(db).require_matter_action(user, doc.matter_id, action)
    return doc


def _require_folder_action(
    db: Session,
    user: User,
    folder_id: str,
    action: MatterAction,
) -> Folder:
    folder = db.get(Folder, folder_id)
    if not folder:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Resource not found.")
    AuthorizationService(db).require_matter_action(user, folder.matter_id, action)
    return folder


# --- Workspace & Folders ---


@router.get("/matters/{matter_id}/workspace", response_model=WorkspaceListingResponse)
def list_matter_workspace(
    matter_id: str,
    folder_id: str | None = Query(default=None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> WorkspaceListingResponse:
    AuthorizationService(db).require_matter_action(user, matter_id, MatterAction.READ)
    current_folder = require_folder_in_matter(db, folder_id, matter_id) if folder_id else None

    subfolders = db.scalars(
        select(Folder)
        .where(Folder.matter_id == matter_id, Folder.parent_id == folder_id)
        .order_by(func.lower(Folder.name))
    ).all()
    docs = db.scalars(
        select(Document)
        .where(Document.matter_id == matter_id, Document.folder_id == folder_id)
        .order_by(Document.status.asc(), func.lower(Document.display_name))
    ).all()
    all_folders = db.scalars(
        select(Folder).where(Folder.matter_id == matter_id).order_by(func.lower(Folder.name))
    ).all()

    return WorkspaceListingResponse(
        matter_id=matter_id,
        current_folder_id=current_folder.id if current_folder else None,
        breadcrumbs=[BreadcrumbItem(**b) for b in build_breadcrumbs(db, current_folder)],
        folders=[_to_folder_item(f) for f in subfolders],
        documents=[_to_document_item(d) for d in docs],
        all_folders=[_to_folder_item(f) for f in all_folders],
    )


@router.post(
    "/matters/{matter_id}/folders",
    response_model=FolderItem,
    status_code=status.HTTP_201_CREATED,
)
def create_folder(
    matter_id: str,
    payload: FolderCreateRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> FolderItem:
    ctx = AuthorizationService(db).require_matter_action(user, matter_id, MatterAction.UPLOAD)
    name = normalize_folder_name(payload.name)
    if payload.parent_id is not None:
        require_folder_in_matter(db, payload.parent_id, matter_id)

    folder = Folder(
        id=str(uuid.uuid4()),
        firm_id=ctx.matter.firm_id,
        matter_id=matter_id,
        parent_id=payload.parent_id,
        name=name,
        created_by=user.id,
    )
    db.add(folder)
    record_audit_event(
        db,
        actor_user_id=user.id,
        firm_id=ctx.matter.firm_id,
        matter_id=matter_id,
        action="folder.created",
        target_type="folder",
        target_id=folder.id,
        outcome="succeeded",
    )
    db.commit()
    db.refresh(folder)
    return _to_folder_item(folder)


@router.patch("/folders/{folder_id}/rename", response_model=FolderItem)
def rename_folder(
    folder_id: str,
    payload: FolderRenameRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> FolderItem:
    folder = _require_folder_action(db, user, folder_id, MatterAction.UPLOAD)
    folder.name = normalize_folder_name(payload.name)
    record_audit_event(
        db,
        actor_user_id=user.id,
        firm_id=folder.firm_id,
        matter_id=folder.matter_id,
        action="folder.renamed",
        target_type="folder",
        target_id=folder.id,
        outcome="succeeded",
    )
    db.commit()
    db.refresh(folder)
    return _to_folder_item(folder)


@router.patch("/folders/{folder_id}/move", response_model=FolderItem)
def move_folder(
    folder_id: str,
    payload: FolderMoveRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> FolderItem:
    folder = _require_folder_action(db, user, folder_id, MatterAction.UPLOAD)
    if payload.target_parent_id is not None:
        require_folder_in_matter(db, payload.target_parent_id, folder.matter_id)
        ensure_no_folder_cycle(db, folder.id, payload.target_parent_id)
    folder.parent_id = payload.target_parent_id
    record_audit_event(
        db,
        actor_user_id=user.id,
        firm_id=folder.firm_id,
        matter_id=folder.matter_id,
        action="folder.moved",
        target_type="folder",
        target_id=folder.id,
        outcome="succeeded",
    )
    db.commit()
    db.refresh(folder)
    return _to_folder_item(folder)


@router.delete("/folders/{folder_id}", status_code=status.HTTP_200_OK)
def delete_folder(
    folder_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, str]:
    folder = _require_folder_action(db, user, folder_id, MatterAction.UPLOAD)
    child_folder = db.scalar(select(Folder.id).where(Folder.parent_id == folder.id))
    child_doc = db.scalar(select(Document.id).where(Document.folder_id == folder.id))
    if child_folder or child_doc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Cannot delete a non-empty folder.",
        )
    db.delete(folder)
    record_audit_event(
        db,
        actor_user_id=user.id,
        firm_id=folder.firm_id,
        matter_id=folder.matter_id,
        action="folder.deleted",
        target_type="folder",
        target_id=folder.id,
        outcome="succeeded",
    )
    db.commit()
    return {"status": "deleted", "folder_id": folder.id}


# --- Document Upload & Metadata ---


@router.post(
    "/matters/{matter_id}/documents",
    response_model=DocumentItem,
    status_code=status.HTTP_201_CREATED,
)
async def upload_document(
    matter_id: str,
    file: UploadFile = File(...),
    folder_id: str | None = Form(default=None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    storage: EncryptedFileStorage = Depends(get_storage),
) -> DocumentItem:
    settings = get_settings()
    ctx = AuthorizationService(db).require_matter_action(user, matter_id, MatterAction.UPLOAD)
    if folder_id:
        require_folder_in_matter(db, folder_id, matter_id)

    raw_bytes = await file.read(settings.max_upload_bytes + 1)
    try:
        validated = validate_upload_bytes(
            raw_bytes,
            filename=file.filename,
            max_upload_bytes=settings.max_upload_bytes,
        )
    except FileValidationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    display_name = resolve_collision_safe_display_name(
        db,
        matter_id=matter_id,
        folder_id=folder_id,
        desired_name=validated.normalized_filename,
    )
    extraction = extract_text_from_bytes(raw_bytes, validated.detected_file_type)
    doc_id = str(uuid.uuid4())

    stored = None
    commit_attempted = False
    committed = False

    def _safe_cleanup_uncommitted_blob() -> None:
        if stored is None or committed:
            return
        if commit_attempted:
            try:
                existing = db.get(Document, doc_id)
            except Exception:
                # Commit outcome is ambiguous — keep the blob rather than risking data loss.
                logger.warning(
                    "Skipping blob cleanup after ambiguous commit outcome for document_id=%s",
                    doc_id,
                )
                return
            if existing is not None:
                logger.warning(
                    "Skipping blob cleanup because committed row exists for document_id=%s",
                    doc_id,
                )
                return
        try:
            storage.delete(stored.storage_key)
        except Exception:
            # Never mask the original upload exception.
            logger.warning(
                "Unable to delete uncommitted blob for document_id=%s",
                doc_id,
            )

    try:
        if storage.backend == "database":
            try:
                stored = storage.put_bytes(
                    raw_bytes,
                    document_id=doc_id,
                    matter_id=matter_id,
                    firm_id=ctx.matter.firm_id,
                    db=db,
                )
                enc_text = (
                    storage.encrypt_text(
                        extraction.text,
                        document_id=doc_id,
                        matter_id=matter_id,
                        firm_id=ctx.matter.firm_id,
                    )
                    if extraction.status == "indexed" and extraction.text
                    else None
                )
                doc = Document(
                    id=doc_id,
                    firm_id=ctx.matter.firm_id,
                    matter_id=matter_id,
                    folder_id=folder_id,
                    original_filename=validated.normalized_filename,
                    display_name=display_name,
                    storage_key=stored.storage_key,
                    declared_mime_type=file.content_type,
                    detected_mime_type=validated.detected_mime_type,
                    detected_file_type=validated.detected_file_type,
                    size_bytes=stored.size_bytes,
                    sha256_checksum=stored.sha256_checksum,
                    encryption_algorithm=stored.algorithm,
                    encryption_key_id=stored.key_id,
                    encryption_nonce_b64=stored.nonce_b64,
                    status="active",
                    extraction_status=extraction.status,
                    extracted_text_ciphertext_b64=enc_text.ciphertext_b64 if enc_text else None,
                    extracted_text_nonce_b64=enc_text.nonce_b64 if enc_text else None,
                    extracted_text_key_id=enc_text.key_id if enc_text else None,
                    extraction_error=extraction.error_code,
                    uploaded_by=user.id,
                )
                db.add(doc)
                db.flush()
                storage.attach_document(stored.storage_key, doc.id, db)
                record_audit_event(
                    db,
                    actor_user_id=user.id,
                    firm_id=ctx.matter.firm_id,
                    matter_id=matter_id,
                    action="document.uploaded",
                    target_type="document",
                    target_id=doc.id,
                    outcome="succeeded",
                    metadata={
                        "file_type": doc.detected_file_type,
                        "size_bytes": doc.size_bytes,
                    },
                )
                commit_attempted = True
                db.commit()
                committed = True
                db.refresh(doc)
            except Exception:
                if not committed:
                    try:
                        db.rollback()
                    except Exception:
                        pass
                raise
        else:
            with blob_mutation_lock(storage.root_dir, exclusive=False):
                try:
                    stored = storage.put_bytes(
                        raw_bytes,
                        document_id=doc_id,
                        matter_id=matter_id,
                        firm_id=ctx.matter.firm_id,
                    )
                    enc_text = (
                        storage.encrypt_text(
                            extraction.text,
                            document_id=doc_id,
                            matter_id=matter_id,
                            firm_id=ctx.matter.firm_id,
                        )
                        if extraction.status == "indexed" and extraction.text
                        else None
                    )
                    doc = Document(
                        id=doc_id,
                        firm_id=ctx.matter.firm_id,
                        matter_id=matter_id,
                        folder_id=folder_id,
                        original_filename=validated.normalized_filename,
                        display_name=display_name,
                        storage_key=stored.storage_key,
                        declared_mime_type=file.content_type,
                        detected_mime_type=validated.detected_mime_type,
                        detected_file_type=validated.detected_file_type,
                        size_bytes=stored.size_bytes,
                        sha256_checksum=stored.sha256_checksum,
                        encryption_algorithm=stored.algorithm,
                        encryption_key_id=stored.key_id,
                        encryption_nonce_b64=stored.nonce_b64,
                        status="active",
                        extraction_status=extraction.status,
                        extracted_text_ciphertext_b64=enc_text.ciphertext_b64 if enc_text else None,
                        extracted_text_nonce_b64=enc_text.nonce_b64 if enc_text else None,
                        extracted_text_key_id=enc_text.key_id if enc_text else None,
                        extraction_error=extraction.error_code,
                        uploaded_by=user.id,
                    )
                    db.add(doc)
                    record_audit_event(
                        db,
                        actor_user_id=user.id,
                        firm_id=ctx.matter.firm_id,
                        matter_id=matter_id,
                        action="document.uploaded",
                        target_type="document",
                        target_id=doc.id,
                        outcome="succeeded",
                        metadata={
                            "file_type": doc.detected_file_type,
                            "size_bytes": doc.size_bytes,
                        },
                    )
                    commit_attempted = True
                    db.commit()
                    committed = True
                    db.refresh(doc)
                except Exception:
                    if not committed:
                        try:
                            db.rollback()
                        except Exception:
                            pass
                    _safe_cleanup_uncommitted_blob()
                    raise
    except StorageBusyError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Storage is temporarily quiesced for backup. Please retry.",
        ) from exc
    except StorageError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Unable to persist encrypted document.",
        ) from exc

    return _to_document_item(doc)


@router.get("/documents/{document_id}", response_model=DocumentItem)
def get_document_metadata(
    document_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> DocumentItem:
    doc = _require_document_action(db, user, document_id, MatterAction.READ)
    return _to_document_item(doc)


@router.patch("/documents/{document_id}/rename", response_model=DocumentItem)
def rename_document(
    document_id: str,
    payload: DocumentRenameRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> DocumentItem:
    doc = _require_document_action(db, user, document_id, MatterAction.UPLOAD)
    try:
        doc.display_name = normalize_filename(payload.display_name)
    except FileValidationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    record_audit_event(
        db,
        actor_user_id=user.id,
        firm_id=doc.firm_id,
        matter_id=doc.matter_id,
        action="document.renamed",
        target_type="document",
        target_id=doc.id,
        outcome="succeeded",
    )
    db.commit()
    db.refresh(doc)
    return _to_document_item(doc)


@router.patch("/documents/{document_id}/move", response_model=DocumentItem)
def move_document(
    document_id: str,
    payload: DocumentMoveRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> DocumentItem:
    doc = _require_document_action(db, user, document_id, MatterAction.UPLOAD)
    if payload.target_folder_id is not None:
        require_folder_in_matter(db, payload.target_folder_id, doc.matter_id)
    doc.folder_id = payload.target_folder_id
    record_audit_event(
        db,
        actor_user_id=user.id,
        firm_id=doc.firm_id,
        matter_id=doc.matter_id,
        action="document.moved",
        target_type="document",
        target_id=doc.id,
        outcome="succeeded",
    )
    db.commit()
    db.refresh(doc)
    return _to_document_item(doc)


# --- Authorized Preview & Download ---


@router.get("/documents/{document_id}/preview")
def preview_document(
    document_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    storage: EncryptedFileStorage = Depends(get_storage),
) -> Response:
    doc = _require_document_action(db, user, document_id, MatterAction.READ)
    try:
        plaintext = storage.get_bytes(
            doc.storage_key,
            nonce_b64=doc.encryption_nonce_b64,
            document_id=doc.id,
            matter_id=doc.matter_id,
            firm_id=doc.firm_id,
            expected_sha256=doc.sha256_checksum,
            key_id=doc.encryption_key_id,
            db=db,
        )
    except (StorageIntegrityError, StorageError) as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Document content is currently unavailable.",
        ) from exc

    record_audit_event(
        db,
        actor_user_id=user.id,
        firm_id=doc.firm_id,
        matter_id=doc.matter_id,
        action="document.previewed",
        target_type="document",
        target_id=doc.id,
        outcome="succeeded",
        metadata={"file_type": doc.detected_file_type},
    )
    db.commit()

    disposition = _content_disposition_header("inline", doc.display_name)
    if doc.detected_file_type == "pdf":
        return Response(
            content=plaintext,
            media_type="application/pdf",
            headers={
                "Content-Disposition": disposition,
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "no-store",
            },
        )

    blocks = extract_docx_preview_blocks(plaintext)
    payload = DocxPreviewResponse(
        document_id=doc.id,
        display_name=doc.display_name,
        detected_file_type=doc.detected_file_type,
        blocks=blocks,
    )
    return JSONResponse(
        content=payload.model_dump(),
        headers={
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        },
    )


@router.get("/documents/{document_id}/download")
def download_document(
    document_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    storage: EncryptedFileStorage = Depends(get_storage),
) -> Response:
    doc = _require_document_action(db, user, document_id, MatterAction.DOWNLOAD)
    try:
        plaintext = storage.get_bytes(
            doc.storage_key,
            nonce_b64=doc.encryption_nonce_b64,
            document_id=doc.id,
            matter_id=doc.matter_id,
            firm_id=doc.firm_id,
            expected_sha256=doc.sha256_checksum,
            key_id=doc.encryption_key_id,
            db=db,
        )
    except (StorageIntegrityError, StorageError) as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Document content is currently unavailable.",
        ) from exc

    record_audit_event(
        db,
        actor_user_id=user.id,
        firm_id=doc.firm_id,
        matter_id=doc.matter_id,
        action="document.downloaded",
        target_type="document",
        target_id=doc.id,
        outcome="succeeded",
    )
    db.commit()

    disposition = _content_disposition_header("attachment", doc.display_name)
    return Response(
        content=plaintext,
        media_type=doc.detected_mime_type,
        headers={
            "Content-Disposition": disposition,
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        },
    )


# --- Authorized Server-Side Search ---


MAX_SEARCH_DOCUMENTS_SCANNED = 500
MAX_SEARCH_RESULTS = 100


def _execute_authorized_search(
    db: Session,
    storage: EncryptedFileStorage,
    *,
    authorized_matter_ids: list[str],
    query: str,
) -> SearchResponse:
    """Search strictly within authorized matters, decrypting extracted text in memory only."""
    q = query.strip()
    if not authorized_matter_ids or not q:
        return SearchResponse(query=q, results=[], unindexed_count=0, truncated=False)

    # Fetch ONLY documents inside matters the caller is currently authorized to access,
    # capped to MAX_SEARCH_DOCUMENTS_SCANNED + 1 so truncation is detected explicitly.
    stmt = (
        select(Document, Matter.name)
        .join(Matter, Matter.id == Document.matter_id)
        .where(Document.matter_id.in_(authorized_matter_ids))
        .order_by(Matter.name, func.lower(Document.display_name))
        .limit(MAX_SEARCH_DOCUMENTS_SCANNED + 1)
    )

    rows = db.execute(stmt).all()
    truncated = len(rows) > MAX_SEARCH_DOCUMENTS_SCANNED
    if truncated:
        rows = rows[:MAX_SEARCH_DOCUMENTS_SCANNED]

    unindexed_count = 0
    results: list[SearchResultItem] = []
    q_lower = q.lower()

    for doc, matter_name in rows:
        if len(results) >= MAX_SEARCH_RESULTS:
            truncated = True
            break

        in_name = q_lower in doc.display_name.lower() or q_lower in doc.original_filename.lower()
        in_content = False
        snippet: str | None = None

        if doc.extraction_status != "indexed":
            unindexed_count += 1
        elif doc.extracted_text_ciphertext_b64 and doc.extracted_text_nonce_b64:
            try:
                plaintext = storage.decrypt_text(
                    doc.extracted_text_ciphertext_b64,
                    nonce_b64=doc.extracted_text_nonce_b64,
                    document_id=doc.id,
                    matter_id=doc.matter_id,
                    firm_id=doc.firm_id,
                    key_id=doc.extracted_text_key_id,
                )
            except (StorageIntegrityError, StorageError):
                # Never leak plaintext, keys, or ciphertext; log only non-sensitive ID.
                logger.warning(
                    "Unable to decrypt extracted text index for document_id=%s",
                    doc.id,
                )
                unindexed_count += 1
            else:
                if q_lower in plaintext.lower():
                    in_content = True
                    snippet = build_safe_snippet(plaintext, q)

        if not in_name and not in_content:
            continue

        match_in = "both" if (in_name and in_content) else ("content" if in_content else "filename")
        results.append(
            SearchResultItem(
                document_id=doc.id,
                matter_id=doc.matter_id,
                matter_name=matter_name,
                folder_id=doc.folder_id,
                display_name=doc.display_name,
                detected_file_type=doc.detected_file_type,
                status=doc.status,
                source_id=doc.source_id,
                source_revision=doc.source_revision,
                extraction_status=doc.extraction_status,
                match_in=match_in,
                snippet=snippet,
            )
        )
    return SearchResponse(
        query=q,
        results=results,
        unindexed_count=unindexed_count,
        truncated=truncated,
    )


@router.get("/matters/{matter_id}/search", response_model=SearchResponse)
def search_matter_documents(
    matter_id: str,
    response: Response,
    q: str = Query(min_length=1, max_length=200),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    storage: EncryptedFileStorage = Depends(get_storage),
) -> SearchResponse:
    AuthorizationService(db).require_matter_action(user, matter_id, MatterAction.SEARCH)
    response.headers["Cache-Control"] = "no-store"
    return _execute_authorized_search(db, storage, authorized_matter_ids=[matter_id], query=q)


@router.get("/search", response_model=SearchResponse)
def search_authorized_documents(
    response: Response,
    q: str = Query(min_length=1, max_length=200),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    storage: EncryptedFileStorage = Depends(get_storage),
) -> SearchResponse:
    response.headers["Cache-Control"] = "no-store"
    # Filter strictly by active firm AND active matter memberships BEFORE matching or decrypting.
    matter_ids = list(
        db.scalars(
            select(Matter.id)
            .join(
                FirmMembership,
                (FirmMembership.firm_id == Matter.firm_id)
                & (FirmMembership.user_id == user.id)
                & (FirmMembership.status == "active"),
            )
            .join(
                MatterMembership,
                (MatterMembership.matter_id == Matter.id)
                & (MatterMembership.user_id == user.id)
                & (MatterMembership.status == "active"),
            )
        ).all()
    )
    return _execute_authorized_search(db, storage, authorized_matter_ids=matter_ids, query=q)
