"""AES-256-GCM encrypted storage unit tests."""

from pathlib import Path
import secrets

import pytest

from app.services.storage import EncryptedFileStorage, StorageError, StorageIntegrityError


def test_encrypt_decrypt_round_trip_and_no_plaintext_on_disk(tmp_path: Path) -> None:
    storage_dir = tmp_path / "store"
    storage = EncryptedFileStorage(root_dir=storage_dir, key=secrets.token_bytes(32))
    plaintext = b"CONFIDENTIAL-LEGAL-CANARY-987654321"

    meta = storage.put_bytes(
        plaintext,
        document_id="doc-1",
        matter_id="A-ACQ-001",
        firm_id="FIRM-A",
    )

    raw_on_disk = (storage_dir / meta.storage_key).read_bytes()
    assert raw_on_disk != plaintext
    assert plaintext not in raw_on_disk

    restored = storage.get_bytes(
        meta.storage_key,
        nonce_b64=meta.nonce_b64,
        document_id="doc-1",
        matter_id="A-ACQ-001",
        firm_id="FIRM-A",
        expected_sha256=meta.sha256_checksum,
    )
    assert restored == plaintext


def test_wrong_key_is_rejected(tmp_path: Path) -> None:
    storage_dir = tmp_path / "store"
    s1 = EncryptedFileStorage(root_dir=storage_dir, key=secrets.token_bytes(32))
    s2 = EncryptedFileStorage(root_dir=storage_dir, key=secrets.token_bytes(32))

    meta = s1.put_bytes(b"secret", document_id="d1", matter_id="m1", firm_id="f1")
    with pytest.raises(StorageIntegrityError):
        s2.get_bytes(
            meta.storage_key,
            nonce_b64=meta.nonce_b64,
            document_id="d1",
            matter_id="m1",
            firm_id="f1",
        )


def test_tampered_ciphertext_and_wrong_aad_rejected(tmp_path: Path) -> None:
    storage_dir = tmp_path / "store"
    storage = EncryptedFileStorage(root_dir=storage_dir, key=secrets.token_bytes(32))
    meta = storage.put_bytes(b"secret payload", document_id="d1", matter_id="m1", firm_id="f1")

    # Wrong AAD (cross-matter swap attempt).
    with pytest.raises(StorageIntegrityError):
        storage.get_bytes(
            meta.storage_key,
            nonce_b64=meta.nonce_b64,
            document_id="d1",
            matter_id="OTHER-MATTER",
            firm_id="f1",
        )

    # Flip a byte in ciphertext on disk.
    path = storage_dir / meta.storage_key
    corrupted = bytearray(path.read_bytes())
    corrupted[-1] ^= 0xFF
    path.write_bytes(bytes(corrupted))

    with pytest.raises(StorageIntegrityError):
        storage.get_bytes(
            meta.storage_key,
            nonce_b64=meta.nonce_b64,
            document_id="d1",
            matter_id="m1",
            firm_id="f1",
        )


def test_checksum_mismatch_rejected(tmp_path: Path) -> None:
    storage = EncryptedFileStorage(root_dir=tmp_path / "store", key=secrets.token_bytes(32))
    meta = storage.put_bytes(b"hello", document_id="d1", matter_id="m1", firm_id="f1")

    with pytest.raises(StorageIntegrityError, match="checksum"):
        storage.get_bytes(
            meta.storage_key,
            nonce_b64=meta.nonce_b64,
            document_id="d1",
            matter_id="m1",
            firm_id="f1",
            expected_sha256="0" * 64,
        )


def test_storage_key_traversal_rejected(tmp_path: Path) -> None:
    storage = EncryptedFileStorage(root_dir=tmp_path / "store", key=secrets.token_bytes(32))
    with pytest.raises(StorageError):
        storage.get_bytes(
            "../outside.enc",
            nonce_b64="AAAA",
            document_id="d1",
            matter_id="m1",
            firm_id="f1",
        )
