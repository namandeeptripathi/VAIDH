"""Milestone 2 schema: nested folders and encrypted documents with provenance.

Revision ID: 0002_documents_and_folders
Revises: 0001_initial_schema
Create Date: 2026-12-19
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0002_documents_and_folders"
down_revision: Union[str, None] = "0001_initial_schema"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "folders",
        sa.Column("id", sa.String(length=64), primary_key=True),
        sa.Column("firm_id", sa.String(length=64), sa.ForeignKey("firms.id", ondelete="CASCADE"), nullable=False),
        sa.Column("matter_id", sa.String(length=64), sa.ForeignKey("matters.id", ondelete="CASCADE"), nullable=False),
        sa.Column("parent_id", sa.String(length=64), sa.ForeignKey("folders.id", ondelete="RESTRICT"), nullable=True),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("created_by", sa.String(length=64), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_folders_firm_id", "folders", ["firm_id"])
    op.create_index("ix_folders_matter_id", "folders", ["matter_id"])
    op.create_index("ix_folders_parent_id", "folders", ["parent_id"])

    op.create_table(
        "documents",
        sa.Column("id", sa.String(length=64), primary_key=True),
        sa.Column("firm_id", sa.String(length=64), sa.ForeignKey("firms.id", ondelete="CASCADE"), nullable=False),
        sa.Column("matter_id", sa.String(length=64), sa.ForeignKey("matters.id", ondelete="CASCADE"), nullable=False),
        sa.Column("folder_id", sa.String(length=64), sa.ForeignKey("folders.id", ondelete="RESTRICT"), nullable=True),
        sa.Column("original_filename", sa.String(length=255), nullable=False),
        sa.Column("display_name", sa.String(length=255), nullable=False),
        sa.Column("storage_key", sa.String(length=128), nullable=False),
        sa.Column("declared_mime_type", sa.String(length=128), nullable=True),
        sa.Column("detected_mime_type", sa.String(length=128), nullable=False),
        sa.Column("detected_file_type", sa.String(length=32), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("sha256_checksum", sa.String(length=64), nullable=False),
        sa.Column("encryption_algorithm", sa.String(length=32), nullable=False),
        sa.Column("encryption_key_id", sa.String(length=64), nullable=False),
        sa.Column("encryption_nonce_b64", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="active"),
        sa.Column("source_id", sa.String(length=64), nullable=True),
        sa.Column("source_revision", sa.Integer(), nullable=True),
        sa.Column("replaces_source_revision", sa.Integer(), nullable=True),
        sa.Column("source_relative_path", sa.String(length=255), nullable=True),
        sa.Column("extraction_status", sa.String(length=32), nullable=False, server_default="unsupported"),
        sa.Column("extracted_text", sa.Text(), nullable=False, server_default=""),
        sa.Column("extraction_error", sa.String(length=255), nullable=True),
        sa.Column("uploaded_by", sa.String(length=64), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "matter_id",
            "source_id",
            "source_revision",
            name="uq_documents_matter_source_rev",
        ),
    )
    op.create_index("ix_documents_firm_id", "documents", ["firm_id"])
    op.create_index("ix_documents_matter_id", "documents", ["matter_id"])
    op.create_index("ix_documents_folder_id", "documents", ["folder_id"])
    op.create_index("ix_documents_storage_key", "documents", ["storage_key"], unique=True)
    op.create_index("ix_documents_sha256_checksum", "documents", ["sha256_checksum"])
    op.create_index("ix_documents_status", "documents", ["status"])
    op.create_index("ix_documents_source_id", "documents", ["source_id"])


def downgrade() -> None:
    op.drop_table("documents")
    op.drop_table("folders")
