"""Milestone 5 Phase 1: add monotonic sync_seq column to editable_documents.

Stores strictly non-sensitive integer sequence counters for real-time gap
detection across reconnects and backend restarts (zero plaintext content).

Revision ID: 0007_realtime_sync_seq
Revises: 0006_m4_corrective_integrity
Create Date: 2026-12-20
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0007_realtime_sync_seq"
down_revision: Union[str, None] = "0006_m4_corrective_integrity"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("editable_documents") as batch_op:
        batch_op.add_column(
            sa.Column(
                "sync_seq",
                sa.Integer(),
                nullable=False,
                server_default="0",
            )
        )


def downgrade() -> None:
    with op.batch_alter_table("editable_documents") as batch_op:
        batch_op.drop_column("sync_seq")
