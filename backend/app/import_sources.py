"""Repeatable validation and encrypted workspace importer for supplied source documents.

Reads `sample_data/source_manifest.json`, verifies every file exists and matches its
authoritative SHA-256 hash, preserves originals unchanged, and separates:
- initial imports (`status="active"`): 6 Sahyadri docs -> `A-ACQ-001`,
  Aravali brief -> `A-RESTRICTED-002`, Malabar agreement -> `B-MATTER-001`.
- staged replacement sources (`status="staged_replacement"`): `SRC-AGREEMENT` v2
  (`07_acquisition_agreement_v2.docx`), kept separate so it never silently overwrites
  v1 or redirects existing citations.

Usage:
    python -m app.import_sources               # Read-only manifest & SHA-256 verification
    python -m app.import_sources --import-db   # Idempotently encrypt & import into workspace DB
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
from typing import Literal
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import SessionLocal
from app.models.document import Document
from app.models.matter import Matter
from app.security.audit import record_audit_event
from app.services.extraction import extract_text_from_bytes
from app.services.storage import EncryptedFileStorage, blob_mutation_lock, generate_key_file
from app.services.validation import validate_upload_bytes

ImportStage = Literal["initial", "staged_replacement"]


@dataclass(frozen=True)
class VerifiedSourceFile:
    source_id: str
    source_revision: int
    replaces_source_revision: int | None
    firm_id: str
    matter_id: str
    relative_path: str
    expected_sha256: str
    actual_sha256: str
    size_bytes: int
    import_stage: ImportStage


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def build_verified_import_plan(sample_data_dir: str | Path | None = None) -> list[VerifiedSourceFile]:
    """Validate `source_manifest.json` and SHA-256 hashes without mutating originals."""
    settings = get_settings()
    base_dir = Path(sample_data_dir) if sample_data_dir else Path(settings.seed_data_path).parent
    manifest_path = base_dir / "source_manifest.json"
    if not manifest_path.is_file():
        raise FileNotFoundError(f"source_manifest.json not found at {manifest_path}")

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    revisions = manifest.get("logical_source_revisions")
    if not isinstance(revisions, list) or not revisions:
        raise ValueError("source_manifest.json is missing logical_source_revisions")

    verified: list[VerifiedSourceFile] = []
    for entry in revisions:
        source_id = entry["source_id"]
        source_revision = int(entry["source_revision"])
        replaces = entry.get("replaces_source_revision")
        firm_id = entry["firm_id"]
        matter_id = entry["matter_id"]
        stage: ImportStage = "staged_replacement" if replaces is not None else "initial"

        files = entry.get("files", [])
        if not files:
            raise ValueError(f"No files declared for {source_id} rev {source_revision}")

        for f in files:
            rel_path = f["path"]
            expected = f["sha256"].lower()
            full_path = (base_dir / rel_path).resolve()
            if not full_path.is_relative_to(base_dir.resolve()):
                raise ValueError(f"Path traversal rejected in manifest: {rel_path}")
            if not full_path.is_file():
                raise FileNotFoundError(f"Source file missing: {full_path}")

            actual = _sha256_file(full_path)
            if actual != expected:
                raise ValueError(
                    f"SHA-256 mismatch for {rel_path}: expected {expected}, got {actual}"
                )

            verified.append(
                VerifiedSourceFile(
                    source_id=source_id,
                    source_revision=source_revision,
                    replaces_source_revision=int(replaces) if replaces is not None else None,
                    firm_id=firm_id,
                    matter_id=matter_id,
                    relative_path=rel_path,
                    expected_sha256=expected,
                    actual_sha256=actual,
                    size_bytes=full_path.stat().st_size,
                    import_stage=stage,
                )
            )
    return verified


def import_sources_to_workspace(
    db: Session,
    storage: EncryptedFileStorage,
    *,
    sample_data_dir: str | Path | None = None,
    imported_by_user_id: str | None = None,
) -> dict[str, int]:
    """Idempotently encrypt and import verified assignment sources into the DB."""
    settings = get_settings()
    base_dir = Path(sample_data_dir) if sample_data_dir else Path(settings.seed_data_path).parent
    plan = build_verified_import_plan(base_dir)

    imported_active = 0
    imported_staged = 0
    skipped = 0

    for item in plan:
        matter = db.get(Matter, item.matter_id)
        if not matter or matter.firm_id != item.firm_id:
            raise ValueError(
                f"Matter {item.matter_id} missing or does not belong to {item.firm_id}."
            )

        existing = db.scalar(
            select(Document).where(
                Document.matter_id == item.matter_id,
                Document.source_id == item.source_id,
                Document.source_revision == item.source_revision,
            )
        )
        if existing is not None:
            skipped += 1
            continue

        full_path = (base_dir / item.relative_path).resolve()
        raw_bytes = full_path.read_bytes()
        validated = validate_upload_bytes(
            raw_bytes,
            filename=full_path.name,
            max_upload_bytes=settings.max_upload_bytes,
        )
        if validated.sha256_checksum != item.expected_sha256:
            raise ValueError(f"Checksum mismatch during import for {item.relative_path}")

        extraction = extract_text_from_bytes(raw_bytes, validated.detected_file_type)
        doc_id = str(uuid.uuid4())
        doc_status = "staged_replacement" if item.import_stage == "staged_replacement" else "active"

        if storage.backend == "database":
            try:
                stored = storage.put_bytes(
                    raw_bytes,
                    document_id=doc_id,
                    matter_id=item.matter_id,
                    firm_id=item.firm_id,
                    db=db,
                )
                enc_text = (
                    storage.encrypt_text(
                        extraction.text,
                        document_id=doc_id,
                        matter_id=item.matter_id,
                        firm_id=item.firm_id,
                    )
                    if extraction.status == "indexed" and extraction.text
                    else None
                )
                doc = Document(
                    id=doc_id,
                    firm_id=item.firm_id,
                    matter_id=item.matter_id,
                    folder_id=None,
                    original_filename=validated.normalized_filename,
                    display_name=validated.normalized_filename,
                    storage_key=stored.storage_key,
                    declared_mime_type=validated.detected_mime_type,
                    detected_mime_type=validated.detected_mime_type,
                    detected_file_type=validated.detected_file_type,
                    size_bytes=stored.size_bytes,
                    sha256_checksum=stored.sha256_checksum,
                    encryption_algorithm=stored.algorithm,
                    encryption_key_id=stored.key_id,
                    encryption_nonce_b64=stored.nonce_b64,
                    status=doc_status,
                    source_id=item.source_id,
                    source_revision=item.source_revision,
                    replaces_source_revision=item.replaces_source_revision,
                    source_relative_path=item.relative_path,
                    extraction_status=extraction.status,
                    extracted_text_ciphertext_b64=enc_text.ciphertext_b64 if enc_text else None,
                    extracted_text_nonce_b64=enc_text.nonce_b64 if enc_text else None,
                    extracted_text_key_id=enc_text.key_id if enc_text else None,
                    extraction_error=extraction.error_code,
                    uploaded_by=imported_by_user_id,
                )
                db.add(doc)
                db.flush()
                storage.attach_document(stored.storage_key, doc.id, db)
                record_audit_event(
                    db,
                    actor_user_id=imported_by_user_id,
                    firm_id=item.firm_id,
                    matter_id=item.matter_id,
                    action="source.imported",
                    target_type="document",
                    target_id=doc_id,
                    outcome="succeeded",
                    metadata={
                        "source_id": item.source_id,
                        "source_revision": item.source_revision,
                        "status": doc_status,
                    },
                )
                db.commit()
            except Exception:
                db.rollback()
                raise
        else:
            with blob_mutation_lock(storage.root_dir, exclusive=False):
                stored = storage.put_bytes(
                    raw_bytes,
                    document_id=doc_id,
                    matter_id=item.matter_id,
                    firm_id=item.firm_id,
                )
                enc_text = (
                    storage.encrypt_text(
                        extraction.text,
                        document_id=doc_id,
                        matter_id=item.matter_id,
                        firm_id=item.firm_id,
                    )
                    if extraction.status == "indexed" and extraction.text
                    else None
                )
                try:
                    doc = Document(
                        id=doc_id,
                        firm_id=item.firm_id,
                        matter_id=item.matter_id,
                        folder_id=None,
                        original_filename=validated.normalized_filename,
                        display_name=validated.normalized_filename,
                        storage_key=stored.storage_key,
                        declared_mime_type=validated.detected_mime_type,
                        detected_mime_type=validated.detected_mime_type,
                        detected_file_type=validated.detected_file_type,
                        size_bytes=stored.size_bytes,
                        sha256_checksum=stored.sha256_checksum,
                        encryption_algorithm=stored.algorithm,
                        encryption_key_id=stored.key_id,
                        encryption_nonce_b64=stored.nonce_b64,
                        status=doc_status,
                        source_id=item.source_id,
                        source_revision=item.source_revision,
                        replaces_source_revision=item.replaces_source_revision,
                        source_relative_path=item.relative_path,
                        extraction_status=extraction.status,
                        extracted_text_ciphertext_b64=enc_text.ciphertext_b64 if enc_text else None,
                        extracted_text_nonce_b64=enc_text.nonce_b64 if enc_text else None,
                        extracted_text_key_id=enc_text.key_id if enc_text else None,
                        extraction_error=extraction.error_code,
                        uploaded_by=imported_by_user_id,
                    )
                    db.add(doc)
                    record_audit_event(
                        db,
                        actor_user_id=imported_by_user_id,
                        firm_id=item.firm_id,
                        matter_id=item.matter_id,
                        action="source.imported",
                        target_type="document",
                        target_id=doc_id,
                        outcome="succeeded",
                        metadata={
                            "source_id": item.source_id,
                            "source_revision": item.source_revision,
                            "status": doc_status,
                        },
                    )
                    db.commit()
                except Exception:
                    db.rollback()
                    storage.delete(stored.storage_key)
                    raise

        if doc_status == "staged_replacement":
            imported_staged += 1
        else:
            imported_active += 1

    return {
        "imported_active": imported_active,
        "imported_staged": imported_staged,
        "skipped": skipped,
        "total_manifest": len(plan),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Verify or import VAIDH supplied source files.")
    parser.add_argument(
        "--import-db",
        action="store_true",
        help="Encrypt and import verified sources into the configured database.",
    )
    args = parser.parse_args()

    plan = build_verified_import_plan()
    initial = [p for p in plan if p.import_stage == "initial"]
    staged = [p for p in plan if p.import_stage == "staged_replacement"]
    print(f"Verified {len(plan)} source files ({len(initial)} initial, {len(staged)} staged replacement).")
    for item in plan:
        print(
            f"  [{item.import_stage}] {item.matter_id} | {item.source_id} v{item.source_revision} "
            f"| {item.relative_path} ({item.size_bytes} bytes) sha256={item.actual_sha256[:12]}..."
        )

    if args.import_db:
        key_path = Path(get_settings().storage_key_file).expanduser()
        if not get_settings().storage_key_b64 and not key_path.is_file():
            generate_key_file(key_path)
            print(f"Generated local storage key at {key_path} (mode 0600)")
        storage = EncryptedFileStorage()
        with SessionLocal() as db:
            result = import_sources_to_workspace(db, storage)
        print(f"Import complete: {result}")


if __name__ == "__main__":
    main()
