"""Tests for source_manifest.json validation, SHA-256 verification, and encrypted DB import."""

import json
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.import_sources import build_verified_import_plan, import_sources_to_workspace
from app.models.document import Document
from app.services.storage import EncryptedFileStorage


def test_authoritative_manifest_hashes_and_matter_mapping() -> None:
    plan = build_verified_import_plan()
    assert len(plan) == 9

    initial = [p for p in plan if p.import_stage == "initial"]
    staged = [p for p in plan if p.import_stage == "staged_replacement"]

    assert len(initial) == 8
    assert len(staged) == 1

    v2 = staged[0]
    assert v2.source_id == "SRC-AGREEMENT"
    assert v2.source_revision == 2
    assert v2.replaces_source_revision == 1
    assert v2.matter_id == "A-ACQ-001"
    assert v2.relative_path == "sources/07_acquisition_agreement_v2.docx"

    by_matter: dict[str, set[str]] = {}
    for item in initial:
        by_matter.setdefault(item.matter_id, set()).add(item.source_id)

    assert by_matter["A-ACQ-001"] == {
        "SRC-AGREEMENT",
        "SRC-TERMS",
        "SRC-CLIENT-NOTE",
        "SRC-DILIGENCE",
        "SRC-AMENDMENTS",
        "SRC-CLOSING",
    }
    assert by_matter["A-RESTRICTED-002"] == {"SRC-ARAVALI-BRIEF"}
    assert by_matter["B-MATTER-001"] == {"SRC-MALABAR-AGREEMENT"}


def test_import_plan_rejects_tampered_sha256(tmp_path: Path) -> None:
    src_dir = tmp_path / "sources"
    src_dir.mkdir()
    sample = src_dir / "doc.txt"
    sample.write_text("original content", encoding="utf-8")

    manifest = {
        "logical_source_revisions": [
            {
                "source_id": "SRC-TEST",
                "source_revision": 1,
                "replaces_source_revision": None,
                "firm_id": "FIRM-A",
                "matter_id": "A-ACQ-001",
                "files": [{"path": "sources/doc.txt", "sha256": "0" * 64}],
            }
        ]
    }
    (tmp_path / "source_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        build_verified_import_plan(tmp_path)


def test_encrypted_db_import_is_idempotent_and_keeps_v2_staged(
    db_session: Session,
    test_storage: EncryptedFileStorage,
) -> None:
    first = import_sources_to_workspace(db_session, test_storage)
    assert first == {"imported_active": 8, "imported_staged": 1, "skipped": 0, "total_manifest": 9}

    second = import_sources_to_workspace(db_session, test_storage)
    assert second == {"imported_active": 0, "imported_staged": 0, "skipped": 9, "total_manifest": 9}

    assert db_session.scalar(select(func.count()).select_from(Document)) == 9

    v1 = db_session.scalar(
        select(Document).where(Document.source_id == "SRC-AGREEMENT", Document.source_revision == 1)
    )
    v2 = db_session.scalar(
        select(Document).where(Document.source_id == "SRC-AGREEMENT", Document.source_revision == 2)
    )
    assert v1 is not None and v1.status == "active"
    assert v2 is not None and v2.status == "staged_replacement"
    assert v2.replaces_source_revision == 1
