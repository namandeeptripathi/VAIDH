"""Editable legal document, immutable revision, comment, and reference models (Milestone 3)."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text, UniqueConstraint, event
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class EditableDocument(Base):
    """Logical editable working document, separate from immutable uploaded originals."""

    __tablename__ = "editable_documents"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    firm_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("firms.id", ondelete="CASCADE"), nullable=False, index=True
    )
    matter_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("matters.id", ondelete="CASCADE"), nullable=False, index=True
    )
    source_document_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("documents.id", ondelete="SET NULL"), nullable=True, index=True
    )
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="active", index=True
    )  # active | archived

    # Current head pointer (kept without circular FK at SQLite DDL level or nullable FK).
    current_revision_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    current_revision_number: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # Monotonic metadata-only sequence number for real-time gap detection across reconnects/restarts.
    sync_seq: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")

    created_by: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )


class DocumentRevision(Base):
    """Immutable, AES-256-GCM encrypted snapshot of structured document content."""

    __tablename__ = "document_revisions"
    __table_args__ = (
        UniqueConstraint(
            "editable_document_id",
            "revision_number",
            name="uq_doc_revisions_doc_num",
        ),
        UniqueConstraint(
            "editable_document_id",
            "idempotency_key",
            name="uq_doc_revisions_doc_idempotency",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    editable_document_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("editable_documents.id", ondelete="CASCADE"), nullable=False, index=True
    )
    firm_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("firms.id", ondelete="CASCADE"), nullable=False, index=True
    )
    matter_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("matters.id", ondelete="CASCADE"), nullable=False, index=True
    )
    revision_number: Mapped[int] = mapped_column(Integer, nullable=False)
    parent_revision_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("document_revisions.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    second_parent_revision_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("document_revisions.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    branch_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    author_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    change_summary: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    content_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    block_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    # AES-256-GCM encrypted structured JSON content (zero plaintext in SQLite).
    content_ciphertext_b64: Mapped[str] = mapped_column(Text, nullable=False)
    content_nonce_b64: Mapped[str] = mapped_column(String(64), nullable=False)
    content_key_id: Mapped[str] = mapped_column(String(64), nullable=False)
    encryption_algorithm: Mapped[str] = mapped_column(String(32), nullable=False, default="AES-256-GCM")

    # Idempotency key for safe retries of the same save operation.
    idempotency_key: Mapped[str | None] = mapped_column(String(128), nullable=True)

    # Strictly non-sensitive metadata JSON (origin, source_document_id, etc.).
    metadata_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


@event.listens_for(DocumentRevision, "before_update")
def _prevent_revision_update(_mapper, _connection, _target) -> None:
    raise ValueError("DocumentRevision rows are immutable and cannot be updated.")


class DocumentComment(Base):
    """Revision- and optional block-anchored comment with AES-256-GCM encrypted body."""

    __tablename__ = "document_comments"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    editable_document_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("editable_documents.id", ondelete="CASCADE"), nullable=False, index=True
    )
    firm_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("firms.id", ondelete="CASCADE"), nullable=False, index=True
    )
    matter_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("matters.id", ondelete="CASCADE"), nullable=False, index=True
    )
    revision_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("document_revisions.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    block_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    author_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )

    body_ciphertext_b64: Mapped[str] = mapped_column(Text, nullable=False)
    body_nonce_b64: Mapped[str] = mapped_column(String(64), nullable=False)
    body_key_id: Mapped[str] = mapped_column(String(64), nullable=False)
    encryption_algorithm: Mapped[str] = mapped_column(String(32), nullable=False, default="AES-256-GCM")

    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="open", index=True
    )  # open | resolved
    resolved_by: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )


class DocumentReference(Base):
    """Link from an editable document revision/block to an immutable source file."""

    __tablename__ = "document_references"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    editable_document_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("editable_documents.id", ondelete="CASCADE"), nullable=False, index=True
    )
    firm_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("firms.id", ondelete="CASCADE"), nullable=False, index=True
    )
    matter_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("matters.id", ondelete="CASCADE"), nullable=False, index=True
    )
    revision_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("document_revisions.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    block_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    source_document_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("documents.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    source_location: Mapped[str] = mapped_column(String(255), nullable=False, default="")

    note_ciphertext_b64: Mapped[str | None] = mapped_column(Text, nullable=True)
    note_nonce_b64: Mapped[str | None] = mapped_column(String(64), nullable=True)
    note_key_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    encryption_algorithm: Mapped[str] = mapped_column(String(32), nullable=False, default="AES-256-GCM")

    created_by: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
