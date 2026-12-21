"""Safe, idempotent migration of existing encrypted `.enc` files into `document_blobs`.

Copies raw AES-256-GCM ciphertext bytes WITHOUT decrypting or re-encrypting,
preserving exact storage keys, nonces, key IDs, AAD bindings, and checksums.
Original filesystem files are NEVER deleted.

Usage:
    python -m app.migrate_blobs_to_db --dry-run
    python -m app.migrate_blobs_to_db
"""

from __future__ import annotations

import argparse
import hashlib
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import SessionLocal
from app.models.document import Document, DocumentBlob


def _safe_blob_path(storage_root: Path, storage_key: str) -> Path | None:
    if not storage_key or "/" in storage_key or "\\" in storage_key or ".." in storage_key:
        return None
    candidate = (storage_root / storage_key).resolve()
    if not candidate.is_relative_to(storage_root.resolve()):
        return None
    return candidate


def migrate_filesystem_blobs_to_db(
    db: Session,
    *,
    storage_root: str | Path | None = None,
    dry_run: bool = False,
) -> dict[str, object]:
    """Copy encrypted blobs from `storage_root` into `document_blobs` without deleting sources."""
    settings = get_settings()
    root = Path(storage_root or settings.storage_root).expanduser().resolve()

    docs = list(db.scalars(select(Document).order_by(Document.created_at.asc())).all())
    migrated = 0
    already_present = 0
    missing_sources: list[str] = []
    invalid_sources: list[str] = []

    for doc in docs:
        existing = db.get(DocumentBlob, doc.storage_key)
        if existing is not None:
            already_present += 1
            continue

        src_path = _safe_blob_path(root, doc.storage_key)
        if src_path is None:
            invalid_sources.append(doc.id)
            continue
        if not src_path.is_file():
            missing_sources.append(doc.id)
            continue

        ciphertext = src_path.read_bytes()
        if not ciphertext:
            invalid_sources.append(doc.id)
            continue
        ciphertext_sha256 = hashlib.sha256(ciphertext).hexdigest()

        if dry_run:
            migrated += 1
            continue

        blob = DocumentBlob(
            storage_key=doc.storage_key,
            document_id=doc.id,
            firm_id=doc.firm_id,
            matter_id=doc.matter_id,
            ciphertext=ciphertext,
            ciphertext_size_bytes=len(ciphertext),
            ciphertext_sha256=ciphertext_sha256,
        )
        try:
            db.add(blob)
            db.flush()
            # Re-read and verify stored ciphertext hash matches source before committing.
            stored = db.get(DocumentBlob, doc.storage_key)
            if (
                stored is None
                or len(stored.ciphertext) != len(ciphertext)
                or hashlib.sha256(bytes(stored.ciphertext)).hexdigest() != ciphertext_sha256
            ):
                raise RuntimeError(f"Post-write ciphertext verification failed for document {doc.id}.")
            db.commit()
            migrated += 1
        except Exception:
            db.rollback()
            raise

    return {
        "dry_run": dry_run,
        "total_documents": len(docs),
        "migrated": migrated,
        "already_present": already_present,
        "missing_count": len(missing_sources),
        "missing_document_ids": missing_sources,
        "invalid_count": len(invalid_sources),
        "invalid_document_ids": invalid_sources,
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Idempotently copy existing encrypted `.enc` blobs into PostgreSQL `document_blobs`."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Inspect and report what would be migrated without writing to the database.",
    )
    parser.add_argument(
        "--storage-root",
        default=None,
        help="Override source directory containing `.enc` files (defaults to VAIDH_STORAGE_ROOT).",
    )
    args = parser.parse_args()

    with SessionLocal() as db:
        result = migrate_filesystem_blobs_to_db(
            db,
            storage_root=args.storage_root,
            dry_run=args.dry_run,
        )
    print(f"Blob migration summary: {result}")


if __name__ == "__main__":
    main()
