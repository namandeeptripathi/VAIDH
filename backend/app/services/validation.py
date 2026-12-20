"""Upload file validation and safe filename normalization."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import io
from pathlib import PurePosixPath
import re
import zipfile

from docx import Document as DocxDocument
from pypdf import PdfReader

SUPPORTED_EXTENSIONS = {".pdf", ".docx"}
PDF_MIME = "application/pdf"
DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"

_UNSAFE_CHARS_RE = re.compile(r"[\x00-\x1f\x7f<>:\"/\\|?*]+")


class FileValidationError(ValueError):
    """Raised when an uploaded file fails type, size, signature, or integrity validation."""


@dataclass(frozen=True)
class ValidatedFile:
    normalized_filename: str
    detected_file_type: str  # pdf | docx
    detected_mime_type: str
    size_bytes: int
    sha256_checksum: str


def normalize_filename(raw_filename: str | None) -> str:
    if not raw_filename:
        raise FileValidationError("Filename is required.")
    # Strip any directory components (both POSIX and Windows separators).
    cleaned = raw_filename.replace("\\", "/").split("/")[-1].strip()
    cleaned = _UNSAFE_CHARS_RE.sub("_", cleaned).strip(". ")
    if not cleaned:
        raise FileValidationError("Invalid filename.")
    if len(cleaned) > 200:
        stem = PurePosixPath(cleaned).stem[:180]
        suffix = PurePosixPath(cleaned).suffix[:20]
        cleaned = f"{stem}{suffix}"
    return cleaned


def _validate_pdf_bytes(data: bytes) -> None:
    if not data.startswith(b"%PDF-"):
        raise FileValidationError("File content does not match PDF signature.")
    try:
        reader = PdfReader(io.BytesIO(data), strict=False)
        _ = len(reader.pages)
    except Exception as exc:
        raise FileValidationError("Uploaded PDF appears corrupt or unreadable.") from exc


MAX_DOCX_UNCOMPRESSED_BYTES = 50 * 1024 * 1024  # 50 MiB zip-bomb guard
MAX_DOCX_COMPRESSION_RATIO = 100
_RATIO_CHECK_MIN_BYTES = 1 * 1024 * 1024  # Only enforce ratio above 1 MiB uncompressed


def _validate_docx_bytes(data: bytes) -> None:
    if not data.startswith(b"PK\x03\x04"):
        raise FileValidationError("File content does not match DOCX signature.")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            infos = zf.infolist()
            names = {info.filename for info in infos}
            if "[Content_Types].xml" not in names or "word/document.xml" not in names:
                raise FileValidationError("Archive is not a valid DOCX document.")
            total_uncompressed = 0
            total_compressed = 0
            for info in infos:
                if info.file_size < 0 or info.compress_size < 0:
                    raise FileValidationError("Archive contains invalid entry metadata.")
                total_uncompressed += info.file_size
                total_compressed += info.compress_size
                if total_uncompressed > MAX_DOCX_UNCOMPRESSED_BYTES:
                    raise FileValidationError("DOCX archive expands beyond safe size limits.")
            if (
                total_uncompressed >= _RATIO_CHECK_MIN_BYTES
                and (total_compressed == 0 or (total_uncompressed / total_compressed) > MAX_DOCX_COMPRESSION_RATIO)
            ):
                raise FileValidationError("DOCX archive compression ratio exceeds safe limits.")
        _ = DocxDocument(io.BytesIO(data))
    except FileValidationError:
        raise
    except Exception as exc:
        raise FileValidationError("Uploaded DOCX appears corrupt or unreadable.") from exc


def validate_upload_bytes(
    data: bytes,
    *,
    filename: str | None,
    max_upload_bytes: int,
) -> ValidatedFile:
    normalized = normalize_filename(filename)
    ext = PurePosixPath(normalized).suffix.lower()
    if ext not in SUPPORTED_EXTENSIONS:
        raise FileValidationError("Unsupported file type. Only PDF and DOCX files are allowed.")

    if not data:
        raise FileValidationError("Empty files are not allowed.")
    if len(data) > max_upload_bytes:
        raise FileValidationError("Uploaded file exceeds maximum allowed size.")

    if ext == ".pdf":
        _validate_pdf_bytes(data)
        file_type = "pdf"
        mime_type = PDF_MIME
    else:
        _validate_docx_bytes(data)
        file_type = "docx"
        mime_type = DOCX_MIME

    return ValidatedFile(
        normalized_filename=normalized,
        detected_file_type=file_type,
        detected_mime_type=mime_type,
        size_bytes=len(data),
        sha256_checksum=hashlib.sha256(data).hexdigest(),
    )
