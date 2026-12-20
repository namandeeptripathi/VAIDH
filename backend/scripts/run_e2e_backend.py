"""Isolated disposable backend server for Playwright E2E tests.

Guarantees:
- Never reads, modifies, or deletes `backend/vaidh.db` or `~/.vaidh/`.
- Verifies disposable paths resolve strictly inside a freshly created temp dir.
- Removes ONLY the temp directory it created on exit (SIGTERM/SIGINT/atexit).
- Uses an ephemeral in-memory AES-256-GCM key and VAIDH_ENV=test.
"""

from __future__ import annotations

import atexit
import base64
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import signal
import sys
import tempfile
import uuid

BACKEND_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = BACKEND_DIR.parent
DEV_DB_PATH = (BACKEND_DIR / "vaidh.db").resolve()
DEV_STORAGE_ROOT = (Path.home() / ".vaidh").resolve()

E2E_HOST = "127.0.0.1"
E2E_PORT = int(os.environ.get("VAIDH_E2E_BACKEND_PORT", "8100"))
E2E_FRONTEND_ORIGIN = os.environ.get("VAIDH_E2E_FRONTEND_ORIGIN", "http://localhost:3100")
E2E_PASSWORD = os.environ.get("VAIDH_E2E_PASSWORD", "vaidh-local-demo-pass")

E2E_DOC_ID = "E2E-DOC-001"
E2E_MATTER_ID = "A-ACQ-001"
E2E_FIRM_ID = "FIRM-A"
E2E_CREATOR_ID = "A-PARTNER"


def _assert_disposable_path(target: Path, expected_parent: Path) -> None:
    resolved = target.resolve()
    parent_resolved = expected_parent.resolve()
    if not resolved.is_relative_to(parent_resolved):
        raise RuntimeError(f"Refusing to use non-disposable path outside {parent_resolved}: {resolved}")
    if resolved == DEV_DB_PATH or resolved == DEV_STORAGE_ROOT or resolved.is_relative_to(DEV_STORAGE_ROOT):
        raise RuntimeError(f"Refusing to touch development database or storage: {resolved}")


def _cleanup_dir(tmp_dir: Path, system_tmp: Path) -> None:
    try:
        resolved = tmp_dir.resolve()
        if (
            resolved.is_relative_to(system_tmp.resolve())
            and resolved.name.startswith("vaidh_e2e_")
            and resolved != DEV_STORAGE_ROOT
            and not resolved.is_relative_to(DEV_STORAGE_ROOT)
            and resolved != DEV_DB_PATH
        ):
            shutil.rmtree(resolved, ignore_errors=True)
    except OSError:
        pass


