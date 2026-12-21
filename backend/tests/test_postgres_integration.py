"""Real PostgreSQL integration tests (migrations, triggers, transactions, concurrency, authz).

Safety guarantees:
- Only runs when `VAIDH_TEST_POSTGRES_URL` is explicitly set.
- Refuses to run unless the URL is PostgreSQL and the database name clearly identifies
  a dedicated test database (contains `test`).
- Never defaults to production URLs, never falls back to SQLite, and never runs DROP DATABASE.
- Cleans up tables using controlled `TRUNCATE ... CASCADE` only inside the verified test DB.

Provisioning a disposable local cluster (PostgreSQL 17):
    TMP=$(mktemp -d /tmp/vaidh_pg_test_XXXXXX)
    initdb -D "$TMP/data" --auth=trust --username=vaidh_test
    pg_ctl -D "$TMP/data" -o "-p 55432 -k $TMP" -l "$TMP/pg.log" start
    createdb -h localhost -p 55432 -U vaidh_test vaidh_pg_test
    VAIDH_TEST_POSTGRES_URL="postgresql+psycopg://vaidh_test@localhost:55432/vaidh_pg_test" \\
        .venv/bin/pytest tests/test_postgres_integration.py -v
    pg_ctl -D "$TMP/data" stop && rm -rf "$TMP"
"""

from __future__ import annotations

from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import os
from pathlib import Path
import secrets
from threading import Barrier
from unittest.mock import patch
import uuid

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.api.documents import get_storage
from app.config import get_settings
from app.db import create_db_engine, get_db
from app.main import create_app
from app.models.branching import DocumentBranch, MergeRecord, ReviewApproval, ReviewRequest
from app.models.editor import DocumentRevision, EditableDocument
from app.seed import seed_database
from app.services.storage import EncryptedFileStorage

BACKEND_DIR = Path(__file__).resolve().parent.parent
PG_TEST_URL = os.environ.get("VAIDH_TEST_POSTGRES_URL", "").strip()

pytestmark = pytest.mark.skipif(
    not PG_TEST_URL,
    reason="VAIDH_TEST_POSTGRES_URL not set; skipping real PostgreSQL integration tests.",
)


def _validate_safe_test_pg_url(raw_url: str) -> str:
    parsed = make_url(raw_url)
    if not parsed.drivername.startswith("postgresql"):
        raise RuntimeError(f"Expected a PostgreSQL URL, got driver '{parsed.drivername}'.")
    db_name = (parsed.database or "").lower()
    if "test" not in db_name:
        raise RuntimeError(
            f"Refusing to run PostgreSQL integration tests against non-test database '{db_name}'. "
            "Database name must contain 'test'."
        )
    return raw_url


def _run_alembic(url: str, action: str, revision: str) -> None:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", url)
    with patch.dict(os.environ, {"VAIDH_DATABASE_URL": url}):
        if action == "upgrade":
            command.upgrade(cfg, revision)
        elif action == "downgrade":
            command.downgrade(cfg, revision)
        else:
            raise ValueError(f"Unsupported alembic action: {action}")


def _truncate_all(engine: Engine) -> None:
    with engine.begin() as conn:
        tables = conn.execute(
            text(
                """
                SELECT tablename
                FROM pg_tables
                WHERE schemaname = 'public'
                  AND tablename <> 'alembic_version'
                """
            )
        ).scalars().all()
        if tables:
            joined = ", ".join(f'"{t}"' for t in tables)
            conn.execute(text(f"TRUNCATE TABLE {joined} RESTART IDENTITY CASCADE;"))


@pytest.fixture(scope="module")
def pg_url() -> str:
    return _validate_safe_test_pg_url(PG_TEST_URL)


@pytest.fixture(scope="module")
def pg_engine(pg_url: str) -> Generator[Engine, None, None]:
    _run_alembic(pg_url, "upgrade", "head")
    engine = create_db_engine(pg_url)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture()
def pg_session(pg_engine: Engine) -> Generator[Session, None, None]:
    _truncate_all(pg_engine)
    SessionMaker = sessionmaker(bind=pg_engine, autoflush=False, autocommit=False, expire_on_commit=False)
    with SessionMaker() as db:
        seed_database(db, demo_password=get_settings().demo_password)
        yield db


