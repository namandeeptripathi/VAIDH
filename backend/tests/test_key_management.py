"""Tests for multi-key AES-256-GCM management, rotation safety, and recovery verification."""

from __future__ import annotations

import base64
import json
from pathlib import Path
import secrets
import shutil
from unittest.mock import patch

import pytest

from app.config import ProductionConfigurationError, Settings, validate_production_settings
from app.services.storage import (
    EncryptedFileStorage,
    StorageError,
    StorageIntegrityError,
    UnknownKeyError,
    parse_key_ring_json,
)


def _b64_key(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def _prod_settings(**overrides) -> Settings:
    defaults = {
        "env": "production",
        "database_url": "postgresql+psycopg://vaidh_app:placeholder@db.internal:5432/vaidh",
        "frontend_origin": "https://vaidh.example.com",
        "session_cookie_name": "vaidh_session",
        "session_ttl_hours": 12,
        "session_cookie_secure": True,
        "storage_backend": "database",
        "storage_key_b64": _b64_key(secrets.token_bytes(32)),
        "storage_key_id": "prod-key-v2",
    }
    defaults.update(overrides)
    return Settings(**defaults)


def test_active_key_and_historical_key_ring_decrypt_correctly(tmp_path: Path) -> None:
    key_v1 = secrets.token_bytes(32)
    key_v2 = secrets.token_bytes(32)
    store_dir = tmp_path / "store"

    # Write old data with key_v1.
    storage_v1 = EncryptedFileStorage(root_dir=store_dir, key=key_v1, key_id="key-v1")
    old_blob = storage_v1.put_bytes(b"legacy legal brief", document_id="d1", matter_id="m1", firm_id="f1")
    old_text = storage_v1.encrypt_text("extracted v1", document_id="d1", matter_id="m1", firm_id="f1")
    old_scoped = storage_v1.encrypt_scoped_text("revision v1", aad="document_revision:r1:d1:m1:f1")

    # Rotate active key to key_v2 while keeping key_v1 in the decryption ring.
    storage_v2 = EncryptedFileStorage(
        root_dir=store_dir,
        key=key_v2,
        key_id="key-v2",
        key_ring={"key-v1": key_v1},
    )
    assert storage_v2.available_key_ids() == frozenset({"key-v1", "key-v2"})

    # New writes use key-v2.
    new_blob = storage_v2.put_bytes(b"new legal brief", document_id="d2", matter_id="m1", firm_id="f1")
    assert new_blob.key_id == "key-v2"

    # Old objects remain readable via stored key_id.
    assert (
        storage_v2.get_bytes(
            old_blob.storage_key,
            nonce_b64=old_blob.nonce_b64,
            document_id="d1",
            matter_id="m1",
            firm_id="f1",
            expected_sha256=old_blob.sha256_checksum,
            key_id=old_blob.key_id,
        )
        == b"legacy legal brief"
    )
    assert (
        storage_v2.decrypt_text(
            old_text.ciphertext_b64,
            nonce_b64=old_text.nonce_b64,
            document_id="d1",
            matter_id="m1",
            firm_id="f1",
            key_id=old_text.key_id,
        )
        == "extracted v1"
    )
    assert (
        storage_v2.decrypt_scoped_text(
            old_scoped.ciphertext_b64,
            nonce_b64=old_scoped.nonce_b64,
            aad="document_revision:r1:d1:m1:f1",
            key_id=old_scoped.key_id,
        )
        == "revision v1"
    )


def test_unknown_key_id_fails_safely_without_guessing(tmp_path: Path) -> None:
    key_v1 = secrets.token_bytes(32)
    key_v2 = secrets.token_bytes(32)
    store_dir = tmp_path / "store"

    storage_v1 = EncryptedFileStorage(root_dir=store_dir, key=key_v1, key_id="key-v1")
    blob = storage_v1.put_bytes(b"secret", document_id="d1", matter_id="m1", firm_id="f1")

    # Ring does NOT contain key-v1 -> must raise UnknownKeyError (never silently try key-v2).
    storage_v2 = EncryptedFileStorage(root_dir=store_dir, key=key_v2, key_id="key-v2")
    with pytest.raises(UnknownKeyError, match="key-v1"):
        storage_v2.get_bytes(
            blob.storage_key,
            nonce_b64=blob.nonce_b64,
            document_id="d1",
            matter_id="m1",
            firm_id="f1",
            key_id=blob.key_id,
        )


def test_parse_key_ring_and_production_validation_reject_bad_entries() -> None:
    good_prev = _b64_key(secrets.token_bytes(32))
    assert len(parse_key_ring_json(json.dumps({"old-1": good_prev}), active_key_id="active-2")) == 1

    canary_bad = "NOT-VALID-B64-CANARY!!!"
    with pytest.raises(StorageError):
        parse_key_ring_json("not-json", active_key_id="active-2")
    with pytest.raises(StorageError, match="duplicate"):
        parse_key_ring_json(json.dumps({"active-2": good_prev}), active_key_id="active-2")
    with pytest.raises(StorageError) as exc_info:
        parse_key_ring_json(json.dumps({"old-1": canary_bad}), active_key_id="active-2")
    assert canary_bad not in str(exc_info.value)

    settings_bad = _prod_settings(storage_previous_keys_json=json.dumps({"old-1": canary_bad}))
    with pytest.raises(ProductionConfigurationError) as prod_exc:
        validate_production_settings(settings_bad)
    assert canary_bad not in str(prod_exc.value)
    assert "old-1" in str(prod_exc.value)

    settings_dup = _prod_settings(
        storage_key_id="prod-key-v2",
        storage_previous_keys_json=json.dumps({"prod-key-v2": good_prev}),
    )
    with pytest.raises(ProductionConfigurationError, match="duplicate"):
        validate_production_settings(settings_dup)

    settings_ok = _prod_settings(storage_previous_keys_json=json.dumps({"prod-key-v1": good_prev}))
    validate_production_settings(settings_ok)


def test_reencrypt_blob_and_scoped_text_are_idempotent_and_safe_on_interruption(tmp_path: Path) -> None:
    key_v1 = secrets.token_bytes(32)
    key_v2 = secrets.token_bytes(32)
    store_dir = tmp_path / "store"

    storage_v1 = EncryptedFileStorage(root_dir=store_dir, key=key_v1, key_id="key-v1")
    original_blob = storage_v1.put_bytes(b"contract body v1", document_id="d1", matter_id="m1", firm_id="f1")
    original_disk_bytes = (store_dir / original_blob.storage_key).read_bytes()
    scoped = storage_v1.encrypt_scoped_text("scoped payload", aad="document_revision:r1:d1:m1:f1")

    storage_v2 = EncryptedFileStorage(
        root_dir=store_dir,
        key=key_v2,
        key_id="key-v2",
        key_ring={"key-v1": key_v1},
    )

    # Simulate interrupted atomic replace -> original blob must remain completely unchanged.
    with patch("app.services.storage.os.replace", side_effect=OSError("simulated disk interruption")):
        with pytest.raises(OSError, match="simulated disk interruption"):
            storage_v2.reencrypt_blob_file(
                original_blob.storage_key,
                nonce_b64=original_blob.nonce_b64,
                source_key_id="key-v1",
                document_id="d1",
                matter_id="m1",
                firm_id="f1",
                expected_sha256=original_blob.sha256_checksum,
            )
    assert (store_dir / original_blob.storage_key).read_bytes() == original_disk_bytes
    assert list(store_dir.glob(".rot_*")) == []

    # Normal rotation updates blob to key-v2 with a fresh nonce and exact checksum.
    rotated_blob = storage_v2.reencrypt_blob_file(
        original_blob.storage_key,
        nonce_b64=original_blob.nonce_b64,
        source_key_id="key-v1",
        document_id="d1",
        matter_id="m1",
        firm_id="f1",
        expected_sha256=original_blob.sha256_checksum,
    )
    assert rotated_blob.key_id == "key-v2"
    assert rotated_blob.nonce_b64 != original_blob.nonce_b64
    assert rotated_blob.sha256_checksum == original_blob.sha256_checksum

    # Repeated rotation is idempotent (keeps key-v2 and nonce).
    repeated = storage_v2.reencrypt_blob_file(
        rotated_blob.storage_key,
        nonce_b64=rotated_blob.nonce_b64,
        source_key_id="key-v2",
        document_id="d1",
        matter_id="m1",
        firm_id="f1",
        expected_sha256=rotated_blob.sha256_checksum,
    )
    assert repeated.key_id == "key-v2"
    assert repeated.nonce_b64 == rotated_blob.nonce_b64

    # Scoped text rotation & idempotency.
    rotated_scoped = storage_v2.reencrypt_scoped_text(
        scoped.ciphertext_b64,
        nonce_b64=scoped.nonce_b64,
        source_key_id="key-v1",
        aad="document_revision:r1:d1:m1:f1",
    )
    assert rotated_scoped.key_id == "key-v2"
    assert (
        storage_v2.decrypt_scoped_text(
            rotated_scoped.ciphertext_b64,
            nonce_b64=rotated_scoped.nonce_b64,
            aad="document_revision:r1:d1:m1:f1",
            key_id="key-v2",
        )
        == "scoped payload"
    )


def test_disposable_backup_restore_and_mismatch_detection(tmp_path: Path) -> None:
    key_v1 = secrets.token_bytes(32)
    live_dir = tmp_path / "live_storage"
    backup_dir = tmp_path / "backup_storage"
    restore_dir = tmp_path / "restore_storage"

    live = EncryptedFileStorage(root_dir=live_dir, key=key_v1, key_id="key-v1")
    meta = live.put_bytes(b"recoverable legal doc", document_id="d1", matter_id="m1", firm_id="f1")

    # Copy encrypted blobs to backup and restore to a fresh directory with the key ring.
    shutil.copytree(live_dir, backup_dir)
    shutil.copytree(backup_dir, restore_dir)

    restored = EncryptedFileStorage(root_dir=restore_dir, key=key_v1, key_id="key-v1")
    assert (
        restored.get_bytes(
            meta.storage_key,
            nonce_b64=meta.nonce_b64,
            document_id="d1",
            matter_id="m1",
            firm_id="f1",
            expected_sha256=meta.sha256_checksum,
            key_id=meta.key_id,
        )
        == b"recoverable legal doc"
    )

    # Missing blob (mismatched DB/blob snapshot) fails cleanly.
    (restore_dir / meta.storage_key).unlink()
    with pytest.raises(StorageError, match="unavailable"):
        restored.get_bytes(
            meta.storage_key,
            nonce_b64=meta.nonce_b64,
            document_id="d1",
            matter_id="m1",
            firm_id="f1",
            key_id=meta.key_id,
        )

    # Wrong AAD or tampered ciphertext still fails authentication.
    meta2 = live.put_bytes(b"integrity check", document_id="d2", matter_id="m1", firm_id="f1")
    with pytest.raises(StorageIntegrityError):
        live.get_bytes(
            meta2.storage_key,
            nonce_b64=meta2.nonce_b64,
            document_id="d2",
            matter_id="WRONG-MATTER",
            firm_id="f1",
            key_id=meta2.key_id,
        )
