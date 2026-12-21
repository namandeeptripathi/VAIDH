"""Nested folder and encrypted document models (Milestone 2 / Task 01)."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import DateTime, ForeignKey, Integer, LargeBinary, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Folder(Base):
    __tablename__ = "folders"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    firm_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("firms.id", ondelete="CASCADE"), nullable=False, index=True
    )
    matter_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("matters.id", ondelete="CASCADE"), nullable=False, index=True
    )
    parent_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("folders.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    created_by: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )


class Document(Base):
    __tablename__ = "documents"
    __table_args__ = (
        UniqueConstraint(
            "matter_id",
            "source_id",
            "source_revision",
            name="uq_documents_matter_source_rev",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    firm_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("firms.id", ondelete="CASCADE"), nullable=False, index=True
    )
    matter_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("matters.id", ondelete="CASCADE"), nullable=False, index=True
    )
    folder_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("folders.id", ondelete="RESTRICT"), nullable=True, index=True
    )

    original_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    display_name: Mapped[str] = mapped_column(String(255), nullable=False)
    storage_key: Mapped[str] = mapped_column(String(128), unique=True, nullable=False, index=True)

    declared_mime_type: Mapped[str | None] = mapped_column(String(128), nullable=True)
    detected_mime_type: Mapped[str] = mapped_column(String(128), nullable=False)
    detected_file_type: Mapped[str] = mapped_column(String(32), nullable=False)  # pdf | docx
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    sha256_checksum: Mapped[str] = mapped_column(String(64), nullable=False, index=True)

    # Encryption metadata (never stores raw key material).
    encryption_algorithm: Mapped[str] = mapped_column(String(32), nullable=False, default="AES-256-GCM")
    encryption_key_id: Mapped[str] = mapped_column(String(64), nullable=False)
    encryption_nonce_b64: Mapped[str] = mapped_column(String(64), nullable=False)

    # Lifecycle & source provenance.
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="active", index=True
    )  # active | staged_replacement | archived
    source_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    source_revision: Mapped[int | None] = mapped_column(Integer, nullable=True)
    replaces_source_revision: Mapped[int | None] = mapped_column(Integer, nullable=True)
    source_relative_path: Mapped[str | None] = mapped_column(String(255), nullable=True)

    # Encrypted server-side text extraction index (never stored in plaintext).
    extraction_status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="unsupported"
    )  # indexed | failed | unsupported
    extracted_text_ciphertext_b64: Mapped[str | None] = mapped_column(Text, nullable=True)
    extracted_text_nonce_b64: Mapped[str | None] = mapped_column(String(64), nullable=True)
    extracted_text_key_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    extraction_error: Mapped[str | None] = mapped_column(String(255), nullable=True)

    uploaded_by: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )


class DocumentBlob(Base):
    """Durable AES-256-GCM encrypted binary payload store (PostgreSQL BYTEA / SQLite BLOB)."""

    __tablename__ = "document_blobs"

    storage_key: Mapped[str] = mapped_column(String(128), primary_key=True)
    document_id: Mapped[str | None] = mapped_column(
        String(64),
        ForeignKey("documents.id", ondelete="CASCADE"),
        nullable=True,
        unique=True,
        index=True,
    )
    firm_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    matter_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    ciphertext: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    ciphertext_size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    ciphertext_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