def _seed_controlled_editable_document(db_session, storage) -> None:
    from app.models.branching import DocumentBranch
    from app.models.editor import DocumentRevision, EditableDocument

    if db_session.get(EditableDocument, E2E_DOC_ID) is not None:
        return

    doc_id = E2E_DOC_ID
    rev_id = "E2E-REV-001"
    branch_id = "E2E-BRANCH-MAIN"
    content = {
        "blocks": [
            {
                "block_id": "e2e_h1",
                "kind": "heading",
                "level": 1,
                "text": "Initial E2E Agreement Heading",
            },
            {
                "block_id": "e2e_p1",
                "kind": "paragraph",
                "level": None,
                "text": "Original confidentiality clause text for automated verification.",
            },
        ]
    }
    canonical_json = json.dumps(content, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    content_sha = hashlib.sha256(canonical_json.encode("utf-8")).hexdigest()
    aad = f"document_revision:{rev_id}:{doc_id}:{E2E_MATTER_ID}:{E2E_FIRM_ID}"
    enc = storage.encrypt_scoped_text(canonical_json, aad=aad)

    editable_doc = EditableDocument(
        id=doc_id,
        firm_id=E2E_FIRM_ID,
        matter_id=E2E_MATTER_ID,
        title="E2E Master Services Agreement",
        status="draft",
        created_by=E2E_CREATOR_ID,
        sync_seq=1,
    )
    db_session.add(editable_doc)
    db_session.flush()

    rev = DocumentRevision(
        id=rev_id,
        editable_document_id=doc_id,
        firm_id=E2E_FIRM_ID,
        matter_id=E2E_MATTER_ID,
        revision_number=1,
        parent_revision_id=None,
        author_id=E2E_CREATOR_ID,
        change_summary="Initial seeded E2E revision",
        content_sha256=content_sha,
        block_count=len(content["blocks"]),
        content_ciphertext_b64=enc.ciphertext_b64,
        content_nonce_b64=enc.nonce_b64,
        content_key_id=enc.key_id,
        encryption_algorithm=enc.algorithm,
        idempotency_key=f"e2e-seed-{uuid.uuid4().hex}",
    )
    db_session.add(rev)
    db_session.flush()

    editable_doc.current_revision_id = rev_id
    branch = DocumentBranch(
        id=branch_id,
        editable_document_id=doc_id,
        firm_id=E2E_FIRM_ID,
        matter_id=E2E_MATTER_ID,
        name="main",
        name_normalized="main",
        is_default=True,
        status="active",
        base_revision_id=rev_id,
        head_revision_id=rev_id,
        created_by=E2E_CREATOR_ID,
    )
    db_session.add(branch)
    db_session.commit()


def main() -> None:
    system_tmp = Path(tempfile.gettempdir()).resolve()
    tmp_dir = Path(tempfile.mkdtemp(prefix="vaidh_e2e_")).resolve()
    db_path = tmp_dir / "e2e_vaidh.db"
    storage_root = tmp_dir / "storage"

    _assert_disposable_path(tmp_dir, system_tmp)
    _assert_disposable_path(db_path, tmp_dir)
    _assert_disposable_path(storage_root, tmp_dir)
    storage_root.mkdir(parents=True, exist_ok=True)

    atexit.register(_cleanup_dir, tmp_dir, system_tmp)

    def _handle_term(_signum, _frame) -> None:
        _cleanup_dir(tmp_dir, system_tmp)
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, _handle_term)
    signal.signal(signal.SIGINT, _handle_term)

    ephemeral_key_b64 = base64.b64encode(secrets.token_bytes(32)).decode("ascii")
    os.environ["VAIDH_ENV"] = "test"
    os.environ["VAIDH_DATABASE_URL"] = f"sqlite:///{db_path}"
    os.environ["VAIDH_FRONTEND_ORIGIN"] = E2E_FRONTEND_ORIGIN
    os.environ["VAIDH_SESSION_COOKIE_SECURE"] = "false"
    os.environ["VAIDH_DEMO_PASSWORD"] = E2E_PASSWORD
    os.environ["VAIDH_STORAGE_ROOT"] = str(storage_root)
    os.environ["VAIDH_STORAGE_KEY_B64"] = ephemeral_key_b64
    os.environ["VAIDH_STORAGE_KEY_ID"] = "e2e-test-key-1"

    sys.path.insert(0, str(BACKEND_DIR))

    from alembic import command
    from alembic.config import Config
    import uvicorn

    from app.db import SessionLocal
    from app.seed import seed_database
    from app.services.storage import EncryptedFileStorage

    alembic_cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    alembic_cfg.set_main_option("sqlalchemy.url", os.environ["VAIDH_DATABASE_URL"])
    alembic_cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    command.upgrade(alembic_cfg, "head")

    storage = EncryptedFileStorage()
    with SessionLocal() as db:
        seed_database(db, demo_password=E2E_PASSWORD)
        _seed_controlled_editable_document(db, storage)

    uvicorn.run(
        "app.main:app",
        host=E2E_HOST,
        port=E2E_PORT,
        log_level="warning",
    )


if __name__ == "__main__":
    main()
