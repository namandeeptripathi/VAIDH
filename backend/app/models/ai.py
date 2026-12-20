"""ORM models for Milestone 6 AI-assisted legal document intelligence.

Security & privacy design:
- Every table is scoped by `firm_id` and `matter_id` for strict tenant isolation.
- All user instructions, prompt/context snapshots, proposed texts, explanations,
  and feedback notes are stored AES-256-GCM encrypted at rest (zero plaintext
  legal text in SQLite).
- `AISuggestion` never directly modifies `EditableDocument` or `DocumentRevision`;
  explicit authorized human acceptance runs the standard immutable branch save path.
"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class AICaseInstruction(Base):
    """Matter-scoped, encrypted case instruction / context record.

    Versioned so edits or deletions invalidate or flag in-flight AI requests
    referencing an older instruction snapshot (`CONTEXT_REMOVED`).
    """

    __tablename__ = "ai_case_instructions"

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
    source_revision: Mapped[int | None] = mapped_column(Integer, nullable=True)

    title_ciphertext_b64: Mapped[str] = mapped_column(Text, nullable=False)
    title_nonce_b64: Mapped[str] = mapped_column(String(64), nullable=False)
    body_ciphertext_b64: Mapped[str] = mapped_column(Text, nullable=False)
    body_nonce_b64: Mapped[str] = mapped_column(String(64), nullable=False)
    key_id: Mapped[str] = mapped_column(String(64), nullable=False)
    encryption_algorithm: Mapped[str] = mapped_column(String(32), nullable=False, default="AES-256-GCM")

    content_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="active", index=True
    )  # active | deleted

    created_by: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    updated_by: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )


class AIRequest(Base):
    """Durable AI action request anchored to an exact document, branch, and revision."""

    __tablename__ = "ai_requests"
    __table_args__ = (
        UniqueConstraint(
            "matter_id",
            "idempotency_key",
            name="uq_ai_requests_matter_idempotency",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    firm_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("firms.id", ondelete="CASCADE"), nullable=False, index=True
    )
    matter_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("matters.id", ondelete="CASCADE"), nullable=False, index=True
    )
    editable_document_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("editable_documents.id", ondelete="CASCADE"), nullable=False, index=True
    )
    branch_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("document_branches.id", ondelete="CASCADE"), nullable=False, index=True
    )
    base_revision_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("document_revisions.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    comparison_revision_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("document_revisions.id", ondelete="RESTRICT"), nullable=True
    )
    comparison_source_document_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("documents.id", ondelete="SET NULL"), nullable=True
    )

    base_content_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    selected_block_ids_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    selected_text_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)

    # Non-sensitive JSON list of {"id": str, "version": int, "content_sha256": str}
    instruction_snapshot_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    instruction_snapshot_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    source_snapshot_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")

    action: Mapped[str] = mapped_column(
        String(48), nullable=False, index=True
    )  # rewrite_text | summarize_document | identify_issues | compare_versions
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="queued", index=True
    )  # queued | running | retrying | waiting_for_review | accepted | rejected | cancelled | failed | stale

    requested_by: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    active_attempt_number: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    active_attempt_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(128), nullable=True)

    # Encrypted user instruction / request parameters (never raw plaintext).
    instruction_ciphertext_b64: Mapped[str | None] = mapped_column(Text, nullable=True)
    instruction_nonce_b64: Mapped[str | None] = mapped_column(String(64), nullable=True)
    instruction_key_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    encryption_algorithm: Mapped[str] = mapped_column(String(32), nullable=False, default="AES-256-GCM")

    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(String(255), nullable=True)

    cancelled_by: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )


class AIAttempt(Base):
    """Per-attempt execution record providing strict attempt-fencing for retries."""

    __tablename__ = "ai_attempts"
    __table_args__ = (
        UniqueConstraint(
            "ai_request_id",
            "attempt_number",
            name="uq_ai_attempts_request_number",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    ai_request_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("ai_requests.id", ondelete="CASCADE"), nullable=False, index=True
    )
    firm_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("firms.id", ondelete="CASCADE"), nullable=False, index=True
    )
    matter_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("matters.id", ondelete="CASCADE"), nullable=False, index=True
    )
    attempt_number: Mapped[int] = mapped_column(Integer, nullable=False)
    provider_id: Mapped[str] = mapped_column(String(64), nullable=False, default="local_deterministic")
    prompt_name: Mapped[str] = mapped_column(String(128), nullable=False)
    prompt_version: Mapped[str] = mapped_column(String(32), nullable=False)
    prompt_sha256: Mapped[str] = mapped_column(String(64), nullable=False)

    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="queued", index=True
    )  # queued | running | succeeded | failed | cancelled | superseded
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(String(255), nullable=True)

    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class AISuggestion(Base):
    """Schema-validated, encrypted AI proposal requiring explicit human review."""

    __tablename__ = "ai_suggestions"
    __table_args__ = (
        UniqueConstraint(
            "ai_request_id",
            "attempt_id",
            "delivery_idempotency_key",
            name="uq_ai_suggestions_req_attempt_delivery",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    ai_request_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("ai_requests.id", ondelete="CASCADE"), nullable=False, index=True
    )
    attempt_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("ai_attempts.id", ondelete="CASCADE"), nullable=False, index=True
    )
    firm_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("firms.id", ondelete="CASCADE"), nullable=False, index=True
    )
    matter_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("matters.id", ondelete="CASCADE"), nullable=False, index=True
    )
    editable_document_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("editable_documents.id", ondelete="CASCADE"), nullable=False, index=True
    )
    branch_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("document_branches.id", ondelete="CASCADE"), nullable=False, index=True
    )
    base_revision_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("document_revisions.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    base_content_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    selected_text_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)

    action: Mapped[str] = mapped_column(String(48), nullable=False, index=True)
    uncertainty_level: Mapped[str] = mapped_column(String(16), nullable=False, default="medium")
    prompt_version: Mapped[str] = mapped_column(String(32), nullable=False)
    provider_id: Mapped[str] = mapped_column(String(64), nullable=False, default="local_deterministic")
    delivery_idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)

    # Non-sensitive provenance links (IDs, source revisions, hashes, status only).
    evidence_links_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    context_changed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_stale: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    # AES-256-GCM encrypted structured result JSON (zero plaintext in SQLite).
    result_ciphertext_b64: Mapped[str] = mapped_column(Text, nullable=False)
    result_nonce_b64: Mapped[str] = mapped_column(String(64), nullable=False)
    result_key_id: Mapped[str] = mapped_column(String(64), nullable=False)
    encryption_algorithm: Mapped[str] = mapped_column(String(32), nullable=False, default="AES-256-GCM")
    result_sha256: Mapped[str] = mapped_column(String(64), nullable=False)

    decision: Mapped[str] = mapped_column(
        String(32), nullable=False, default="pending", index=True
    )  # pending | accepted | rejected | stale | undone | ignored
    decided_by: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    accept_idempotency_key: Mapped[str | None] = mapped_column(String(128), nullable=True)
    applied_revision_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("document_revisions.id", ondelete="RESTRICT"), nullable=True
    )
    undo_revision_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("document_revisions.id", ondelete="RESTRICT"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )


class AIFeedback(Base):
    """Encrypted user feedback on an AI suggestion."""

    __tablename__ = "ai_feedback"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    ai_suggestion_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("ai_suggestions.id", ondelete="CASCADE"), nullable=False, index=True
    )
    firm_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("firms.id", ondelete="CASCADE"), nullable=False, index=True
    )
    matter_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("matters.id", ondelete="CASCADE"), nullable=False, index=True
    )
    author_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    rating: Mapped[str] = mapped_column(String(16), nullable=False)  # helpful | unhelpful
    note_ciphertext_b64: Mapped[str | None] = mapped_column(Text, nullable=True)
    note_nonce_b64: Mapped[str | None] = mapped_column(String(64), nullable=True)
    note_key_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    encryption_algorithm: Mapped[str] = mapped_column(String(32), nullable=False, default="AES-256-GCM")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
