"""Milestone 3: editable documents, immutable encrypted revisions, comments, and references.

Adds:
- `editable_documents` (separate from immutable uploaded `documents`)
- `document_revisions` (AES-256-GCM encrypted content, unique revision_number & idempotency_key,
  SQLite BEFORE UPDATE trigger enforcing immutability)
- `document_comments` (AES-256-GCM encrypted comment body, anchored to revision & optional block_id)
- `document_references` (links editable document/revision/block to immutable source `documents`)

Revision ID: 0004_editor_and_revisions
Revises: 0003_encrypt_extracted_text
Create Date: 2026-12-19
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0004_editor_and_revisions"
down_revision: Union[str, None] = "0003_encrypt_extracted_text"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "editable_documents",
        sa.Column("id", sa.String(length=64), primary_key=True),
        sa.Column("firm_id", sa.String(length=64), sa.ForeignKey("firms.id", ondelete="CASCADE"), nullable=False),
        sa.Column("matter_id", sa.String(length=64), sa.ForeignKey("matters.id", ondelete="CASCADE"), nullable=False),
        sa.Column("source_document_id", sa.String(length=64), sa.ForeignKey("documents.id", ondelete="SET NULL"), nullable=True),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="active"),
        sa.Column("current_revision_id", sa.String(length=64), nullable=True),
        sa.Column("current_revision_number", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_by", sa.String(length=64), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_editable_documents_firm_id", "editable_documents", ["firm_id"])
    op.create_index("ix_editable_documents_matter_id", "editable_documents", ["matter_id"])
    op.create_index("ix_editable_documents_source_document_id", "editable_documents", ["source_document_id"])
    op.create_index("ix_editable_documents_status", "editable_documents", ["status"])
    op.create_index("ix_editable_documents_current_revision_id", "editable_documents", ["current_revision_id"])

    op.create_table(
        "document_revisions",
        sa.Column("id", sa.String(length=64), primary_key=True),
        sa.Column(
            "editable_document_id",
            sa.String(length=64),
            sa.ForeignKey("editable_documents.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("firm_id", sa.String(length=64), sa.ForeignKey("firms.id", ondelete="CASCADE"), nullable=False),
        sa.Column("matter_id", sa.String(length=64), sa.ForeignKey("matters.id", ondelete="CASCADE"), nullable=False),
        sa.Column("revision_number", sa.Integer(), nullable=False),
        sa.Column(
            "parent_revision_id",
            sa.String(length=64),
            sa.ForeignKey("document_revisions.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column("author_id", sa.String(length=64), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("change_summary", sa.String(length=255), nullable=False, server_default=""),
        sa.Column("content_sha256", sa.String(length=64), nullable=False),
        sa.Column("block_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("content_ciphertext_b64", sa.Text(), nullable=False),
        sa.Column("content_nonce_b64", sa.String(length=64), nullable=False),
        sa.Column("content_key_id", sa.String(length=64), nullable=False),
        sa.Column("encryption_algorithm", sa.String(length=32), nullable=False, server_default="AES-256-GCM"),
        sa.Column("idempotency_key", sa.String(length=128), nullable=True),
        sa.Column("metadata_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("editable_document_id", "revision_number", name="uq_doc_revisions_doc_num"),
        sa.UniqueConstraint(
            "editable_document_id",
            "idempotency_key",
            name="uq_doc_revisions_doc_idempotency",
        ),
    )
    op.create_index("ix_document_revisions_editable_document_id", "document_revisions", ["editable_document_id"])
    op.create_index("ix_document_revisions_firm_id", "document_revisions", ["firm_id"])
    op.create_index("ix_document_revisions_matter_id", "document_revisions", ["matter_id"])
    op.create_index("ix_document_revisions_parent_revision_id", "document_revisions", ["parent_revision_id"])
    op.create_index("ix_document_revisions_author_id", "document_revisions", ["author_id"])

    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        bind.exec_driver_sql(
            """
            CREATE TRIGGER trg_document_revisions_immutable
            BEFORE UPDATE ON document_revisions
            BEGIN
                SELECT RAISE(ABORT, 'document_revisions rows are immutable');
            END;
            """
        )
    elif bind.dialect.name == "postgresql":
        bind.exec_driver_sql(
            """
            CREATE OR REPLACE FUNCTION vaidh_prevent_document_revisions_update()
            RETURNS trigger
            LANGUAGE plpgsql
            AS $$
            BEGIN
                RAISE EXCEPTION 'document_revisions rows are immutable';
            END;
            $$;
            """
        )
        bind.exec_driver_sql(
            "DROP TRIGGER IF EXISTS trg_document_revisions_immutable ON document_revisions;"
        )
        bind.exec_driver_sql(
            """
            CREATE TRIGGER trg_document_revisions_immutable
            BEFORE UPDATE ON document_revisions
            FOR EACH ROW
            EXECUTE FUNCTION vaidh_prevent_document_revisions_update();
            """
        )

    op.create_table(
        "document_comments",
        sa.Column("id", sa.String(length=64), primary_key=True),
        sa.Column(
            "editable_document_id",
            sa.String(length=64),
            sa.ForeignKey("editable_documents.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("firm_id", sa.String(length=64), sa.ForeignKey("firms.id", ondelete="CASCADE"), nullable=False),
        sa.Column("matter_id", sa.String(length=64), sa.ForeignKey("matters.id", ondelete="CASCADE"), nullable=False),
        sa.Column(
            "revision_id",
            sa.String(length=64),
            sa.ForeignKey("document_revisions.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("block_id", sa.String(length=64), nullable=True),
        sa.Column("author_id", sa.String(length=64), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("body_ciphertext_b64", sa.Text(), nullable=False),
        sa.Column("body_nonce_b64", sa.String(length=64), nullable=False),
        sa.Column("body_key_id", sa.String(length=64), nullable=False),
        sa.Column("encryption_algorithm", sa.String(length=32), nullable=False, server_default="AES-256-GCM"),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="open"),
        sa.Column("resolved_by", sa.String(length=64), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_document_comments_editable_document_id", "document_comments", ["editable_document_id"])
    op.create_index("ix_document_comments_firm_id", "document_comments", ["firm_id"])
    op.create_index("ix_document_comments_matter_id", "document_comments", ["matter_id"])
    op.create_index("ix_document_comments_revision_id", "document_comments", ["revision_id"])
    op.create_index("ix_document_comments_block_id", "document_comments", ["block_id"])
    op.create_index("ix_document_comments_status", "document_comments", ["status"])

    op.create_table(
        "document_references",
        sa.Column("id", sa.String(length=64), primary_key=True),
        sa.Column(
            "editable_document_id",
            sa.String(length=64),
            sa.ForeignKey("editable_documents.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("firm_id", sa.String(length=64), sa.ForeignKey("firms.id", ondelete="CASCADE"), nullable=False),
        sa.Column("matter_id", sa.String(length=64), sa.ForeignKey("matters.id", ondelete="CASCADE"), nullable=False),
        sa.Column(
            "revision_id",
            sa.String(length=64),
            sa.ForeignKey("document_revisions.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("block_id", sa.String(length=64), nullable=True),
        sa.Column(
            "source_document_id",
            sa.String(length=64),
            sa.ForeignKey("documents.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("source_location", sa.String(length=255), nullable=False, server_default=""),
        sa.Column("note_ciphertext_b64", sa.Text(), nullable=True),
        sa.Column("note_nonce_b64", sa.String(length=64), nullable=True),
        sa.Column("note_key_id", sa.String(length=64), nullable=True),
        sa.Column("encryption_algorithm", sa.String(length=32), nullable=False, server_default="AES-256-GCM"),
        sa.Column("created_by", sa.String(length=64), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_document_references_editable_document_id", "document_references", ["editable_document_id"])
    op.create_index("ix_document_references_firm_id", "document_references", ["firm_id"])
    op.create_index("ix_document_references_matter_id", "document_references", ["matter_id"])
    op.create_index("ix_document_references_revision_id", "document_references", ["revision_id"])
    op.create_index("ix_document_references_block_id", "document_references", ["block_id"])
    op.create_index("ix_document_references_source_document_id", "document_references", ["source_document_id"])


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        bind.exec_driver_sql("DROP TRIGGER IF EXISTS trg_document_revisions_immutable;")
    elif bind.dialect.name == "postgresql":
        bind.exec_driver_sql(
            "DROP TRIGGER IF EXISTS trg_document_revisions_immutable ON document_revisions;"
        )
        bind.exec_driver_sql(
            "DROP FUNCTION IF EXISTS vaidh_prevent_document_revisions_update();"
        )
    op.drop_table("document_references")
    op.drop_table("document_comments")
    op.drop_table("document_revisions")
    op.drop_table("editable_documents")
