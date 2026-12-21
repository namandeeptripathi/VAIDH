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
from contextlib import contextmanager
from dataclasses import dataclass
import fcntl
import hashlib
import json
import os
from pathlib import Path
import secrets
import tempfile
import time
from typing import Iterator
import uuid

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy import delete as sa_delete
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import SessionLocal
from app.models.document import DocumentBlob

ALGORITHM = "AES-256-GCM"
KEY_BYTES = 32
NONCE_BYTES = 12


class StorageError(RuntimeError):
    """Base error for encrypted storage operations (non-sensitive messages only)."""


class StorageIntegrityError(StorageError):
    """Raised when ciphertext decryption, tag verification, or checksum fails."""


class UnknownKeyError(StorageError):
    """Raised when an object references a key_id absent from the configured key ring."""


class StorageBusyError(StorageError):
    """Raised when a backup quiescence lock prevents mutations past the timeout."""


MUTATION_LOCK_FILENAME = ".vaidh_mutation.lock"


@contextmanager
def blob_mutation_lock(
    storage_root: Path,
    *,
    exclusive: bool = False,
    timeout_seconds: float = 10.0,
) -> Iterator[None]:
    """Coordinate encrypted blob mutations (LOCK_SH) with backup snapshots (LOCK_EX).

    - Multiple concurrent uploads/mutations share LOCK_SH with zero contention.
    - Backup acquires LOCK_EX, waits for in-flight mutations to finish, and blocks
      new mutations across the entire DB dump + blob archive consistency window.
    - OS automatically releases flock on process exit/crash.
    """
    storage_root.mkdir(parents=True, exist_ok=True)
    lock_path = storage_root / MUTATION_LOCK_FILENAME
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    mode = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
    deadline = time.monotonic() + max(0.0, timeout_seconds)
    try:
        while True:
            try:
                fcntl.flock(fd, mode | fcntl.LOCK_NB)
                break
            except BlockingIOError as exc:
                if time.monotonic() >= deadline:
                    kind = "backup quiescence" if exclusive else "blob mutation"
                    raise StorageBusyError(
                        f"Timed out waiting for {kind} lock."
                    ) from exc
                time.sleep(0.05)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        os.close(fd)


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
    if get_settings().env == "production":
        raise StorageError(
            "Local encryption key-file generation is disabled when VAIDH_ENV=production. "
            "Provide VAIDH_STORAGE_KEY_B64 from a secret manager instead."
        )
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
    key_b64 = (settings.storage_key_b64 or "").strip()
    if key_b64:
        try:
            key = base64.b64decode(key_b64, validate=True)
        except Exception as exc:
            raise StorageError("Invalid VAIDH_STORAGE_KEY_B64 encoding.") from exc
        if len(key) != KEY_BYTES:
            raise StorageError("VAIDH_STORAGE_KEY_B64 must decode to exactly 32 bytes.")
        return key

    if settings.env == "production":
        raise StorageError(
            "VAIDH_STORAGE_KEY_B64 must be explicitly configured when VAIDH_ENV=production. "
            "Silent fallback to a local development key file is disabled."
        )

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


def parse_key_ring_json(raw_json: str | None, *, active_key_id: str) -> dict[str, bytes]:
    """Parse optional VAIDH_STORAGE_PREVIOUS_KEYS_JSON into `{key_id: 32-byte key}`."""
    if not raw_json or not raw_json.strip():
        return {}
    try:
        parsed = json.loads(raw_json)
    except Exception as exc:
        raise StorageError("Invalid VAIDH_STORAGE_PREVIOUS_KEYS_JSON format.") from exc
    if not isinstance(parsed, dict):
        raise StorageError("VAIDH_STORAGE_PREVIOUS_KEYS_JSON must be a JSON object.")

    ring: dict[str, bytes] = {}
    for raw_id, raw_b64 in parsed.items():
        if not isinstance(raw_id, str) or not raw_id.strip():
            raise StorageError("Historical encryption key ID must be a non-empty string.")
        kid = raw_id.strip()
        if kid == active_key_id:
            raise StorageError("Historical key ring must not duplicate the active storage key ID.")
        if not isinstance(raw_b64, str) or not raw_b64.strip():
            raise StorageError(f"Historical encryption key for '{kid}' is empty.")
        try:
            key_bytes = base64.b64decode(raw_b64.strip(), validate=True)
        except Exception as exc:
            raise StorageError(f"Historical encryption key for '{kid}' is not valid base64.") from exc
        if len(key_bytes) != KEY_BYTES:
            raise StorageError(f"Historical encryption key for '{kid}' must decode to exactly 32 bytes.")
        ring[kid] = key_bytes
    return ring


