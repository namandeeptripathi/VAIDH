"""Evaluation tests against the real supplied sample_data/sources/ documents."""

from __future__ import annotations

from pathlib import Path
import uuid

from sqlalchemy.orm import Session

from app.ai.context_builder import build_ai_context
from app.ai.guardrails import validate_ai_result
from app.ai.providers.local_deterministic import (
    LocalDeterministicAIProvider,
    extract_currency_mentions,
)
from app.models.document import Document
from app.models.editor import DocumentRevision, EditableDocument
from app.services.branching import ensure_default_branch
from app.services.editor import convert_source_bytes_to_structured_content, encrypt_revision_content
from app.services.extraction import extract_text_from_bytes
from app.services.storage import EncryptedFileStorage

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
SOURCES_DIR = REPO_ROOT / "sample_data" / "sources"


def _store_source(
    db: Session,
    storage: EncryptedFileStorage,
    *,
    filename: str,
    firm_id: str,
    matter_id: str,
    source_id: str,
    source_revision: int,
    status: str = "active",
    replaces_source_revision: int | None = None,
) -> tuple[Document, bytes]:
    raw = (SOURCES_DIR / filename).read_bytes()
    ext = Path(filename).suffix.lstrip(".").lower()
    doc_id = f"doc_{uuid.uuid4().hex[:12]}"
    meta = storage.put_bytes(raw, document_id=doc_id, matter_id=matter_id, firm_id=firm_id)
    extracted = extract_text_from_bytes(raw, ext)
    enc_text = storage.encrypt_text(extracted.text, document_id=doc_id, matter_id=matter_id, firm_id=firm_id)
    doc = Document(
        id=doc_id,
        firm_id=firm_id,
        matter_id=matter_id,
        original_filename=filename,
        display_name=filename,
        storage_key=meta.storage_key,
        detected_mime_type="application/pdf" if ext == "pdf" else "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        detected_file_type=ext,
        size_bytes=meta.size_bytes,
        sha256_checksum=meta.sha256_checksum,
        encryption_algorithm=meta.algorithm,
        encryption_key_id=meta.key_id,
        encryption_nonce_b64=meta.nonce_b64,
        status=status,
        source_id=source_id,
        source_revision=source_revision,
        replaces_source_revision=replaces_source_revision,
        extraction_status=extracted.status,
        extracted_text_ciphertext_b64=enc_text.ciphertext_b64,
        extracted_text_nonce_b64=enc_text.nonce_b64,
        extracted_text_key_id=enc_text.key_id,
    )
    db.add(doc)
    db.flush()
    return doc, raw


def _make_editable_from_source(
    db: Session,
    storage: EncryptedFileStorage,
    src: Document,
    raw: bytes,
):
    content = convert_source_bytes_to_structured_content(src, raw)
    edoc_id = f"edoc_{uuid.uuid4().hex[:12]}"
    rev_id = f"rev_{uuid.uuid4().hex[:12]}"
    _, digest, enc = encrypt_revision_content(
        storage,
        revision_id=rev_id,
        editable_document_id=edoc_id,
        matter_id=src.matter_id,
        firm_id=src.firm_id,
        content=content,
    )
    edoc = EditableDocument(
        id=edoc_id,
        firm_id=src.firm_id,
        matter_id=src.matter_id,
        source_document_id=src.id,
        title=src.display_name,
        status="active",
        current_revision_id=rev_id,
        current_revision_number=1,
    )
    db.add(edoc)
    db.flush()
    rev = DocumentRevision(
        id=rev_id,
        editable_document_id=edoc_id,
        firm_id=src.firm_id,
        matter_id=src.matter_id,
        revision_number=1,
        author_id="A-PARTNER",
        change_summary="Imported v1",
        content_sha256=digest,
        block_count=len(content.blocks),
        content_ciphertext_b64=enc.ciphertext_b64,
        content_nonce_b64=enc.nonce_b64,
        content_key_id=enc.key_id,
        encryption_algorithm=enc.algorithm,
    )
    db.add(rev)
    db.flush()
    branch = ensure_default_branch(db, edoc)
    assert branch is not None
    db.commit()
    return edoc, branch, rev


def test_indian_currency_parsing() -> None:
    mentions = extract_currency_mentions(
        "Dispute INR 18,75,000; ceiling INR 12,50,000; batch INR 1,80,000; review INR 2,10,000; cap INR 3,000,000."
    )
    by_amount = {m["amount"]: m for m in mentions}
    assert by_amount[1875000]["format"] == "indian_lakh_crore"
    assert by_amount[1250000]["format"] == "indian_lakh_crore"
    assert by_amount[180000]["format"] == "indian_lakh_crore"
    assert by_amount[210000]["format"] == "indian_lakh_crore"
    assert by_amount[3000000]["format"] == "standard"


