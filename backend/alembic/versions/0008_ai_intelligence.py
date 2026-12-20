"""Milestone 6: AI-assisted legal document intelligence tables.

All confidential legal text, instructions, proposals, and feedback notes are
stored AES-256-GCM encrypted at rest with purpose-bound AAD.

Revision ID: 0008_ai_intelligence
Revises: 0007_realtime_sync_seq
Create Date: 2026-12-20
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0008_ai_intelligence"
down_revision: Union[str, None] = "0007_realtime_sync_seq"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "ai_case_instructions",
        sa.Column("id", sa.String(length=64), primary_key=True),
        sa.Column("firm_id", sa.String(length=64), sa.ForeignKey("firms.id", ondelete="CASCADE"), nullable=False),
        sa.Column("matter_id", sa.String(length=64), sa.ForeignKey("matters.id", ondelete="CASCADE"), nullable=False),
        sa.Column("source_document_id", sa.String(length=64), sa.ForeignKey("documents.id", ondelete="SET NULL"), nullable=True),
        sa.Column("source_revision", sa.Integer(), nullable=True),
        sa.Column("title_ciphertext_b64", sa.Text(), nullable=False),
        sa.Column("title_nonce_b64", sa.String(length=64), nullable=False),
        sa.Column("body_ciphertext_b64", sa.Text(), nullable=False),
        sa.Column("body_nonce_b64", sa.String(length=64), nullable=False),
        sa.Column("key_id", sa.String(length=64), nullable=False),
        sa.Column("encryption_algorithm", sa.String(length=32), nullable=False),
        sa.Column("content_sha256", sa.String(length=64), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("created_by", sa.String(length=64), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("updated_by", sa.String(length=64), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_ai_case_instructions_firm_id", "ai_case_instructions", ["firm_id"])
    op.create_index("ix_ai_case_instructions_matter_id", "ai_case_instructions", ["matter_id"])
    op.create_index("ix_ai_case_instructions_source_document_id", "ai_case_instructions", ["source_document_id"])
    op.create_index("ix_ai_case_instructions_status", "ai_case_instructions", ["status"])

    op.create_table(
        "ai_requests",
        sa.Column("id", sa.String(length=64), primary_key=True),
        sa.Column("firm_id", sa.String(length=64), sa.ForeignKey("firms.id", ondelete="CASCADE"), nullable=False),
        sa.Column("matter_id", sa.String(length=64), sa.ForeignKey("matters.id", ondelete="CASCADE"), nullable=False),
        sa.Column("editable_document_id", sa.String(length=64), sa.ForeignKey("editable_documents.id", ondelete="CASCADE"), nullable=False),
        sa.Column("branch_id", sa.String(length=64), sa.ForeignKey("document_branches.id", ondelete="CASCADE"), nullable=False),
        sa.Column("base_revision_id", sa.String(length=64), sa.ForeignKey("document_revisions.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("comparison_revision_id", sa.String(length=64), sa.ForeignKey("document_revisions.id", ondelete="RESTRICT"), nullable=True),
        sa.Column("comparison_source_document_id", sa.String(length=64), sa.ForeignKey("documents.id", ondelete="SET NULL"), nullable=True),
        sa.Column("base_content_sha256", sa.String(length=64), nullable=False),
        sa.Column("selected_block_ids_json", sa.Text(), nullable=False),
        sa.Column("selected_text_sha256", sa.String(length=64), nullable=True),
        sa.Column("instruction_snapshot_json", sa.Text(), nullable=False),
        sa.Column("instruction_snapshot_sha256", sa.String(length=64), nullable=False),
        sa.Column("source_snapshot_json", sa.Text(), nullable=False),
        sa.Column("action", sa.String(length=48), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("requested_by", sa.String(length=64), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("active_attempt_number", sa.Integer(), nullable=False),
        sa.Column("active_attempt_id", sa.String(length=64), nullable=True),
        sa.Column("idempotency_key", sa.String(length=128), nullable=True),
        sa.Column("instruction_ciphertext_b64", sa.Text(), nullable=True),
        sa.Column("instruction_nonce_b64", sa.String(length=64), nullable=True),
        sa.Column("instruction_key_id", sa.String(length=64), nullable=True),
        sa.Column("encryption_algorithm", sa.String(length=32), nullable=False),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_message", sa.String(length=255), nullable=True),
        sa.Column("cancelled_by", sa.String(length=64), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("cancelled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("matter_id", "idempotency_key", name="uq_ai_requests_matter_idempotency"),
    )
    op.create_index("ix_ai_requests_firm_id", "ai_requests", ["firm_id"])
    op.create_index("ix_ai_requests_matter_id", "ai_requests", ["matter_id"])
    op.create_index("ix_ai_requests_editable_document_id", "ai_requests", ["editable_document_id"])
    op.create_index("ix_ai_requests_branch_id", "ai_requests", ["branch_id"])
    op.create_index("ix_ai_requests_base_revision_id", "ai_requests", ["base_revision_id"])
    op.create_index("ix_ai_requests_action", "ai_requests", ["action"])
    op.create_index("ix_ai_requests_status", "ai_requests", ["status"])
    op.create_index("ix_ai_requests_requested_by", "ai_requests", ["requested_by"])
    op.create_index("ix_ai_requests_active_attempt_id", "ai_requests", ["active_attempt_id"])

    op.create_table(
        "ai_attempts",
        sa.Column("id", sa.String(length=64), primary_key=True),
        sa.Column("ai_request_id", sa.String(length=64), sa.ForeignKey("ai_requests.id", ondelete="CASCADE"), nullable=False),
        sa.Column("firm_id", sa.String(length=64), sa.ForeignKey("firms.id", ondelete="CASCADE"), nullable=False),
        sa.Column("matter_id", sa.String(length=64), sa.ForeignKey("matters.id", ondelete="CASCADE"), nullable=False),
        sa.Column("attempt_number", sa.Integer(), nullable=False),
        sa.Column("provider_id", sa.String(length=64), nullable=False),
        sa.Column("prompt_name", sa.String(length=128), nullable=False),
        sa.Column("prompt_version", sa.String(length=32), nullable=False),
        sa.Column("prompt_sha256", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_message", sa.String(length=255), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("ai_request_id", "attempt_number", name="uq_ai_attempts_request_number"),
    )
    op.create_index("ix_ai_attempts_ai_request_id", "ai_attempts", ["ai_request_id"])
    op.create_index("ix_ai_attempts_firm_id", "ai_attempts", ["firm_id"])
    op.create_index("ix_ai_attempts_matter_id", "ai_attempts", ["matter_id"])
    op.create_index("ix_ai_attempts_status", "ai_attempts", ["status"])

    op.create_table(
        "ai_suggestions",
        sa.Column("id", sa.String(length=64), primary_key=True),
        sa.Column("ai_request_id", sa.String(length=64), sa.ForeignKey("ai_requests.id", ondelete="CASCADE"), nullable=False),
        sa.Column("attempt_id", sa.String(length=64), sa.ForeignKey("ai_attempts.id", ondelete="CASCADE"), nullable=False),
        sa.Column("firm_id", sa.String(length=64), sa.ForeignKey("firms.id", ondelete="CASCADE"), nullable=False),
        sa.Column("matter_id", sa.String(length=64), sa.ForeignKey("matters.id", ondelete="CASCADE"), nullable=False),
        sa.Column("editable_document_id", sa.String(length=64), sa.ForeignKey("editable_documents.id", ondelete="CASCADE"), nullable=False),
        sa.Column("branch_id", sa.String(length=64), sa.ForeignKey("document_branches.id", ondelete="CASCADE"), nullable=False),
        sa.Column("base_revision_id", sa.String(length=64), sa.ForeignKey("document_revisions.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("base_content_sha256", sa.String(length=64), nullable=False),
        sa.Column("selected_text_sha256", sa.String(length=64), nullable=True),
        sa.Column("action", sa.String(length=48), nullable=False),
        sa.Column("uncertainty_level", sa.String(length=16), nullable=False),
        sa.Column("prompt_version", sa.String(length=32), nullable=False),
        sa.Column("provider_id", sa.String(length=64), nullable=False),
        sa.Column("delivery_idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("evidence_links_json", sa.Text(), nullable=False),
        sa.Column("context_changed", sa.Boolean(), nullable=False),
        sa.Column("is_stale", sa.Boolean(), nullable=False),
        sa.Column("result_ciphertext_b64", sa.Text(), nullable=False),
        sa.Column("result_nonce_b64", sa.String(length=64), nullable=False),
        sa.Column("result_key_id", sa.String(length=64), nullable=False),
        sa.Column("encryption_algorithm", sa.String(length=32), nullable=False),
        sa.Column("result_sha256", sa.String(length=64), nullable=False),
        sa.Column("decision", sa.String(length=32), nullable=False),
        sa.Column("decided_by", sa.String(length=64), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("accept_idempotency_key", sa.String(length=128), nullable=True),
        sa.Column("applied_revision_id", sa.String(length=64), sa.ForeignKey("document_revisions.id", ondelete="RESTRICT"), nullable=True),
        sa.Column("undo_revision_id", sa.String(length=64), sa.ForeignKey("document_revisions.id", ondelete="RESTRICT"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "ai_request_id",
            "attempt_id",
            "delivery_idempotency_key",
            name="uq_ai_suggestions_req_attempt_delivery",
        ),
    )
    op.create_index("ix_ai_suggestions_ai_request_id", "ai_suggestions", ["ai_request_id"])
    op.create_index("ix_ai_suggestions_attempt_id", "ai_suggestions", ["attempt_id"])
    op.create_index("ix_ai_suggestions_firm_id", "ai_suggestions", ["firm_id"])
    op.create_index("ix_ai_suggestions_matter_id", "ai_suggestions", ["matter_id"])
    op.create_index("ix_ai_suggestions_editable_document_id", "ai_suggestions", ["editable_document_id"])
    op.create_index("ix_ai_suggestions_branch_id", "ai_suggestions", ["branch_id"])
    op.create_index("ix_ai_suggestions_base_revision_id", "ai_suggestions", ["base_revision_id"])
    op.create_index("ix_ai_suggestions_action", "ai_suggestions", ["action"])
    op.create_index("ix_ai_suggestions_decision", "ai_suggestions", ["decision"])

    op.create_table(
        "ai_feedback",
        sa.Column("id", sa.String(length=64), primary_key=True),
        sa.Column("ai_suggestion_id", sa.String(length=64), sa.ForeignKey("ai_suggestions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("firm_id", sa.String(length=64), sa.ForeignKey("firms.id", ondelete="CASCADE"), nullable=False),
        sa.Column("matter_id", sa.String(length=64), sa.ForeignKey("matters.id", ondelete="CASCADE"), nullable=False),
        sa.Column("author_id", sa.String(length=64), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("rating", sa.String(length=16), nullable=False),
        sa.Column("note_ciphertext_b64", sa.Text(), nullable=True),
        sa.Column("note_nonce_b64", sa.String(length=64), nullable=True),
        sa.Column("note_key_id", sa.String(length=64), nullable=True),
        sa.Column("encryption_algorithm", sa.String(length=32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_ai_feedback_ai_suggestion_id", "ai_feedback", ["ai_suggestion_id"])
    op.create_index("ix_ai_feedback_firm_id", "ai_feedback", ["firm_id"])
    op.create_index("ix_ai_feedback_matter_id", "ai_feedback", ["matter_id"])


def downgrade() -> None:
    op.drop_table("ai_feedback")
    op.drop_table("ai_suggestions")
    op.drop_table("ai_attempts")
    op.drop_table("ai_requests")
    op.drop_table("ai_case_instructions")
