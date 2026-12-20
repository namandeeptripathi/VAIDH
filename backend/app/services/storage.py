"""Authenticated encrypted file storage using AES-256-GCM.

Design:
- Key material is NEVER committed to the repo or stored in SQLite.
- Resolution order:
  1. Explicit `key` bytes passed to `EncryptedFileStorage` (used by unit tests).
  2. `VAIDH_STORAGE_KEY_B64` environment variable (base64-encoded 32 bytes).
  3. `VAIDH_STORAGE_KEY_FILE` (default `~/.vaidh/vaidh_storage.key`, mode 0600).
- Every file gets a unique random UUID storage key (`<uuid>.enc`) inside `storage_root`.
- Every write uses a fresh 96-bit CSPRNG nonce and binds ciphertext to
  `{document_id}:{matter_id}:{firm_id}` via AES-GCM Additional Authenticated Data (AAD).
- Writes are atomic via temp file + `os.replace`, with reliable cleanup on error.
- Never log keys or plaintext document contents.

Usage (local key bootstrap):
    python -m app.services.storage --generate-key
"""

from __future__ import annotations

import argparse
import base64
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import secrets
import tempfile
import uuid

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.config import get_settings

ALGORITHM = "AES-256-GCM"
KEY_BYTES = 32
NONCE_BYTES = 12


class StorageError(RuntimeError):
    """Base error for encrypted storage operations (non-sensitive messages only)."""


class StorageIntegrityError(StorageError):
    """Raised when ciphertext decryption, tag verification, or checksum fails."""


@dataclass(frozen=True)
class StoredObjectMetadata:
    storage_key: str
    algorithm: str
    key_id: str
    nonce_b64: str
    size_bytes: int
    sha256_checksum: str


def _aad_bytes(document_id: str, matter_id: str, firm_id: str, *, purpose: str = "blob") -> bytes:
    if purpose == "blob":
        return f"{document_id}:{matter_id}:{firm_id}".encode("utf-8")
    return f"{purpose}:{document_id}:{matter_id}:{firm_id}".encode("utf-8")


@dataclass(frozen=True)
class EncryptedTextPayload:
    ciphertext_b64: str
    nonce_b64: str
    key_id: str
    algorithm: str = ALGORITHM


def generate_key_file(key_path: Path | None = None, *, overwrite: bool = False) -> Path:
    """Create a 256-bit AES key file outside the repository with mode 0600."""
    target = key_path or Path(get_settings().storage_key_file).expanduser()
    if target.exists() and not overwrite:
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    raw = secrets.token_bytes(KEY_BYTES)
    encoded = base64.b64encode(raw)
    fd = os.open(str(target), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, encoded)
    finally:
        os.close(fd)
    try:
        os.chmod(target, 0o600)
    except OSError:
        pass
    return target


def load_encryption_key() -> bytes:
    """Load and validate the 32-byte AES-256-GCM key from env or protected key file."""
    settings = get_settings()
    if settings.storage_key_b64:
        try:
            key = base64.b64decode(settings.storage_key_b64.strip(), validate=True)
        except Exception as exc:
            raise StorageError("Invalid VAIDH_STORAGE_KEY_B64 encoding.") from exc
        if len(key) != KEY_BYTES:
            raise StorageError("VAIDH_STORAGE_KEY_B64 must decode to exactly 32 bytes.")
        return key

    key_path = Path(settings.storage_key_file).expanduser()
    if not key_path.is_file():
        raise StorageError(
            "Storage encryption key not configured. Set VAIDH_STORAGE_KEY_B64 or run "
            "`python -m app.services.storage --generate-key`."
        )
    try:
        key = base64.b64decode(key_path.read_bytes().strip(), validate=True)
    except Exception as exc:
        raise StorageError("Unable to decode storage encryption key file.") from exc
    if len(key) != KEY_BYTES:
        raise StorageError("Storage encryption key file must contain a 32-byte base64 key.")
    return key


