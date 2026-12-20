"""Safe text extraction and structured DOCX preview blocks for PDF/DOCX."""

from __future__ import annotations

from dataclasses import dataclass
import io
from typing import Literal

from docx import Document as DocxDocument
from pypdf import PdfReader

ExtractionStatus = Literal["indexed", "failed", "unsupported"]


@dataclass(frozen=True)
class ExtractionResult:
    status: ExtractionStatus
    text: str
    error_code: str | None = None


def extract_text_from_bytes(data: bytes, file_type: str) -> ExtractionResult:
    if file_type == "pdf":
        try:
            reader = PdfReader(io.BytesIO(data), strict=False)
            chunks = [(page.extract_text() or "").strip() for page in reader.pages]
            text = "\n\n".join(c for c in chunks if c)
            return ExtractionResult(status="indexed", text=text)
        except Exception:
            return ExtractionResult(status="failed", text="", error_code="pdf_extraction_failed")

    if file_type == "docx":
        try:
            doc = DocxDocument(io.BytesIO(data))
            parts: list[str] = []
            for para in doc.paragraphs:
                t = para.text.strip()
                if t:
                    parts.append(t)
            for table in doc.tables:
                for row in table.rows:
                    row_text = " | ".join(cell.text.strip() for cell in row.cells if cell.text.strip())
                    if row_text:
                        parts.append(row_text)
            return ExtractionResult(status="indexed", text="\n".join(parts))
        except Exception:
            return ExtractionResult(status="failed", text="", error_code="docx_extraction_failed")

    return ExtractionResult(status="unsupported", text="", error_code="unsupported_format")


def extract_docx_preview_blocks(data: bytes) -> list[dict]:
    """Return safe structured blocks (never raw HTML) preserving formatting & Hindi."""
    doc = DocxDocument(io.BytesIO(data))
    blocks: list[dict] = []
    for para in doc.paragraphs:
        text = para.text
        if not text.strip():
            continue
        style_name = para.style.name if para.style else "Normal"
        kind = "paragraph"
        level: int | None = None
        if style_name.startswith("Heading"):
            kind = "heading"
            suffix = style_name.replace("Heading", "").strip()
            level = int(suffix) if suffix.isdigit() else 2
        elif "List Bullet" in style_name:
            kind = "bullet_item"
        elif "List Number" in style_name:
            kind = "numbered_item"

        runs = [
            {
                "text": run.text,
                "bold": bool(run.bold),
                "italic": bool(run.italic),
            }
            for run in para.runs
            if run.text
        ]
        blocks.append({"kind": kind, "level": level, "text": text, "runs": runs})

    for table in doc.tables:
        rows = [[cell.text.strip() for cell in row.cells] for row in table.rows]
        if rows:
            blocks.append({"kind": "table", "level": None, "text": "", "rows": rows})
    return blocks
