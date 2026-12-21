"""Add document_blobs table for durable PostgreSQL BYTEA encrypted blob storage.

Revision ID: 0010_document_blobs
Revises: 0009_password_reset_tokens
Create Date: 2026-12-21
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0010_document_blobs"
down_revision: Union[str, None] = "0009_password_reset_tokens"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "document_blobs",
        sa.Column("storage_key", sa.String(length=128), primary_key=True),
        sa.Column(
            "document_id",
            sa.String(length=64),
            sa.ForeignKey("documents.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column("firm_id", sa.String(length=64), nullable=False),
        sa.Column("matter_id", sa.String(length=64), nullable=False),
        sa.Column("ciphertext", sa.LargeBinary(), nullable=False),
        sa.Column("ciphertext_size_bytes", sa.Integer(), nullable=False),
        sa.Column("ciphertext_sha256", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("document_id", name="uq_document_blobs_document_id"),
    )
    op.create_index("ix_document_blobs_document_id", "document_blobs", ["document_id"])
    op.create_index("ix_document_blobs_firm_id", "document_blobs", ["firm_id"])
    op.create_index("ix_document_blobs_matter_id", "document_blobs", ["matter_id"])


def downgrade() -> None:
    op.drop_index("ix_document_blobs_matter_id", table_name="document_blobs")
    op.drop_index("ix_document_blobs_firm_id", table_name="document_blobs")
    op.drop_index("ix_document_blobs_document_id", table_name="document_blobs")
    op.drop_table("document_blobs")