def test_sample_docs_issues_dedup_missing_vs_unknown_bilingual_and_superseded(
    db_session: Session,
    test_storage: EncryptedFileStorage,
) -> None:
    v1_doc, v1_raw = _store_source(
        db_session, test_storage,
        filename="01_acquisition_agreement_v1.docx",
        firm_id="FIRM-A", matter_id="A-ACQ-001", source_id="SRC-AGREEMENT", source_revision=1,
    )
    _store_source(
        db_session, test_storage,
        filename="02_commercial_terms.pdf",
        firm_id="FIRM-A", matter_id="A-ACQ-001", source_id="SRC-TERMS", source_revision=1,
    )
    _store_source(
        db_session, test_storage,
        filename="03_bilingual_client_note.docx",
        firm_id="FIRM-A", matter_id="A-ACQ-001", source_id="SRC-CLIENT-NOTE", source_revision=1,
    )
    _store_source(
        db_session, test_storage,
        filename="04_due_diligence_note.pdf",
        firm_id="FIRM-A", matter_id="A-ACQ-001", source_id="SRC-DILIGENCE", source_revision=1,
    )
    _store_source(
        db_session, test_storage,
        filename="05_requested_amendments.docx",
        firm_id="FIRM-A", matter_id="A-ACQ-001", source_id="SRC-AMENDMENTS", source_revision=1,
    )
    v2_doc, _ = _store_source(
        db_session, test_storage,
        filename="07_acquisition_agreement_v2.docx",
        firm_id="FIRM-A", matter_id="A-ACQ-001", source_id="SRC-AGREEMENT", source_revision=2,
        status="staged_replacement", replaces_source_revision=1,
    )
    edoc, branch, rev = _make_editable_from_source(db_session, test_storage, v1_doc, v1_raw)

    ctx = build_ai_context(
        db_session, test_storage,
        firm_id="FIRM-A", matter_id="A-ACQ-001", user_id="A-PARTNER", authorized_role="partner",
        editable_doc=edoc, branch=branch, base_revision=rev,
        action="identify_issues", selected_block_ids=[], case_instruction_ids=[], source_document_ids=[],
    )
    out = LocalDeterministicAIProvider().execute("identify_issues", ctx)
    validated = validate_ai_result("identify_issues", out.result, ctx)

    by_key = {i["finding_key"]: i for i in validated["issues"]}

    # Duplicate findings grouped under canonical keys
    assert "effective_date_conflict" in by_key
    assert set(by_key["effective_date_conflict"]["source_conflicts"]) >= {"15 June 2027", "1 July 2027"}

    assert "liability_cap_conflict" in by_key
    assert any("3,000,000" in v for v in by_key["liability_cap_conflict"]["source_conflicts"])
    assert any("5,000,000" in v for v in by_key["liability_cap_conflict"]["source_conflicts"])
    assert any("4,000,000" in v for v in by_key["liability_cap_conflict"]["source_conflicts"])

    # Missing vs unknown notice period (never fabricated as 0 days!)
    import re
    assert "missing_notice_period_in_draft" in by_key
    assert by_key["missing_notice_period_in_draft"]["epistemic_status"] == "missing_term"
    assert by_key["missing_notice_period_in_draft"]["values_found"] == []
    assert "notice_period_unknown" in by_key
    assert by_key["notice_period_unknown"]["epistemic_status"] == "unknown"
    assert by_key["notice_period_unknown"]["values_found"] == [{"status": "unknown"}]
    assert not re.search(r"\bnotice\s+period\b.{0,30}\b0\s*(calendar\s+)?days?\b", str(validated), re.IGNORECASE)

    # Confidentiality duration kept separate from notice period
    assert any("three years" in f.lower() for f in validated["source_facts"])

    # Superseded source provenance detected
    assert "superseded_source_SRC-AGREEMENT" in by_key
    assert by_key["superseded_source_SRC-AGREEMENT"]["evidence"][0]["superseded"] is True
    assert by_key["superseded_source_SRC-AGREEMENT"]["evidence"][0]["source_revision"] == 1

    # Bilingual Hindi/English exact preservation check
    sum_out = LocalDeterministicAIProvider().execute("summarize_document", ctx)
    sum_val = validate_ai_result("summarize_document", sum_out.result, ctx)
    assert any("सूचना की अवधि अभी तय नहीं हुई है।" in line for line in sum_val["preserved_bilingual_lines"])

    # Clause reordering detection V1 -> V2
    cmp_ctx = build_ai_context(
        db_session, test_storage,
        firm_id="FIRM-A", matter_id="A-ACQ-001", user_id="A-PARTNER", authorized_role="partner",
        editable_doc=edoc, branch=branch, base_revision=rev,
        action="compare_versions", selected_block_ids=[], case_instruction_ids=[],
        source_document_ids=[], comparison_source_document_id=v2_doc.id,
    )
    cmp_out = LocalDeterministicAIProvider().execute("compare_versions", cmp_ctx)
    cmp_val = validate_ai_result("compare_versions", cmp_out.result, cmp_ctx)
    diff_by_key = {d["clause_key"]: d for d in cmp_val["differences"]}

    assert diff_by_key["confidentiality"]["change_type"] == "moved"
    assert diff_by_key["confidentiality"]["base_clause_number"] == 3
    assert diff_by_key["confidentiality"]["target_clause_number"] == 2

    assert diff_by_key["liability_cap"]["change_type"] == "moved_and_modified"
    assert diff_by_key["liability_cap"]["base_clause_number"] == 2
    assert diff_by_key["liability_cap"]["target_clause_number"] == 3

    assert diff_by_key["notice_period"]["change_type"] == "added"
    assert diff_by_key["effective_date"]["change_type"] == "modified"
