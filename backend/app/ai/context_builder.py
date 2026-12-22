"""Server-side authorized AI context builder.

Security guarantees:
- Only builds context from live DB records verified against `(firm_id, matter_id)`.
- Cross-firm or cross-matter document, revision, branch, or instruction IDs fail
  with `404 Resource not found.` (zero existence leakage).
- Decrypted legal text stays strictly in memory for the single request.
- Never includes credentials, tokens, audit logs, or unrelated matters.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import logging
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai.crypto import (
    ai_instruction_body_aad,
    ai_instruction_title_aad,
    sha256_text,
)
from app.models.ai import AICaseInstruction
from app.models.branching import DocumentBranch
from app.models.document import Document
from app.models.editor import DocumentRevision, EditableDocument
from app.observability.metrics import get_metrics
from app.schemas.editor import DocumentBlockSchema, StructuredContentSchema
from app.services.editor import decrypt_revision_content
from app.services.storage import EncryptedFileStorage, StorageError, StorageIntegrityError

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SourceDocumentContext:
    document_id: str
    display_name: str
    source_id: str | None
    source_revision: int | None
    replaces_source_revision: int | None
    status: str  # active | staged_replacement | archived
    detected_file_type: str
    sha256_checksum: str
    text: str
    superseded: bool = False


@dataclass(frozen=True)
class CaseInstructionContext:
    id: str
    title: str
    body: str
    version: int
    content_sha256: str
    source_document_id: str | None
    source_revision: int | None


@dataclass(frozen=True)
class BuiltAIContext:
    firm_id: str
    matter_id: str
    user_id: str
    authorized_role: str
    editable_document_id: str
    document_title: str
    branch_id: str
    branch_name: str
    base_revision_id: str
    base_revision_number: int
    base_content_sha256: str
    blocks: list[DocumentBlockSchema]
    selected_block_ids: list[str]
    selected_blocks: list[DocumentBlockSchema]
    selected_text_sha256: str | None
    surrounding_blocks: list[DocumentBlockSchema]
    source_documents: list[SourceDocumentContext] = field(default_factory=list)
    case_instructions: list[CaseInstructionContext] = field(default_factory=list)
    comparison_label: str | None = None
    comparison_revision_id: str | None = None
    comparison_source_document_id: str | None = None
    comparison_blocks: list[DocumentBlockSchema] = field(default_factory=list)
    user_instruction: str | None = None

    @property
    def instruction_snapshot(self) -> list[dict[str, Any]]:
        return [
            {
                "id": ins.id,
                "version": ins.version,
                "content_sha256": ins.content_sha256,
            }
            for ins in sorted(self.case_instructions, key=lambda i: i.id)
        ]

    @property
    def instruction_snapshot_sha256(self) -> str:
        canonical = json.dumps(
            self.instruction_snapshot,
            sort_keys=True,
            separators=(",", ":"),
        )
        return sha256_text(canonical)

    @property
    def source_snapshot(self) -> list[dict[str, Any]]:
        return [
            {
                "document_id": src.document_id,
                "source_id": src.source_id,
                "source_revision": src.source_revision,
                "status": src.status,
                "sha256_checksum": src.sha256_checksum,
                "superseded": src.superseded,
            }
            for src in sorted(self.source_documents, key=lambda s: s.document_id)
        ]

    def allowed_source_ids(self) -> set[str]:
        ids: set[str] = set()
        for src in self.source_documents:
            ids.add(src.document_id)
            if src.source_id:
                ids.add(src.source_id)
        for ins in self.case_instructions:
            ids.add(ins.id)
        for blk in self.blocks:
            ids.add(blk.block_id)
        for blk in self.comparison_blocks:
            ids.add(blk.block_id)
        return ids


def selected_text_digest(blocks: list[DocumentBlockSchema]) -> str | None:
    if not blocks:
        return None
    canonical = json.dumps(
        [{"block_id": b.block_id, "text": b.text} for b in blocks],
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return sha256_text(canonical)


def _decrypt_source_text(storage: EncryptedFileStorage, doc: Document) -> str:
    if (
        not doc.extracted_text_ciphertext_b64
        or not doc.extracted_text_nonce_b64
    ):
        return ""
    try:
        return storage.decrypt_text(
            doc.extracted_text_ciphertext_b64,
            nonce_b64=doc.extracted_text_nonce_b64,
            document_id=doc.id,
            matter_id=doc.matter_id,
            firm_id=doc.firm_id,
            key_id=doc.extracted_text_key_id,
        )
    except (StorageError, StorageIntegrityError):
        return ""


def compute_superseded_flags(docs: list[Document]) -> set[str]:
    """Return document IDs that have a newer revision for the same logical source_id."""
    max_rev_by_source: dict[str, int] = {}
    for d in docs:
        if d.source_id and d.source_revision is not None:
            current_max = max_rev_by_source.get(d.source_id, 0)
            if d.source_revision > current_max:
                max_rev_by_source[d.source_id] = d.source_revision
    superseded: set[str] = set()
    for d in docs:
        if d.source_id and d.source_revision is not None:
            if d.source_revision < max_rev_by_source.get(d.source_id, d.source_revision):
                superseded.add(d.id)
    return superseded


def build_ai_context(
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
    case_instruction_ids: list[str],
    source_document_ids: list[str],
    comparison_revision_id: str | None = None,
    comparison_source_document_id: str | None = None,
    user_instruction: str | None = None,
) -> BuiltAIContext:
    """Assemble and authorize all inputs for an AI action."""
    # Strict tenant/matter binding checks.
    if (
        editable_doc.firm_id != firm_id
        or editable_doc.matter_id != matter_id
        or branch.firm_id != firm_id
        or branch.matter_id != matter_id
        or branch.editable_document_id != editable_doc.id
        or base_revision.firm_id != firm_id
        or base_revision.matter_id != matter_id
        or base_revision.editable_document_id != editable_doc.id
    ):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Resource not found.",
        )

    try:
        content: StructuredContentSchema = decrypt_revision_content(storage, base_revision)
    except (StorageError, StorageIntegrityError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Unable to read revision content.",
        ) from exc

    blocks = list(content.blocks)
    block_index = {b.block_id: idx for idx, b in enumerate(blocks)}

    unique_selected_ids = list(dict.fromkeys(bid.strip() for bid in selected_block_ids if bid.strip()))
    selected_blocks: list[DocumentBlockSchema] = []
    surrounding_ids: set[str] = set()
    for bid in unique_selected_ids:
        if bid not in block_index:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="One or more selected blocks do not exist in the specified revision.",
            )
        idx = block_index[bid]
        selected_blocks.append(blocks[idx])
        if idx > 0:
            surrounding_ids.add(blocks[idx - 1].block_id)
        if idx + 1 < len(blocks):
            surrounding_ids.add(blocks[idx + 1].block_id)

    for bid in unique_selected_ids:
        surrounding_ids.discard(bid)
    surrounding_blocks = [b for b in blocks if b.block_id in surrounding_ids]

    # Case instructions strictly scoped to (firm_id, matter_id).
    instruction_contexts: list[CaseInstructionContext] = []
    if case_instruction_ids:
        unique_ins_ids = list(dict.fromkeys(i.strip() for i in case_instruction_ids if i.strip()))
        rows = db.scalars(
            select(AICaseInstruction).where(
                AICaseInstruction.id.in_(unique_ins_ids),
                AICaseInstruction.firm_id == firm_id,
                AICaseInstruction.matter_id == matter_id,
                AICaseInstruction.status == "active",
            )
        ).all()
        if len(rows) != len(unique_ins_ids):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Resource not found.",
            )
        for row in rows:
            try:
                title = storage.decrypt_scoped_text(
                    row.title_ciphertext_b64,
                    nonce_b64=row.title_nonce_b64,
                    aad=ai_instruction_title_aad(row.id, row.matter_id, row.firm_id),
                    key_id=row.key_id,
                )
                body = storage.decrypt_scoped_text(
                    row.body_ciphertext_b64,
                    nonce_b64=row.body_nonce_b64,
                    aad=ai_instruction_body_aad(row.id, row.matter_id, row.firm_id),
                    key_id=row.key_id,
                )
            except (StorageError, StorageIntegrityError) as exc:
                get_metrics().inc_storage_failure()
                logger.error(
                    "Failed to decrypt AI case instruction %s (%s).",
                    row.id,
                    type(exc).__name__,
                )
                raise HTTPException(
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    detail="AI record integrity check failed.",
                ) from None
            instruction_contexts.append(
                CaseInstructionContext(
                    id=row.id,
                    title=title,
                    body=body,
                    version=row.version,
                    content_sha256=row.content_sha256,
                    source_document_id=row.source_document_id,
                    source_revision=row.source_revision,
                )
            )

    # Source documents strictly scoped to (firm_id, matter_id).
    all_matter_docs = list(
        db.scalars(
            select(Document).where(
                Document.firm_id == firm_id,
                Document.matter_id == matter_id,
            )
        ).all()
    )
    superseded_ids = compute_superseded_flags(all_matter_docs)

    source_docs: list[Document] = []
    if source_document_ids:
        unique_src_ids = list(dict.fromkeys(s.strip() for s in source_document_ids if s.strip()))
        by_id = {d.id: d for d in all_matter_docs}
        for sid in unique_src_ids:
            doc = by_id.get(sid)
            if not doc:
                # Cross-firm/cross-matter or unknown source ID -> non-leaking 404.
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Resource not found.",
                )
            source_docs.append(doc)
    elif action in {"summarize_document", "identify_issues"}:
        # Data minimization: do not attach full matter docs on single-block rewrite.
        source_docs = [d for d in all_matter_docs if d.status in {"active", "staged_replacement"}]

    source_contexts = [
        SourceDocumentContext(
            document_id=d.id,
            display_name=d.display_name,
            source_id=d.source_id,
            source_revision=d.source_revision,
            replaces_source_revision=d.replaces_source_revision,
            status=d.status,
            detected_file_type=d.detected_file_type,
            sha256_checksum=d.sha256_checksum,
            text=_decrypt_source_text(storage, d),
            superseded=d.id in superseded_ids,
        )
        for d in source_docs
    ]

    # Comparison target (for compare_versions).
    comparison_label: str | None = None
    comparison_blocks: list[DocumentBlockSchema] = []
    if comparison_revision_id:
        cmp_rev = db.get(DocumentRevision, comparison_revision_id)
        if (
            not cmp_rev
            or cmp_rev.firm_id != firm_id
            or cmp_rev.matter_id != matter_id
            or cmp_rev.editable_document_id != editable_doc.id
        ):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Resource not found.",
            )
        try:
            cmp_content = decrypt_revision_content(storage, cmp_rev)
        except (StorageError, StorageIntegrityError, ValueError) as exc:
            get_metrics().inc_storage_failure()
            logger.error(
                "Failed to decrypt AI comparison revision %s (%s).",
                cmp_rev.id,
                type(exc).__name__,
            )
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="AI record integrity check failed.",
            ) from None
        comparison_blocks = list(cmp_content.blocks)
        comparison_label = f"Revision {cmp_rev.revision_number}"
    elif comparison_source_document_id:
        by_id = {d.id: d for d in all_matter_docs}
        cmp_doc = by_id.get(comparison_source_document_id)
        if not cmp_doc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Resource not found.",
            )
        cmp_text = _decrypt_source_text(storage, cmp_doc)
        comparison_label = (
            f"{cmp_doc.display_name} ({cmp_doc.source_id or cmp_doc.id} rev {cmp_doc.source_revision})"
            if cmp_doc.source_revision is not None
            else cmp_doc.display_name
        )
        for i, chunk in enumerate([p.strip() for p in cmp_text.split("\n") if p.strip()], start=1):
            comparison_blocks.append(
                DocumentBlockSchema(
                    block_id=f"src_{cmp_doc.id[:8]}_{i:03d}",
                    kind="paragraph",
                    text=chunk,
                )
            )
        if cmp_doc.id not in {sc.document_id for sc in source_contexts}:
            source_contexts.append(
                SourceDocumentContext(
                    document_id=cmp_doc.id,
                    display_name=cmp_doc.display_name,
                    source_id=cmp_doc.source_id,
                    source_revision=cmp_doc.source_revision,
                    replaces_source_revision=cmp_doc.replaces_source_revision,
                    status=cmp_doc.status,
                    detected_file_type=cmp_doc.detected_file_type,
                    sha256_checksum=cmp_doc.sha256_checksum,
                    text=cmp_text,
                    superseded=cmp_doc.id in superseded_ids,
                )
            )

    return BuiltAIContext(
        firm_id=firm_id,
        matter_id=matter_id,
        user_id=user_id,
        authorized_role=authorized_role,
        editable_document_id=editable_doc.id,
        document_title=editable_doc.title,
        branch_id=branch.id,
        branch_name=branch.name,
        base_revision_id=base_revision.id,
        base_revision_number=base_revision.revision_number,
        base_content_sha256=base_revision.content_sha256,
        blocks=blocks,
        selected_block_ids=unique_selected_ids,
        selected_blocks=selected_blocks,
        selected_text_sha256=selected_text_digest(selected_blocks),
        surrounding_blocks=surrounding_blocks,
        source_documents=source_contexts,
        case_instructions=instruction_contexts,
        comparison_label=comparison_label,
        comparison_revision_id=comparison_revision_id,
        comparison_source_document_id=comparison_source_document_id,
        comparison_blocks=comparison_blocks,
        user_instruction=user_instruction,
    )