@pytest.fixture()
def pg_storage(tmp_path: Path) -> EncryptedFileStorage:
    return EncryptedFileStorage(
        root_dir=tmp_path / "pg_encrypted_storage",
        key=secrets.token_bytes(32),
        key_id="pg-pytest-key-1",
    )


@pytest.fixture()
def pg_client(
    pg_session: Session,
    pg_storage: EncryptedFileStorage,
) -> Generator[TestClient, None, None]:
    app = create_app()

    def _override_db() -> Generator[Session, None, None]:
        yield pg_session

    def _override_storage() -> EncryptedFileStorage:
        return pg_storage

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_storage] = _override_storage
    with TestClient(app) as client:
        from tests.conftest import attach_csrf_propagation
        attach_csrf_propagation(client)
        yield client
    app.dependency_overrides.clear()


def test_postgres_pool_configuration(pg_engine: Engine) -> None:
    assert pg_engine.dialect.name == "postgresql"
    assert pg_engine.pool._pre_ping is True


def test_postgres_schema_constraints_and_triggers_exist(pg_engine: Engine) -> None:
    with pg_engine.connect() as conn:
        tables = set(
            conn.execute(
                text("SELECT tablename FROM pg_tables WHERE schemaname = 'public';")
            ).scalars().all()
        )
        expected_tables = {
            "firms",
            "users",
            "sessions",
            "matters",
            "documents",
            "editable_documents",
            "document_revisions",
            "document_branches",
            "review_requests",
            "review_approvals",
            "merge_records",
            "ai_requests",
            "ai_suggestions",
        }
        assert expected_tables.issubset(tables)

        triggers = set(
            conn.execute(
                text(
                    """
                    SELECT tgname
                    FROM pg_trigger
                    WHERE NOT tgisinternal;
                    """
                )
            ).scalars().all()
        )
        assert {
            "trg_document_revisions_immutable",
            "trg_review_approvals_immutable",
            "trg_merge_records_immutable",
        }.issubset(triggers)


def test_postgres_migration_downgrade_and_reupgrade_preserves_triggers(pg_url: str, pg_engine: Engine) -> None:
    # Exercise downgrade -> upgrade through 0006 -> 0005 -> 0004 -> head.
    _run_alembic(pg_url, "downgrade", "0005_branches_reviews_merges")
    _run_alembic(pg_url, "downgrade", "0004_editor_and_revisions")
    with pg_engine.connect() as conn:
        triggers_at_0004 = set(
            conn.execute(text("SELECT tgname FROM pg_trigger WHERE NOT tgisinternal;")).scalars().all()
        )
        assert "trg_document_revisions_immutable" in triggers_at_0004
        assert "trg_review_approvals_immutable" not in triggers_at_0004
        assert "trg_merge_records_immutable" not in triggers_at_0004

    _run_alembic(pg_url, "upgrade", "head")
    with pg_engine.connect() as conn:
        triggers_at_head = set(
            conn.execute(text("SELECT tgname FROM pg_trigger WHERE NOT tgisinternal;")).scalars().all()
        )
        assert {
            "trg_document_revisions_immutable",
            "trg_review_approvals_immutable",
            "trg_merge_records_immutable",
        }.issubset(triggers_at_head)


