"""Pydantic schemas for Milestone 3 structured editor, revisions, comments, and references."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator


BlockKind = Literal["heading", "paragraph", "bullet_item", "numbered_item"]


class TextRunSchema(BaseModel):
    text: str = Field(max_length=50_000)
    bold: bool = False
    italic: bool = False


class DocumentBlockSchema(BaseModel):
    block_id: str = Field(min_length=1, max_length=64)
    kind: BlockKind
    level: int | None = Field(default=None, ge=1, le=6)
    text: str = Field(max_length=100_000)
    runs: list[TextRunSchema] | None = None

    @field_validator("block_id")
    @classmethod
    def validate_block_id(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("block_id must not be blank.")
        return cleaned


class StructuredContentSchema(BaseModel):
    blocks: list[DocumentBlockSchema] = Field(min_length=1, max_length=2000)

    @field_validator("blocks")
    @classmethod
    def ensure_unique_block_ids(cls, blocks: list[DocumentBlockSchema]) -> list[DocumentBlockSchema]:
        seen: set[str] = set()
        for block in blocks:
            if block.block_id in seen:
                raise ValueError(f"Duplicate block_id: {block.block_id}")
            seen.add(block.block_id)
        return blocks


class EditableDocumentCreateRequest(BaseModel):
    title: str = Field(min_length=1, max_length=255)
    source_document_id: str | None = None
    content: StructuredContentSchema | None = None
    change_summary: str = Field(default="Initial draft", max_length=255)


class ImportSourceToEditorRequest(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=255)
    change_summary: str = Field(default="Imported from source document", max_length=255)


class RevisionSummaryItem(BaseModel):
    id: str
    editable_document_id: str
    revision_number: int
    parent_revision_id: str | None
    author_id: str | None
    author_name: str | None
    change_summary: str
    content_sha256: str
    block_count: int
    encryption_algorithm: str
    is_current: bool
    metadata: dict[str, Any]
    created_at: datetime


class RevisionDetailResponse(RevisionSummaryItem):
    content: StructuredContentSchema


class SaveRevisionRequest(BaseModel):
    base_revision_id: str = Field(min_length=1, max_length=64)
    content: StructuredContentSchema
    change_summary: str = Field(default="", max_length=255)
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=128)


class SaveRevisionResponse(BaseModel):
    revision: RevisionDetailResponse
    replayed: bool = False


class EditableDocumentSummaryItem(BaseModel):
    id: str
    matter_id: str
    source_document_id: str | None
    source_display_name: str | None
    source_revision: int | None
    title: str
    status: str
    current_revision_id: str | None
    current_revision_number: int
    created_by: str | None
    created_at: datetime
    updated_at: datetime


class EditableDocumentDetailResponse(EditableDocumentSummaryItem):
    current_revision: RevisionDetailResponse | None
    permissions: dict[str, bool]


class CommentCreateRequest(BaseModel):
    revision_id: str = Field(min_length=1, max_length=64)
    block_id: str | None = Field(default=None, max_length=64)
    body: str = Field(min_length=1, max_length=10_000)


class CommentItem(BaseModel):
    id: str
    editable_document_id: str
    revision_id: str
    revision_number: int | None
    block_id: str | None
    author_id: str | None
    author_name: str | None
    body: str
    status: str  # open | resolved
    resolved_by: str | None
    resolved_at: datetime | None
    anchor_present_in_current: bool
    created_at: datetime
    updated_at: datetime


class ReferenceCreateRequest(BaseModel):
    revision_id: str = Field(min_length=1, max_length=64)
    block_id: str | None = Field(default=None, max_length=64)
    source_document_id: str = Field(min_length=1, max_length=64)
    source_location: str = Field(default="", max_length=255)
    note: str | None = Field(default=None, max_length=5_000)


class ReferenceItem(BaseModel):
    id: str
    editable_document_id: str
    revision_id: str
    revision_number: int | None
    block_id: str | None
    source_document_id: str
    source_display_name: str
    source_file_type: str
    source_status: str
    source_id: str | None
    source_revision: int | None
    source_location: str
    note: str | None
    created_by: str | None
    created_by_name: str | None
    created_at: datetime
