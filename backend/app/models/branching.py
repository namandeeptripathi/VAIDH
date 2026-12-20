"""Branching, review workflow, approval history, and merge record models (Milestone 4)."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint, event
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class DocumentBranch(Base):
    """Named working branch for an editable document with independent revision history."""

    __tablename__ = "document_branches"
    __table_args__ = (
        UniqueConstraint(
            "editable_document_id",
            "name_normalized",
            name="uq_doc_branches_doc_name_norm",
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
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    name_normalized: Mapped[str] = mapped_column(String(80), nullable=False)
    is_default: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    # Immutable base revision where this branch diverged from.
    base_revision_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("document_revisions.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    # Current head pointer for this branch (updated via CAS on save/merge).
    head_revision_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("document_revisions.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    head_revision_number: Mapped[int] = mapped_column(Integer, nullable=False, default=1)

    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="active", index=True
    )  # active | merged | archived
    created_by: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )


class ReviewRequest(Base):
    """Review-request lifecycle tying exact source and target revisions together."""

    __tablename__ = "review_requests"
    __table_args__ = (
        UniqueConstraint(
            "editable_document_id",
            "idempotency_key",
            name="uq_review_requests_doc_idempotency",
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
    source_branch_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("document_branches.id", ondelete="CASCADE"), nullable=False, index=True
    )
    target_branch_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("document_branches.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # Exact revisions bound to this review request.
    source_revision_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("document_revisions.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    target_revision_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("document_revisions.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    # Lifecycle: draft -> submitted_for_review -> approved / changes_requested -> merged (or superseded)
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="draft", index=True
    )
    requested_by: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    summary: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    idempotency_key: Mapped[str | None] = mapped_column(String(128), nullable=True)

    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    decided_by: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    merged_revision_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("document_revisions.id", ondelete="RESTRICT"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )


class ReviewComment(Base):
    """AES-256-GCM encrypted comment attached to a review request and exact revision."""

    __tablename__ = "review_comments"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    review_request_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("review_requests.id", ondelete="CASCADE"), nullable=False, index=True
    )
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
    author_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )

    body_ciphertext_b64: Mapped[str] = mapped_column(Text, nullable=False)
    body_nonce_b64: Mapped[str] = mapped_column(String(64), nullable=False)
    body_key_id: Mapped[str] = mapped_column(String(64), nullable=False)
    encryption_algorithm: Mapped[str] = mapped_column(String(32), nullable=False, default="AES-256-GCM")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class ReviewApproval(Base):
    """Immutable partner decision record bound to exact source and target revisions."""

    __tablename__ = "review_approvals"
    __table_args__ = (
        UniqueConstraint(
            "review_request_id",
            "idempotency_key",
            name="uq_review_approvals_req_idempotency",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    review_request_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("review_requests.id", ondelete="CASCADE"), nullable=False, index=True
    )
    editable_document_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("editable_documents.id", ondelete="CASCADE"), nullable=False, index=True
    )
    firm_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("firms.id", ondelete="CASCADE"), nullable=False, index=True
    )
    matter_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("matters.id", ondelete="CASCADE"), nullable=False, index=True
    )
    source_revision_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("document_revisions.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    target_revision_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("document_revisions.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    # Canonical SHA-256 hash of the exact combined/resolved content approved by the partner (H4).
    resolved_content_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    decision: Mapped[str] = mapped_column(String(32), nullable=False)  # approved | changes_requested
    reviewer_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )

    note_ciphertext_b64: Mapped[str | None] = mapped_column(Text, nullable=True)
    note_nonce_b64: Mapped[str | None] = mapped_column(String(64), nullable=True)
    note_key_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    encryption_algorithm: Mapped[str] = mapped_column(String(32), nullable=False, default="AES-256-GCM")
    idempotency_key: Mapped[str | None] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


@event.listens_for(ReviewApproval, "before_update")
def _prevent_approval_update(_mapper, _connection, _target) -> None:
    raise ValueError("ReviewApproval rows are immutable and cannot be updated.")


class MergeRecord(Base):
    """Immutable record of an executed three-way merge with encrypted conflict resolutions."""

    __tablename__ = "merge_records"
    __table_args__ = (
        UniqueConstraint(
            "editable_document_id",
            "idempotency_key",
            name="uq_merge_records_doc_idempotency",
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
    source_branch_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("document_branches.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    target_branch_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("document_branches.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    review_request_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("review_requests.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    approval_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("review_approvals.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    common_ancestor_revision_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("document_revisions.id", ondelete="RESTRICT"), nullable=False
    )
    source_revision_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("document_revisions.id", ondelete="RESTRICT"), nullable=False
    )
    target_revision_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("document_revisions.id", ondelete="RESTRICT"), nullable=False
    )
    merged_revision_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("document_revisions.id", ondelete="RESTRICT"), nullable=False, unique=True
    )
    merged_by: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    conflict_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # Canonical SHA-256 hash of the exact conflict-resolution payload for idempotency checks (H2).
    resolution_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)

    resolution_ciphertext_b64: Mapped[str | None] = mapped_column(Text, nullable=True)
    resolution_nonce_b64: Mapped[str | None] = mapped_column(String(64), nullable=True)
    resolution_key_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    encryption_algorithm: Mapped[str] = mapped_column(String(32), nullable=False, default="AES-256-GCM")
    idempotency_key: Mapped[str | None] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


@event.listens_for(MergeRecord, "before_update")
def _prevent_merge_record_update(_mapper, _connection, _target) -> None:
    raise ValueError("MergeRecord rows are immutable and cannot be updated.")