def test_postgres_immutability_triggers_block_raw_updates_for_all_three_tables(
    pg_session: Session,
    pg_engine: Engine,
) -> None:
    now = datetime.now(timezone.utc)
    doc = EditableDocument(
        id="PG-DOC-1",
        firm_id="FIRM-A",
        matter_id="A-ACQ-001",
        title="PG Immutability Check",
        status="draft",
        created_by="A-PARTNER",
        sync_seq=1,
    )
    pg_session.add(doc)
    pg_session.flush()

    rev1 = DocumentRevision(
        id="PG-REV-1",
        editable_document_id=doc.id,
        firm_id="FIRM-A",
        matter_id="A-ACQ-001",
        revision_number=1,
        author_id="A-PARTNER",
        change_summary="initial",
        content_sha256="a" * 64,
        block_count=1,
        content_ciphertext_b64="Y3Q=",
        content_nonce_b64="bm9uY2U=",
        content_key_id="pg-pytest-key-1",
        encryption_algorithm="AES-256-GCM",
        idempotency_key=f"pg-idem-{uuid.uuid4().hex}",
    )
    rev2 = DocumentRevision(
        id="PG-REV-2",
        editable_document_id=doc.id,
        firm_id="FIRM-A",
        matter_id="A-ACQ-001",
        revision_number=2,
        parent_revision_id=rev1.id,
        author_id="A-PARTNER",
        change_summary="branch head",
        content_sha256="b" * 64,
        block_count=1,
        content_ciphertext_b64="Y3Qy",
        content_nonce_b64="bm9uY2Uy",
        content_key_id="pg-pytest-key-1",
        encryption_algorithm="AES-256-GCM",
        idempotency_key=f"pg-idem-{uuid.uuid4().hex}",
    )
    pg_session.add_all([rev1, rev2])
    pg_session.flush()

    main_branch = DocumentBranch(
        id="PG-BR-MAIN",
        editable_document_id=doc.id,
        firm_id="FIRM-A",
        matter_id="A-ACQ-001",
        name="main",
        name_normalized="main",
        is_default=True,
        status="active",
        base_revision_id=rev1.id,
        head_revision_id=rev1.id,
        created_by="A-PARTNER",
    )
    feat_branch = DocumentBranch(
        id="PG-BR-FEAT",
        editable_document_id=doc.id,
        firm_id="FIRM-A",
        matter_id="A-ACQ-001",
        name="feat",
        name_normalized="feat",
        is_default=False,
        status="active",
        base_revision_id=rev1.id,
        head_revision_id=rev2.id,
        created_by="A-EDITOR-1",
    )
    pg_session.add_all([main_branch, feat_branch])
    pg_session.flush()

    review = ReviewRequest(
        id="PG-RR-1",
        editable_document_id=doc.id,
        firm_id="FIRM-A",
        matter_id="A-ACQ-001",
        source_branch_id=feat_branch.id,
        target_branch_id=main_branch.id,
        source_revision_id=rev2.id,
        target_revision_id=rev1.id,
        summary="PG Review",
        status="approved",
        requested_by="A-EDITOR-1",
    )
    pg_session.add(review)
    pg_session.flush()

    approval = ReviewApproval(
        id="PG-APP-1",
        review_request_id=review.id,
        editable_document_id=doc.id,
        firm_id="FIRM-A",
        matter_id="A-ACQ-001",
        source_revision_id=rev2.id,
        target_revision_id=rev1.id,
        reviewer_id="A-PARTNER",
        decision="approved",
        resolved_content_sha256="b" * 64,
        created_at=now,
    )
    pg_session.add(approval)
    pg_session.flush()

    merge = MergeRecord(
        id="PG-MR-1",
        editable_document_id=doc.id,
        firm_id="FIRM-A",
        matter_id="A-ACQ-001",
        review_request_id=review.id,
        approval_id=approval.id,
        source_branch_id=feat_branch.id,
        target_branch_id=main_branch.id,
        common_ancestor_revision_id=rev1.id,
        source_revision_id=rev2.id,
        target_revision_id=rev1.id,
        merged_revision_id=rev2.id,
        merged_by="A-PARTNER",
        idempotency_key=f"pg-merge-{uuid.uuid4().hex}",
        resolution_sha256="b" * 64,
        created_at=now,
    )
    pg_session.add(merge)
    pg_session.commit()

    # Raw SQL UPDATEs must be rejected by PostgreSQL BEFORE UPDATE triggers.
    with pg_engine.connect() as conn:
        for table_sql, expected_msg in [
            ("UPDATE document_revisions SET change_summary = 'tampered' WHERE id = 'PG-REV-1';", "document_revisions rows are immutable"),
            ("UPDATE review_approvals SET decision = 'rejected' WHERE id = 'PG-APP-1';", "review_approvals rows are immutable"),
            ("UPDATE merge_records SET resolution_sha256 = 'c' WHERE id = 'PG-MR-1';", "merge_records rows are immutable"),
        ]:
            trans = conn.begin()
            with pytest.raises(DBAPIError, match=expected_msg):
                conn.execute(text(table_sql))
            trans.rollback()