class EncryptedFileStorage:
    """AES-256-GCM private object storage scoped strictly inside `root_dir`."""

    def __init__(
        self,
        root_dir: str | Path | None = None,
        *,
        key: bytes | None = None,
        key_id: str | None = None,
        key_ring: dict[str, bytes] | None = None,
        backend: str | None = None,
    ) -> None:
        settings = get_settings()
        chosen_backend = (backend or settings.storage_backend or "filesystem").strip().lower()
        if chosen_backend not in {"filesystem", "database"}:
            raise StorageError(f"Unsupported storage backend: '{chosen_backend}'.")
        if settings.env == "production" and chosen_backend != "database":
            raise StorageError(
                "Ephemeral filesystem storage is disabled when VAIDH_ENV=production. "
                "Configure VAIDH_STORAGE_BACKEND=database."
            )
        self.backend = chosen_backend
        self.root_dir = Path(root_dir or settings.storage_root).expanduser().resolve()
        if self.backend == "filesystem":
            self.root_dir.mkdir(parents=True, exist_ok=True)
        self.key = key if key is not None else load_encryption_key()
        if len(self.key) != KEY_BYTES:
            raise StorageError("Encryption key must be exactly 32 bytes.")
        self.key_id = (key_id or settings.storage_key_id).strip()
        if not self.key_id:
            raise StorageError("Active storage key ID must be non-empty.")

        self._aesgcm = AESGCM(self.key)
        historical: dict[str, bytes]
        if key_ring is not None:
            historical = {}
            for kid, kbytes in key_ring.items():
                clean_id = kid.strip()
                if not clean_id:
                    raise StorageError("Key ring entry ID must be non-empty.")
                if len(kbytes) != KEY_BYTES:
                    raise StorageError(f"Key ring entry '{clean_id}' must be exactly 32 bytes.")
                if clean_id != self.key_id:
                    historical[clean_id] = kbytes
        else:
            historical = parse_key_ring_json(
                settings.storage_previous_keys_json,
                active_key_id=self.key_id,
            )

        self._cipher_ring: dict[str, AESGCM] = {
            kid: AESGCM(kbytes) for kid, kbytes in historical.items()
        }
        self._cipher_ring[self.key_id] = self._aesgcm

    def available_key_ids(self) -> frozenset[str]:
        """Return configured key IDs (never key material)."""
        return frozenset(self._cipher_ring.keys())

    def _cipher_for_key_id(self, key_id: str | None) -> AESGCM:
        if key_id is None:
            return self._aesgcm
        cipher = self._cipher_ring.get(key_id)
        if cipher is None:
            raise UnknownKeyError(
                f"Decryption key ID '{key_id}' is not configured in the active key ring."
            )
        return cipher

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
        db: Session | None = None,
    ) -> StoredObjectMetadata:
        nonce = secrets.token_bytes(NONCE_BYTES)
        aad = _aad_bytes(document_id, matter_id, firm_id)
        ciphertext = self._aesgcm.encrypt(nonce, plaintext, aad)
        sha256_hex = hashlib.sha256(plaintext).hexdigest()
        storage_key = f"{uuid.uuid4().hex}.enc"

        if self.backend == "database":
            ciphertext_sha256 = hashlib.sha256(ciphertext).hexdigest()
            blob = DocumentBlob(
                storage_key=storage_key,
                document_id=None,
                firm_id=firm_id,
                matter_id=matter_id,
                ciphertext=ciphertext,
                ciphertext_size_bytes=len(ciphertext),
                ciphertext_sha256=ciphertext_sha256,
            )
            if db is not None:
                db.add(blob)
                db.flush()
            else:
                with SessionLocal() as own_db:
                    try:
                        own_db.add(blob)
                        own_db.commit()
                    except Exception:
                        own_db.rollback()
                        raise
        else:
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

    def attach_document(self, storage_key: str, document_id: str, db: Session) -> None:
        """Link a persisted DocumentBlob row to its owning Document (enables ON DELETE CASCADE)."""
        if self.backend != "database":
            return
        blob = db.get(DocumentBlob, storage_key)
        if blob is not None:
            blob.document_id = document_id

    def get_bytes(
        self,
        storage_key: str,
        *,
        nonce_b64: str,
        document_id: str,
        matter_id: str,
        firm_id: str,
        expected_sha256: str | None = None,
        key_id: str | None = None,
        db: Session | None = None,
    ) -> bytes:
        try:
            nonce = base64.b64decode(nonce_b64, validate=True)
        except Exception as exc:
            raise StorageIntegrityError("Invalid encryption nonce metadata.") from exc
        if len(nonce) != NONCE_BYTES:
            raise StorageIntegrityError("Invalid encryption nonce length.")

        cipher = self._cipher_for_key_id(key_id)

        if self.backend == "database":
            if db is not None:
                blob = db.get(DocumentBlob, storage_key)
            else:
                with SessionLocal() as own_db:
                    blob = own_db.get(DocumentBlob, storage_key)
            if blob is None:
                raise StorageError("Stored object is unavailable.")
            ciphertext = bytes(blob.ciphertext)
            if blob.ciphertext_sha256 and hashlib.sha256(ciphertext).hexdigest() != blob.ciphertext_sha256.lower():
                raise StorageIntegrityError("Stored object ciphertext integrity check failed.")
        else:
            path = self._safe_path(storage_key)
            if not path.is_file():
                raise StorageError("Stored object is unavailable.")
            ciphertext = path.read_bytes()

        aad = _aad_bytes(document_id, matter_id, firm_id)
        try:
            plaintext = cipher.decrypt(nonce, ciphertext, aad)
        except InvalidTag as exc:
            raise StorageIntegrityError("Stored object failed authenticated decryption.") from exc

        if expected_sha256:
            actual = hashlib.sha256(plaintext).hexdigest()
            if actual != expected_sha256.lower():
                raise StorageIntegrityError("Stored object checksum verification failed.")

        return plaintext

    def delete(self, storage_key: str, *, db: Session | None = None) -> None:
        if self.backend == "database":
            if db is not None:
                db.execute(sa_delete(DocumentBlob).where(DocumentBlob.storage_key == storage_key))
            else:
                with SessionLocal() as own_db:
                    try:
                        own_db.execute(sa_delete(DocumentBlob).where(DocumentBlob.storage_key == storage_key))
                        own_db.commit()
                    except Exception:
                        own_db.rollback()
            return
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
        key_id: str | None = None,
    ) -> str:
        """Decrypt extracted document text in memory, verifying GCM tag and AAD."""
        try:
            nonce = base64.b64decode(nonce_b64, validate=True)
            ciphertext = base64.b64decode(ciphertext_b64, validate=True)
        except Exception as exc:
            raise StorageIntegrityError("Invalid encrypted extraction metadata.") from exc
        if len(nonce) != NONCE_BYTES:
            raise StorageIntegrityError("Invalid extraction nonce length.")

        cipher = self._cipher_for_key_id(key_id)
        aad = _aad_bytes(document_id, matter_id, firm_id, purpose="extracted_text")
        try:
            plaintext_bytes = cipher.decrypt(nonce, ciphertext, aad)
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
        key_id: str | None = None,
    ) -> str:
        """Decrypt UTF-8 text, verifying AES-256-GCM tag against the exact AAD binding."""
        try:
            nonce = base64.b64decode(nonce_b64, validate=True)
            ciphertext = base64.b64decode(ciphertext_b64, validate=True)
        except Exception as exc:
            raise StorageIntegrityError("Invalid encrypted payload metadata.") from exc
        if len(nonce) != NONCE_BYTES:
            raise StorageIntegrityError("Invalid encrypted payload nonce length.")
        cipher = self._cipher_for_key_id(key_id)
        try:
            plaintext_bytes = cipher.decrypt(nonce, ciphertext, aad.encode("utf-8"))
        except InvalidTag as exc:
            raise StorageIntegrityError("Encrypted payload failed authenticated decryption.") from exc
        return plaintext_bytes.decode("utf-8")

    def reencrypt_scoped_text(
        self,
        ciphertext_b64: str,
        *,
        nonce_b64: str,
        source_key_id: str,
        aad: str,
    ) -> EncryptedTextPayload:
        """Re-encrypt scoped text from `source_key_id` to active `self.key_id` with verification.

        Idempotent: if `source_key_id == self.key_id`, still authenticates and returns
        the existing payload without rotating unnecessarily.
        """
        plaintext = self.decrypt_scoped_text(
            ciphertext_b64,
            nonce_b64=nonce_b64,
            aad=aad,
            key_id=source_key_id,
        )
        if source_key_id == self.key_id:
            return EncryptedTextPayload(
                ciphertext_b64=ciphertext_b64,
                nonce_b64=nonce_b64,
                key_id=self.key_id,
                algorithm=ALGORITHM,
            )
        reencrypted = self.encrypt_scoped_text(plaintext, aad=aad)
        verified = self.decrypt_scoped_text(
            reencrypted.ciphertext_b64,
            nonce_b64=reencrypted.nonce_b64,
            aad=aad,
            key_id=self.key_id,
        )
        if verified != plaintext:
            raise StorageIntegrityError("Re-encrypted payload failed round-trip verification.")
        return reencrypted

    def reencrypt_blob_file(
        self,
        storage_key: str,
        *,
        nonce_b64: str,
        source_key_id: str,
        document_id: str,
        matter_id: str,
        firm_id: str,
        expected_sha256: str | None = None,
        db: Session | None = None,
    ) -> StoredObjectMetadata:
        """Atomically re-encrypt a stored blob to `self.key_id` without risking original data.

        Acquires shared `blob_mutation_lock` (filesystem mode) so rotation cannot race with an active backup window.
        """
        if self.backend == "database":
            return self._reencrypt_blob_db(
                storage_key,
                nonce_b64=nonce_b64,
                source_key_id=source_key_id,
                document_id=document_id,
                matter_id=matter_id,
                firm_id=firm_id,
                expected_sha256=expected_sha256,
                db=db,
            )
        with blob_mutation_lock(self.root_dir, exclusive=False):
            return self._reencrypt_blob_file_locked(
                storage_key,
                nonce_b64=nonce_b64,
                source_key_id=source_key_id,
                document_id=document_id,
                matter_id=matter_id,
                firm_id=firm_id,
                expected_sha256=expected_sha256,
            )

    def _reencrypt_blob_db(
        self,
        storage_key: str,
        *,
        nonce_b64: str,
        source_key_id: str,
        document_id: str,
        matter_id: str,
        firm_id: str,
        expected_sha256: str | None = None,
        db: Session | None = None,
    ) -> StoredObjectMetadata:
        plaintext = self.get_bytes(
            storage_key,
            nonce_b64=nonce_b64,
            document_id=document_id,
            matter_id=matter_id,
            firm_id=firm_id,
            expected_sha256=expected_sha256,
            key_id=source_key_id,
            db=db,
        )
        sha256_hex = hashlib.sha256(plaintext).hexdigest()
        if source_key_id == self.key_id:
            return StoredObjectMetadata(
                storage_key=storage_key,
                algorithm=ALGORITHM,
                key_id=self.key_id,
                nonce_b64=nonce_b64,
                size_bytes=len(plaintext),
                sha256_checksum=sha256_hex,
            )

        aad = _aad_bytes(document_id, matter_id, firm_id)
        new_nonce = secrets.token_bytes(NONCE_BYTES)
        new_ciphertext = self._aesgcm.encrypt(new_nonce, plaintext, aad)
        if self._aesgcm.decrypt(new_nonce, new_ciphertext, aad) != plaintext:
            raise StorageIntegrityError("Re-encrypted blob failed round-trip verification.")
        new_ct_sha = hashlib.sha256(new_ciphertext).hexdigest()

        def _update(session: Session) -> None:
            blob = session.get(DocumentBlob, storage_key)
            if blob is None:
                raise StorageError("Stored object is unavailable.")
            blob.ciphertext = new_ciphertext
            blob.ciphertext_size_bytes = len(new_ciphertext)
            blob.ciphertext_sha256 = new_ct_sha

        if db is not None:
            _update(db)
            db.flush()
        else:
            with SessionLocal() as own_db:
                try:
                    _update(own_db)
                    own_db.commit()
                except Exception:
                    own_db.rollback()
                    raise

        return StoredObjectMetadata(
            storage_key=storage_key,
            algorithm=ALGORITHM,
            key_id=self.key_id,
            nonce_b64=base64.b64encode(new_nonce).decode("ascii"),
            size_bytes=len(plaintext),
            sha256_checksum=sha256_hex,
        )

    def _reencrypt_blob_file_locked(
        self,
        storage_key: str,
        *,
        nonce_b64: str,
        source_key_id: str,
        document_id: str,
        matter_id: str,
        firm_id: str,
        expected_sha256: str | None = None,
    ) -> StoredObjectMetadata:
        plaintext = self.get_bytes(
            storage_key,
            nonce_b64=nonce_b64,
            document_id=document_id,
            matter_id=matter_id,
            firm_id=firm_id,
            expected_sha256=expected_sha256,
            key_id=source_key_id,
        )
        sha256_hex = hashlib.sha256(plaintext).hexdigest()
        if source_key_id == self.key_id:
            return StoredObjectMetadata(
                storage_key=storage_key,
                algorithm=ALGORITHM,
                key_id=self.key_id,
                nonce_b64=nonce_b64,
                size_bytes=len(plaintext),
                sha256_checksum=sha256_hex,
            )

        aad = _aad_bytes(document_id, matter_id, firm_id)
        new_nonce = secrets.token_bytes(NONCE_BYTES)
        new_ciphertext = self._aesgcm.encrypt(new_nonce, plaintext, aad)

        # Verify round-trip decryption in memory before writing or replacing anything.
        if self._aesgcm.decrypt(new_nonce, new_ciphertext, aad) != plaintext:
            raise StorageIntegrityError("Re-encrypted blob failed round-trip verification.")

        target_path = self._safe_path(storage_key)
        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                dir=str(self.root_dir),
                prefix=".rot_",
                suffix=".enc",
                delete=False,
            ) as tmp:
                tmp_path = Path(tmp.name)
                tmp.write(new_ciphertext)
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
            nonce_b64=base64.b64encode(new_nonce).decode("ascii"),
            size_bytes=len(plaintext),
            sha256_checksum=sha256_hex,
        )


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