class EncryptedFileStorage:
    """AES-256-GCM private object storage scoped strictly inside `root_dir`."""

    def __init__(
        self,
        root_dir: str | Path | None = None,
        *,
        key: bytes | None = None,
        key_id: str | None = None,
    ) -> None:
        settings = get_settings()
        self.root_dir = Path(root_dir or settings.storage_root).expanduser().resolve()
        self.root_dir.mkdir(parents=True, exist_ok=True)
        self.key = key if key is not None else load_encryption_key()
        if len(self.key) != KEY_BYTES:
            raise StorageError("Encryption key must be exactly 32 bytes.")
        self.key_id = key_id or settings.storage_key_id
        self._aesgcm = AESGCM(self.key)

    def _safe_path(self, storage_key: str) -> Path:
        if not storage_key or "/" in storage_key or "\\" in storage_key or ".." in storage_key:
            raise StorageError("Invalid storage key.")
        path = (self.root_dir / storage_key).resolve()
        if not path.is_relative_to(self.root_dir):
            raise StorageError("Storage path escapes configured storage root.")
        return path

    def put_bytes(
        self,
        plaintext: bytes,
        *,
        document_id: str,
        matter_id: str,
        firm_id: str,
    ) -> StoredObjectMetadata:
        nonce = secrets.token_bytes(NONCE_BYTES)
        aad = _aad_bytes(document_id, matter_id, firm_id)
        ciphertext = self._aesgcm.encrypt(nonce, plaintext, aad)
        sha256_hex = hashlib.sha256(plaintext).hexdigest()

        storage_key = f"{uuid.uuid4().hex}.enc"
        target_path = self._safe_path(storage_key)

        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                dir=str(self.root_dir),
                prefix=".tmp_",
                suffix=".enc",
                delete=False,
            ) as tmp:
                tmp_path = Path(tmp.name)
                tmp.write(ciphertext)
                tmp.flush()
                os.fsync(tmp.fileno())
            os.replace(str(tmp_path), str(target_path))
            try:
                os.chmod(target_path, 0o600)
            except OSError:
                pass
            tmp_path = None
        finally:
            if tmp_path is not None and tmp_path.exists():
                tmp_path.unlink(missing_ok=True)

        return StoredObjectMetadata(
            storage_key=storage_key,
            algorithm=ALGORITHM,
            key_id=self.key_id,
            nonce_b64=base64.b64encode(nonce).decode("ascii"),
            size_bytes=len(plaintext),
            sha256_checksum=sha256_hex,
        )

    def get_bytes(
        self,
        storage_key: str,
        *,
        nonce_b64: str,
        document_id: str,
        matter_id: str,
        firm_id: str,
        expected_sha256: str | None = None,
    ) -> bytes:
        path = self._safe_path(storage_key)
        if not path.is_file():
            raise StorageError("Stored object is unavailable.")

        try:
            nonce = base64.b64decode(nonce_b64, validate=True)
        except Exception as exc:
            raise StorageIntegrityError("Invalid encryption nonce metadata.") from exc
        if len(nonce) != NONCE_BYTES:
            raise StorageIntegrityError("Invalid encryption nonce length.")

        ciphertext = path.read_bytes()
        aad = _aad_bytes(document_id, matter_id, firm_id)
        try:
            plaintext = self._aesgcm.decrypt(nonce, ciphertext, aad)
        except InvalidTag as exc:
            raise StorageIntegrityError("Stored object failed authenticated decryption.") from exc

        if expected_sha256:
            actual = hashlib.sha256(plaintext).hexdigest()
            if actual != expected_sha256.lower():
                raise StorageIntegrityError("Stored object checksum verification failed.")

        return plaintext

    def delete(self, storage_key: str) -> None:
        try:
            path = self._safe_path(storage_key)
        except StorageError:
            return
        if path.exists():
            path.unlink(missing_ok=True)

    def encrypt_text(
        self,
        plaintext: str,
        *,
        document_id: str,
        matter_id: str,
        firm_id: str,
    ) -> EncryptedTextPayload:
        """Encrypt extracted document text for DB storage with purpose-bound AAD."""
        nonce = secrets.token_bytes(NONCE_BYTES)
        aad = _aad_bytes(document_id, matter_id, firm_id, purpose="extracted_text")
        ciphertext = self._aesgcm.encrypt(nonce, plaintext.encode("utf-8"), aad)
        return EncryptedTextPayload(
            ciphertext_b64=base64.b64encode(ciphertext).decode("ascii"),
            nonce_b64=base64.b64encode(nonce).decode("ascii"),
            key_id=self.key_id,
            algorithm=ALGORITHM,
        )

    def decrypt_text(
        self,
        ciphertext_b64: str,
        *,
        nonce_b64: str,
        document_id: str,
        matter_id: str,
        firm_id: str,
    ) -> str:
        """Decrypt extracted document text in memory, verifying GCM tag and AAD."""
        try:
            nonce = base64.b64decode(nonce_b64, validate=True)
            ciphertext = base64.b64decode(ciphertext_b64, validate=True)
        except Exception as exc:
            raise StorageIntegrityError("Invalid encrypted extraction metadata.") from exc
        if len(nonce) != NONCE_BYTES:
            raise StorageIntegrityError("Invalid extraction nonce length.")

        aad = _aad_bytes(document_id, matter_id, firm_id, purpose="extracted_text")
        try:
            plaintext_bytes = self._aesgcm.decrypt(nonce, ciphertext, aad)
        except InvalidTag as exc:
            raise StorageIntegrityError("Extracted text failed authenticated decryption.") from exc
        return plaintext_bytes.decode("utf-8")

    def encrypt_scoped_text(self, plaintext: str, *, aad: str) -> EncryptedTextPayload:
        """Encrypt UTF-8 text with an explicit caller-supplied AAD binding."""
        nonce = secrets.token_bytes(NONCE_BYTES)
        ciphertext = self._aesgcm.encrypt(nonce, plaintext.encode("utf-8"), aad.encode("utf-8"))
        return EncryptedTextPayload(
            ciphertext_b64=base64.b64encode(ciphertext).decode("ascii"),
            nonce_b64=base64.b64encode(nonce).decode("ascii"),
            key_id=self.key_id,
            algorithm=ALGORITHM,
        )

    def decrypt_scoped_text(
        self,
        ciphertext_b64: str,
        *,
        nonce_b64: str,
        aad: str,
    ) -> str:
        """Decrypt UTF-8 text, verifying AES-256-GCM tag against the exact AAD binding."""
        try:
            nonce = base64.b64decode(nonce_b64, validate=True)
            ciphertext = base64.b64decode(ciphertext_b64, validate=True)
        except Exception as exc:
            raise StorageIntegrityError("Invalid encrypted payload metadata.") from exc
        if len(nonce) != NONCE_BYTES:
            raise StorageIntegrityError("Invalid encrypted payload nonce length.")
        try:
            plaintext_bytes = self._aesgcm.decrypt(nonce, ciphertext, aad.encode("utf-8"))
        except InvalidTag as exc:
            raise StorageIntegrityError("Encrypted payload failed authenticated decryption.") from exc
        return plaintext_bytes.decode("utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description="Manage VAIDH local storage encryption key.")
    parser.add_argument(
        "--generate-key",
        action="store_true",
        help="Generate a 256-bit key file outside the repository if absent.",
    )
    args = parser.parse_args()
    if args.generate_key:
        path = generate_key_file()
        print(f"Storage key ready at: {path} (mode 0600)")
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
