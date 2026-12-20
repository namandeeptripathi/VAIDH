"""Milestone 4 corrective integrity pass: approval content binding and merge resolution hash.

Adds:
- `review_approvals.resolved_content_sha256` (binds partner approval to exact combined/resolved text)
- `merge_records.resolution_sha256` (canonical SHA-256 of conflict resolutions for idempotency mismatch checks)
- Re-asserts SQLite BEFORE UPDATE immutability triggers on `review_approvals` and `merge_records`

Revision ID: 0006_m4_corrective_integrity
Revises: 0005_branches_reviews_merges
Create Date: 2026-12-19
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0006_m4_corrective_integrity"
down_revision: Union[str, None] = "0005_branches_reviews_merges"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("review_approvals") as batch_op:
        batch_op.add_column(sa.Column("resolved_content_sha256", sa.String(length=64), nullable=True))

    with op.batch_alter_table("merge_records") as batch_op:
        batch_op.add_column(sa.Column("resolution_sha256", sa.String(length=64), nullable=True))

    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        bind.exec_driver_sql("DROP TRIGGER IF EXISTS trg_review_approvals_immutable;")
        bind.exec_driver_sql(
            """
            CREATE TRIGGER trg_review_approvals_immutable
            BEFORE UPDATE ON review_approvals
            BEGIN
                SELECT RAISE(ABORT, 'review_approvals rows are immutable');
            END;
            """
        )
        bind.exec_driver_sql("DROP TRIGGER IF EXISTS trg_merge_records_immutable;")
        bind.exec_driver_sql(
            """
            CREATE TRIGGER trg_merge_records_immutable
            BEFORE UPDATE ON merge_records
            BEGIN
                SELECT RAISE(ABORT, 'merge_records rows are immutable');
            END;
            """
        )
    elif bind.dialect.name == "postgresql":
        bind.exec_driver_sql(
            """
            CREATE OR REPLACE FUNCTION vaidh_prevent_review_approvals_update()
            RETURNS trigger
            LANGUAGE plpgsql
            AS $$
            BEGIN
                RAISE EXCEPTION 'review_approvals rows are immutable';
            END;
            $$;
            """
        )
        bind.exec_driver_sql(
            "DROP TRIGGER IF EXISTS trg_review_approvals_immutable ON review_approvals;"
        )
        bind.exec_driver_sql(
            """
            CREATE TRIGGER trg_review_approvals_immutable
            BEFORE UPDATE ON review_approvals
            FOR EACH ROW
            EXECUTE FUNCTION vaidh_prevent_review_approvals_update();
            """
        )
        bind.exec_driver_sql(
            """
            CREATE OR REPLACE FUNCTION vaidh_prevent_merge_records_update()
            RETURNS trigger
            LANGUAGE plpgsql
            AS $$
            BEGIN
                RAISE EXCEPTION 'merge_records rows are immutable';
            END;
            $$;
            """
        )
        bind.exec_driver_sql(
            "DROP TRIGGER IF EXISTS trg_merge_records_immutable ON merge_records;"
        )
        bind.exec_driver_sql(
            """
            CREATE TRIGGER trg_merge_records_immutable
            BEFORE UPDATE ON merge_records
            FOR EACH ROW
            EXECUTE FUNCTION vaidh_prevent_merge_records_update();
            """
        )


def downgrade() -> None:
    with op.batch_alter_table("merge_records") as batch_op:
        batch_op.drop_column("resolution_sha256")

    with op.batch_alter_table("review_approvals") as batch_op:
        batch_op.drop_column("resolved_content_sha256")

    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        bind.exec_driver_sql("DROP TRIGGER IF EXISTS trg_review_approvals_immutable;")
        bind.exec_driver_sql(
            """
            CREATE TRIGGER trg_review_approvals_immutable
            BEFORE UPDATE ON review_approvals
            BEGIN
                SELECT RAISE(ABORT, 'review_approvals rows are immutable');
            END;
            """
        )
        bind.exec_driver_sql("DROP TRIGGER IF EXISTS trg_merge_records_immutable;")
        bind.exec_driver_sql(
            """
            CREATE TRIGGER trg_merge_records_immutable
            BEFORE UPDATE ON merge_records
            BEGIN
                SELECT RAISE(ABORT, 'merge_records rows are immutable');
            END;
            """
        )
    elif bind.dialect.name == "postgresql":
        bind.exec_driver_sql(
            """
            CREATE OR REPLACE FUNCTION vaidh_prevent_review_approvals_update()
            RETURNS trigger
            LANGUAGE plpgsql
            AS $$
            BEGIN
                RAISE EXCEPTION 'review_approvals rows are immutable';
            END;
            $$;
            """
        )
        bind.exec_driver_sql(
            "DROP TRIGGER IF EXISTS trg_review_approvals_immutable ON review_approvals;"
        )
        bind.exec_driver_sql(
            """
            CREATE TRIGGER trg_review_approvals_immutable
            BEFORE UPDATE ON review_approvals
            FOR EACH ROW
            EXECUTE FUNCTION vaidh_prevent_review_approvals_update();
            """
        )
        bind.exec_driver_sql(
            """
            CREATE OR REPLACE FUNCTION vaidh_prevent_merge_records_update()
            RETURNS trigger
            LANGUAGE plpgsql
            AS $$
            BEGIN
                RAISE EXCEPTION 'merge_records rows are immutable';
            END;
            $$;
            """
        )
        bind.exec_driver_sql(
            "DROP TRIGGER IF EXISTS trg_merge_records_immutable ON merge_records;"
        )
        bind.exec_driver_sql(
            """
            CREATE TRIGGER trg_merge_records_immutable
            BEFORE UPDATE ON merge_records
            FOR EACH ROW
            EXECUTE FUNCTION vaidh_prevent_merge_records_update();
            """
        )
