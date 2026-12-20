"""Milestone 4: branching, review requests, approvals, and three-way merge records.

Adds:
- `document_revisions.branch_id` and `document_revisions.second_parent_revision_id`
- `document_branches` (default `main` branch per editable document + named branches)
- `review_requests` (draft -> submitted_for_review -> approved/changes_requested -> merged/superseded)
- `review_comments` (AES-256-GCM encrypted comments tied to exact revision)
- `review_approvals` (immutable partner decision history, encrypted note)
- `merge_records` (immutable three-way merge history, encrypted conflict resolutions)
- SQLite BEFORE UPDATE immutability triggers on `review_approvals` and `merge_records`

Revision ID: 0005_branches_reviews_merges
Revises: 0004_editor_and_revisions
Create Date: 2026-12-19
"""

from __future__ import annotations

from typing import Sequence, Union
import uuid

from alembic import op
import sqlalchemy as sa

revision: str = "0005_branches_reviews_merges"
down_revision: Union[str, None] = "0004_editor_and_revisions"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 1. Create document_branches
    op.create_table(
        "document_branches",
        sa.Column("id", sa.String(length=64), primary_key=True),
        sa.Column(
            "editable_document_id",
            sa.String(length=64),
            sa.ForeignKey("editable_documents.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("firm_id", sa.String(length=64), sa.ForeignKey("firms.id", ondelete="CASCADE"), nullable=False),
        sa.Column("matter_id", sa.String(length=64), sa.ForeignKey("matters.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(length=80), nullable=False),
        sa.Column("name_normalized", sa.String(length=80), nullable=False),
        sa.Column("is_default", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column(
            "base_revision_id",
            sa.String(length=64),
            sa.ForeignKey("document_revisions.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "head_revision_id",
            sa.String(length=64),
            sa.ForeignKey("document_revisions.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("head_revision_number", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="active"),
        sa.Column("created_by", sa.String(length=64), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("editable_document_id", "name_normalized", name="uq_doc_branches_doc_name_norm"),
    )
    op.create_index("ix_document_branches_editable_document_id", "document_branches", ["editable_document_id"])
    op.create_index("ix_document_branches_firm_id", "document_branches", ["firm_id"])
    op.create_index("ix_document_branches_matter_id", "document_branches", ["matter_id"])
    op.create_index("ix_document_branches_base_revision_id", "document_branches", ["base_revision_id"])
    op.create_index("ix_document_branches_head_revision_id", "document_branches", ["head_revision_id"])
    op.create_index("ix_document_branches_status", "document_branches", ["status"])

    # 2. Extend document_revisions with nullable branch_id and second_parent_revision_id.
    # ALTER TABLE ADD COLUMN does not trigger BEFORE UPDATE on SQLite.
    with op.batch_alter_table("document_revisions") as batch_op:
        batch_op.add_column(sa.Column("second_parent_revision_id", sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column("branch_id", sa.String(length=64), nullable=True))
    op.create_index(
        "ix_document_revisions_second_parent_revision_id",
        "document_revisions",
        ["second_parent_revision_id"],
    )
    op.create_index("ix_document_revisions_branch_id", "document_revisions", ["branch_id"])

    # Note: batch_alter_table on SQLite recreates the table and drops triggers.
    # Re-create trg_document_revisions_immutable if absent.
    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        bind.exec_driver_sql("DROP TRIGGER IF EXISTS trg_document_revisions_immutable;")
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

    # 3. Backfill default `main` branch for any existing editable documents.
    docs_table = sa.table(
        "editable_documents",
        sa.column("id", sa.String),
        sa.column("firm_id", sa.String),
        sa.column("matter_id", sa.String),
        sa.column("current_revision_id", sa.String),
        sa.column("current_revision_number", sa.Integer),
        sa.column("created_by", sa.String),
        sa.column("created_at", sa.DateTime),
        sa.column("updated_at", sa.DateTime),
    )
    revs_table = sa.table(
        "document_revisions",
        sa.column("id", sa.String),
        sa.column("editable_document_id", sa.String),
        sa.column("revision_number", sa.Integer),
    )
    branches_table = sa.table(
        "document_branches",
        sa.column("id", sa.String),
        sa.column("editable_document_id", sa.String),
        sa.column("firm_id", sa.String),
        sa.column("matter_id", sa.String),
        sa.column("name", sa.String),
        sa.column("name_normalized", sa.String),
        sa.column("is_default", sa.Boolean),
        sa.column("base_revision_id", sa.String),
        sa.column("head_revision_id", sa.String),
        sa.column("head_revision_number", sa.Integer),
        sa.column("status", sa.String),
        sa.column("created_by", sa.String),
        sa.column("created_at", sa.DateTime),
        sa.column("updated_at", sa.DateTime),
    )

    existing_docs = bind.execute(sa.select(docs_table)).mappings().all()
    for doc in existing_docs:
        if not doc["current_revision_id"]:
            continue
        first_rev = bind.execute(
            sa.select(revs_table.c.id)
            .where(revs_table.c.editable_document_id == doc["id"])
            .order_by(revs_table.c.revision_number.asc())
            .limit(1)
        ).scalar()
        if not first_rev:
            continue
        bind.execute(
            branches_table.insert().values(
                id=str(uuid.uuid4()),
                editable_document_id=doc["id"],
                firm_id=doc["firm_id"],
                matter_id=doc["matter_id"],
                name="main",
                name_normalized="main",
                is_default=True,
                base_revision_id=first_rev,
                head_revision_id=doc["current_revision_id"],
                head_revision_number=doc["current_revision_number"] or 1,
                status="active",
                created_by=doc["created_by"],
                created_at=doc["created_at"],
                updated_at=doc["updated_at"],
            )
        )

    # 4. Create review_requests
    op.create_table(
        "review_requests",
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
            "source_branch_id",
            sa.String(length=64),
            sa.ForeignKey("document_branches.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "target_branch_id",
            sa.String(length=64),
            sa.ForeignKey("document_branches.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "source_revision_id",
            sa.String(length=64),
            sa.ForeignKey("document_revisions.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "target_revision_id",
            sa.String(length=64),
            sa.ForeignKey("document_revisions.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="draft"),
        sa.Column("requested_by", sa.String(length=64), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("summary", sa.String(length=255), nullable=False, server_default=""),
        sa.Column("idempotency_key", sa.String(length=128), nullable=True),
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("decided_by", sa.String(length=64), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "merged_revision_id",
            sa.String(length=64),
            sa.ForeignKey("document_revisions.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("editable_document_id", "idempotency_key", name="uq_review_requests_doc_idempotency"),
    )
    op.create_index("ix_review_requests_editable_document_id", "review_requests", ["editable_document_id"])
    op.create_index("ix_review_requests_firm_id", "review_requests", ["firm_id"])
    op.create_index("ix_review_requests_matter_id", "review_requests", ["matter_id"])
    op.create_index("ix_review_requests_source_branch_id", "review_requests", ["source_branch_id"])
    op.create_index("ix_review_requests_target_branch_id", "review_requests", ["target_branch_id"])
    op.create_index("ix_review_requests_source_revision_id", "review_requests", ["source_revision_id"])
    op.create_index("ix_review_requests_target_revision_id", "review_requests", ["target_revision_id"])
    op.create_index("ix_review_requests_status", "review_requests", ["status"])

    # 5. Create review_comments
    op.create_table(
        "review_comments",
        sa.Column("id", sa.String(length=64), primary_key=True),
        sa.Column(
            "review_request_id",
            sa.String(length=64),
            sa.ForeignKey("review_requests.id", ondelete="CASCADE"),
            nullable=False,
        ),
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
        sa.Column("author_id", sa.String(length=64), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("body_ciphertext_b64", sa.Text(), nullable=False),
        sa.Column("body_nonce_b64", sa.String(length=64), nullable=False),
        sa.Column("body_key_id", sa.String(length=64), nullable=False),
        sa.Column("encryption_algorithm", sa.String(length=32), nullable=False, server_default="AES-256-GCM"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_review_comments_review_request_id", "review_comments", ["review_request_id"])
    op.create_index("ix_review_comments_editable_document_id", "review_comments", ["editable_document_id"])
    op.create_index("ix_review_comments_firm_id", "review_comments", ["firm_id"])
    op.create_index("ix_review_comments_matter_id", "review_comments", ["matter_id"])
    op.create_index("ix_review_comments_revision_id", "review_comments", ["revision_id"])

    # 6. Create review_approvals
    op.create_table(
        "review_approvals",
        sa.Column("id", sa.String(length=64), primary_key=True),
        sa.Column(
            "review_request_id",
            sa.String(length=64),
            sa.ForeignKey("review_requests.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "editable_document_id",
            sa.String(length=64),
            sa.ForeignKey("editable_documents.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("firm_id", sa.String(length=64), sa.ForeignKey("firms.id", ondelete="CASCADE"), nullable=False),
        sa.Column("matter_id", sa.String(length=64), sa.ForeignKey("matters.id", ondelete="CASCADE"), nullable=False),
        sa.Column(
            "source_revision_id",
            sa.String(length=64),
            sa.ForeignKey("document_revisions.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "target_revision_id",
            sa.String(length=64),
            sa.ForeignKey("document_revisions.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("decision", sa.String(length=32), nullable=False),
        sa.Column("reviewer_id", sa.String(length=64), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("note_ciphertext_b64", sa.Text(), nullable=True),
        sa.Column("note_nonce_b64", sa.String(length=64), nullable=True),
        sa.Column("note_key_id", sa.String(length=64), nullable=True),
        sa.Column("encryption_algorithm", sa.String(length=32), nullable=False, server_default="AES-256-GCM"),
        sa.Column("idempotency_key", sa.String(length=128), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("review_request_id", "idempotency_key", name="uq_review_approvals_req_idempotency"),
    )
    op.create_index("ix_review_approvals_review_request_id", "review_approvals", ["review_request_id"])
    op.create_index("ix_review_approvals_editable_document_id", "review_approvals", ["editable_document_id"])
    op.create_index("ix_review_approvals_firm_id", "review_approvals", ["firm_id"])
    op.create_index("ix_review_approvals_matter_id", "review_approvals", ["matter_id"])
    op.create_index("ix_review_approvals_source_revision_id", "review_approvals", ["source_revision_id"])
    op.create_index("ix_review_approvals_target_revision_id", "review_approvals", ["target_revision_id"])

    # 7. Create merge_records
    op.create_table(
        "merge_records",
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
            "source_branch_id",
            sa.String(length=64),
            sa.ForeignKey("document_branches.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "target_branch_id",
            sa.String(length=64),
            sa.ForeignKey("document_branches.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "review_request_id",
            sa.String(length=64),
            sa.ForeignKey("review_requests.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "approval_id",
            sa.String(length=64),
            sa.ForeignKey("review_approvals.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "common_ancestor_revision_id",
            sa.String(length=64),
            sa.ForeignKey("document_revisions.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "source_revision_id",
            sa.String(length=64),
            sa.ForeignKey("document_revisions.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "target_revision_id",
            sa.String(length=64),
            sa.ForeignKey("document_revisions.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "merged_revision_id",
            sa.String(length=64),
            sa.ForeignKey("document_revisions.id", ondelete="RESTRICT"),
            nullable=False,
            unique=True,
        ),
        sa.Column("merged_by", sa.String(length=64), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("conflict_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("resolution_ciphertext_b64", sa.Text(), nullable=True),
        sa.Column("resolution_nonce_b64", sa.String(length=64), nullable=True),
        sa.Column("resolution_key_id", sa.String(length=64), nullable=True),
        sa.Column("encryption_algorithm", sa.String(length=32), nullable=False, server_default="AES-256-GCM"),
        sa.Column("idempotency_key", sa.String(length=128), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("editable_document_id", "idempotency_key", name="uq_merge_records_doc_idempotency"),
    )
    op.create_index("ix_merge_records_editable_document_id", "merge_records", ["editable_document_id"])
    op.create_index("ix_merge_records_firm_id", "merge_records", ["firm_id"])
    op.create_index("ix_merge_records_matter_id", "merge_records", ["matter_id"])
    op.create_index("ix_merge_records_source_branch_id", "merge_records", ["source_branch_id"])
    op.create_index("ix_merge_records_target_branch_id", "merge_records", ["target_branch_id"])
    op.create_index("ix_merge_records_review_request_id", "merge_records", ["review_request_id"])
    op.create_index("ix_merge_records_approval_id", "merge_records", ["approval_id"])

    if bind.dialect.name == "sqlite":
        bind.exec_driver_sql(
            """
            CREATE TRIGGER trg_review_approvals_immutable
            BEFORE UPDATE ON review_approvals
            BEGIN
                SELECT RAISE(ABORT, 'review_approvals rows are immutable');
            END;
            """
        )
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
    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        bind.exec_driver_sql("DROP TRIGGER IF EXISTS trg_merge_records_immutable;")
        bind.exec_driver_sql("DROP TRIGGER IF EXISTS trg_review_approvals_immutable;")
    elif bind.dialect.name == "postgresql":
        bind.exec_driver_sql("DROP TRIGGER IF EXISTS trg_merge_records_immutable ON merge_records;")
        bind.exec_driver_sql("DROP FUNCTION IF EXISTS vaidh_prevent_merge_records_update();")
        bind.exec_driver_sql("DROP TRIGGER IF EXISTS trg_review_approvals_immutable ON review_approvals;")
        bind.exec_driver_sql("DROP FUNCTION IF EXISTS vaidh_prevent_review_approvals_update();")
    op.drop_table("merge_records")
    op.drop_table("review_approvals")
    op.drop_table("review_comments")
    op.drop_table("review_requests")
    with op.batch_alter_table("document_revisions") as batch_op:
        batch_op.drop_index("ix_document_revisions_branch_id")
        batch_op.drop_index("ix_document_revisions_second_parent_revision_id")
        batch_op.drop_column("branch_id")
        batch_op.drop_column("second_parent_revision_id")
    if bind.dialect.name == "sqlite":
        bind.exec_driver_sql("DROP TRIGGER IF EXISTS trg_document_revisions_immutable;")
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
    op.drop_table("document_branches")
