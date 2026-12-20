"""Core helpers for structured content canonicalization, encryption, and source import."""

from __future__ import annotations

import hashlib
import json
import uuid
from typing import Any

from app.models.document import Document
from app.models.editor import DocumentComment, DocumentReference, DocumentRevision, EditableDocument
from app.schemas.editor import DocumentBlockSchema, StructuredContentSchema, TextRunSchema
from app.services.extraction import extract_docx_preview_blocks, extract_text_from_bytes
from app.services.storage import EncryptedFileStorage


def revision_aad(
    revision_id: str,
    editable_document_id: str,
    matter_id: str,
    firm_id: str,
) -> str:
    return f"document_revision:{revision_id}:{editable_document_id}:{matter_id}:{firm_id}"


def comment_aad(
    comment_id: str,
    editable_document_id: str,
    matter_id: str,
    firm_id: str,
) -> str:
    return f"document_comment:{comment_id}:{editable_document_id}:{matter_id}:{firm_id}"


def reference_aad(
    reference_id: str,
    editable_document_id: str,
    matter_id: str,
    firm_id: str,
) -> str:
    return f"document_reference:{reference_id}:{editable_document_id}:{matter_id}:{firm_id}"


def review_comment_aad(
    comment_id: str,
    review_request_id: str,
    editable_document_id: str,
    matter_id: str,
    firm_id: str,
) -> str:
    return (
        f"review_comment:{comment_id}:{review_request_id}:"
        f"{editable_document_id}:{matter_id}:{firm_id}"
    )


def review_approval_note_aad(
    approval_id: str,
    review_request_id: str,
    editable_document_id: str,
    matter_id: str,
    firm_id: str,
) -> str:
    return (
        f"review_approval_note:{approval_id}:{review_request_id}:"
        f"{editable_document_id}:{matter_id}:{firm_id}"
    )


def merge_resolution_aad(
    merge_record_id: str,
    editable_document_id: str,
    matter_id: str,
    firm_id: str,
) -> str:
    return f"merge_resolution:{merge_record_id}:{editable_document_id}:{matter_id}:{firm_id}"


def canonical_content_json(content: StructuredContentSchema) -> str:
    """Serialize structured blocks deterministically (preserving UTF-8 / Hindi verbatim)."""
    payload = content.model_dump(exclude_none=True)
    return json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def compute_content_sha256(canonical_json: str) -> str:
    return hashlib.sha256(canonical_json.encode("utf-8")).hexdigest()


def make_block_id(index: int) -> str:
    return f"blk_{index:03d}_{uuid.uuid4().hex[:8]}"


def build_default_blank_content(title: str) -> StructuredContentSchema:
    return StructuredContentSchema(
        blocks=[
            DocumentBlockSchema(block_id=make_block_id(1), kind="heading", level=1, text=title),
            DocumentBlockSchema(block_id=make_block_id(2), kind="paragraph", text=""),
        ]
    )


def convert_source_bytes_to_structured_content(
    doc: Document,
    plaintext_bytes: bytes,
) -> StructuredContentSchema:
    """Convert an immutable source DOCX/PDF into editable structured blocks."""
    blocks: list[DocumentBlockSchema] = []
    idx = 1

    if doc.detected_file_type == "docx":
        raw_blocks = extract_docx_preview_blocks(plaintext_bytes)
        for item in raw_blocks:
            kind = item.get("kind")
            if kind == "table":
                rows = item.get("rows") or []
                table_lines = [" | ".join(cell for cell in row if cell) for row in rows]
                text = "\n".join(line for line in table_lines if line)
                if text:
                    blocks.append(
                        DocumentBlockSchema(
                            block_id=make_block_id(idx),
                            kind="paragraph",
                            text=text,
                        )
                    )
                    idx += 1
                continue

            if kind not in {"heading", "paragraph", "bullet_item", "numbered_item"}:
                kind = "paragraph"
            raw_runs = item.get("runs") or []
            runs = [
                TextRunSchema(
                    text=r.get("text", ""),
                    bold=bool(r.get("bold", False)),
                    italic=bool(r.get("italic", False)),
                )
                for r in raw_runs
                if r.get("text")
            ] or None
            blocks.append(
                DocumentBlockSchema(
                    block_id=make_block_id(idx),
                    kind=kind,
                    level=item.get("level"),
                    text=item.get("text", ""),
                    runs=runs,
                )
            )
            idx += 1
    else:
        extraction = extract_text_from_bytes(plaintext_bytes, doc.detected_file_type)
        paragraphs = [p.strip() for p in extraction.text.split("\n\n") if p.strip()]
        for para in paragraphs:
            blocks.append(
                DocumentBlockSchema(
                    block_id=make_block_id(idx),
                    kind="paragraph",
                    text=para,
                )
            )
            idx += 1

    if not blocks:
        blocks.append(
            DocumentBlockSchema(
                block_id=make_block_id(1),
                kind="heading",
                level=1,
                text=doc.display_name,
            )
        )
        blocks.append(
            DocumentBlockSchema(
                block_id=make_block_id(2),
                kind="paragraph",
                text="",
            )
        )

    return StructuredContentSchema(blocks=blocks)


def encrypt_revision_content(
    storage: EncryptedFileStorage,
    *,
    revision_id: str,
    editable_document_id: str,
    matter_id: str,
    firm_id: str,
    content: StructuredContentSchema,
) -> tuple[str, str, Any]:
    canonical = canonical_content_json(content)
    digest = compute_content_sha256(canonical)
    encrypted = storage.encrypt_scoped_text(
        canonical,
        aad=revision_aad(revision_id, editable_document_id, matter_id, firm_id),
    )
    return canonical, digest, encrypted


def decrypt_revision_content(
    storage: EncryptedFileStorage,
    revision: DocumentRevision,
) -> StructuredContentSchema:
    plaintext = storage.decrypt_scoped_text(
        revision.content_ciphertext_b64,
        nonce_b64=revision.content_nonce_b64,
        aad=revision_aad(
            revision.id,
            revision.editable_document_id,
            revision.matter_id,
            revision.firm_id,
        ),
        key_id=revision.content_key_id,
    )
    actual_sha = compute_content_sha256(plaintext)
    if actual_sha != revision.content_sha256:
        raise ValueError("Revision content checksum verification failed.")
    return StructuredContentSchema.model_validate_json(plaintext)


def decrypt_comment_body(storage: EncryptedFileStorage, comment: DocumentComment) -> str:
    return storage.decrypt_scoped_text(
        comment.body_ciphertext_b64,
        nonce_b64=comment.body_nonce_b64,
        aad=comment_aad(
            comment.id,
            comment.editable_document_id,
            comment.matter_id,
            comment.firm_id,
        ),
        key_id=comment.body_key_id,
    )


def decrypt_reference_note(storage: EncryptedFileStorage, ref: DocumentReference) -> str | None:
    if not ref.note_ciphertext_b64 or not ref.note_nonce_b64:
        return None
    return storage.decrypt_scoped_text(
        ref.note_ciphertext_b64,
        nonce_b64=ref.note_nonce_b64,
        aad=reference_aad(
            ref.id,
            ref.editable_document_id,
            ref.matter_id,
            ref.firm_id,
        ),
        key_id=ref.note_key_id,
    )


def safe_metadata_dict(metadata_json: str) -> dict[str, Any]:
    try:
        parsed = json.loads(metadata_json or "{}")
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def get_block_ids(content: StructuredContentSchema | None) -> set[str]:
    if content is None:
        return set()
    return {b.block_id for b in content.blocks}