def test_postgres_transaction_rollback_leaves_no_partial_state(pg_session: Session) -> None:
    doc = EditableDocument(
        id="PG-TX-DOC",
        firm_id="FIRM-A",
        matter_id="A-ACQ-001",
        title="Rollback Check",
        status="draft",
        created_by="A-PARTNER",
        sync_seq=1,
    )
    pg_session.add(doc)
    pg_session.flush()
    # Force an FK violation inside the same transaction.
    pg_session.add(
        DocumentRevision(
            id="PG-TX-REV-BAD",
            editable_document_id="NON-EXISTENT-DOC",
            firm_id="FIRM-A",
            matter_id="A-ACQ-001",
            revision_number=1,
            author_id="A-PARTNER",
            change_summary="bad fk",
            content_sha256="d" * 64,
            block_count=0,
            content_ciphertext_b64="Y3Q=",
            content_nonce_b64="bm9uY2U=",
            content_key_id="pg-pytest-key-1",
            encryption_algorithm="AES-256-GCM",
            idempotency_key="pg-tx-bad",
        )
    )
    with pytest.raises(IntegrityError):
        pg_session.flush()
    pg_session.rollback()
    assert pg_session.get(EditableDocument, "PG-TX-DOC") is None


def test_postgres_concurrent_revision_save_and_authorization(
    pg_client: TestClient,
    pg_engine: Engine,
) -> None:
    # Login as partner and create an editable doc.
    pw = get_settings().demo_password
    assert pg_client.post("/api/v1/auth/login", json={"email": "maya@mehtarao.example", "password": pw}).status_code == 200
    created = pg_client.post(
        "/api/v1/matters/A-ACQ-001/editable-documents",
        json={"title": "PG Concurrent Doc", "blocks": [{"block_id": "b1", "kind": "paragraph", "text": "v1"}]},
    )
    assert created.status_code == 201, created.text
    doc = created.json()
    doc_id = doc["id"]
    base_rev_id = doc["current_revision_id"]

    # Cross-firm user is denied with non-leaking 404.
    pg_client.post("/api/v1/auth/logout")
    assert pg_client.post("/api/v1/auth/login", json={"email": "leena@iyermenon.example", "password": pw}).status_code == 200
    assert pg_client.get(f"/api/v1/editable-documents/{doc_id}").status_code == 404

    # Concurrent CAS save using two independent PostgreSQL sessions/transactions.
    barrier = Barrier(2)

    def _cas_update(new_rev_id: str) -> int:
        LocalSession = sessionmaker(bind=pg_engine, autoflush=False, autocommit=False)
        with LocalSession() as db:
            barrier.wait(timeout=5)
            result = db.execute(
                text(
                    """
                    UPDATE editable_documents
                    SET current_revision_id = :new_rev, sync_seq = sync_seq + 1
                    WHERE id = :doc_id AND current_revision_id = :base_rev
                    """
                ),
                {"new_rev": new_rev_id, "doc_id": doc_id, "base_rev": base_rev_id},
            )
            db.commit()
            return result.rowcount

    # Seed two candidate revision rows first.
    LocalSession = sessionmaker(bind=pg_engine, autoflush=False, autocommit=False)
    with LocalSession() as db:
        for idx, rid in enumerate(("PG-CONC-A", "PG-CONC-B"), start=2):
            db.add(
                DocumentRevision(
                    id=rid,
                    editable_document_id=doc_id,
                    firm_id="FIRM-A",
                    matter_id="A-ACQ-001",
                    revision_number=idx,
                    parent_revision_id=base_rev_id,
                    author_id="A-PARTNER",
                    change_summary=f"conc {rid}",
                    content_sha256=f"{idx}" * 64,
                    block_count=1,
                    content_ciphertext_b64="Y3Q=",
                    content_nonce_b64="bm9uY2U=",
                    content_key_id="pg-pytest-key-1",
                    encryption_algorithm="AES-256-GCM",
                    idempotency_key=f"pg-conc-{rid}",
                )
            )
        db.commit()

    with pg_engine.connect() as conn:
        initial_sync_seq = conn.execute(
            text("SELECT sync_seq FROM editable_documents WHERE id = :id"),
            {"id": doc_id},
        ).scalar_one()

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = sorted(pool.map(_cas_update, ["PG-CONC-A", "PG-CONC-B"]))

    # Exactly one thread wins the CAS update; the other sees rowcount=0 (no silent overwrite).
    assert outcomes == [0, 1]
    with pg_engine.connect() as conn:
        winner = conn.execute(
            text("SELECT current_revision_id, sync_seq FROM editable_documents WHERE id = :id"),
            {"id": doc_id},
        ).one()
        assert winner[0] in {"PG-CONC-A", "PG-CONC-B"}
        assert winner[1] == initial_sync_seq + 1
