"""Coordinated backup, separated key-inventory export, and verified restore utilities.

Covers three distinct artifacts:
1. PostgreSQL logical backup (`pg_dump --format=custom`, verified with `pg_restore --list`).
   Note: Logical backups are distinct from continuous WAL/PITR archiving.
2. Encrypted blob storage backup (`.tar.gz`, excluding temp files, never decrypting blobs).
3. Separated encryption-key inventory (active + historical `key_id` map, mode 0600,
   MUST live in a separate directory from DB and blob backups).

Never logs passwords, database credentials, encryption keys, or plaintext content.
"""

from __future__ import annotations

import argparse
import base64
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import logging
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from typing import Any, Iterator

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from app.db import normalize_database_url
from app.observability.metrics import get_metrics
from app.services.storage import (
    EncryptedFileStorage,
    KEY_BYTES,
    MUTATION_LOCK_FILENAME,
    StorageError,
    blob_mutation_lock,
    parse_key_ring_json,
)

logger = logging.getLogger("vaidh.backup")


class BackupError(RuntimeError):
    """Non-sensitive error raised during backup, verification, or restore."""


class BackupLockedError(BackupError):
    """Raised when another backup run already holds the exclusive lock."""


@dataclass(frozen=True)
class BackupArtifact:
    artifact_type: str
    path: Path
    metadata_path: Path
    sha256: str
    size_bytes: int
    duration_ms: float
    created_at: str


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _timestamp_slug() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


@contextmanager
def backup_lock(lock_dir: Path) -> Iterator[None]:
    """Acquire an exclusive non-blocking file lock preventing overlapping backup runs."""
    lock_dir.mkdir(parents=True, exist_ok=True)
    lock_path = lock_dir / ".vaidh_backup.lock"
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise BackupLockedError("Another backup operation is already in progress.") from exc
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        os.close(fd)


def _pg_env_and_args(database_url: str) -> tuple[dict[str, str], list[str]]:
    """Build sanitized subprocess env and CLI args without leaking passwords on argv."""
    normalized_url = normalize_database_url(database_url)
    try:
        url = make_url(normalized_url)
    except Exception:
        raise BackupError("PostgreSQL backup requires a valid postgresql:// database URL.") from None
    if not url.drivername.startswith("postgresql"):
        raise BackupError("PostgreSQL backup requires a postgresql:// database URL.")
    env = os.environ.copy()
    if url.password:
        env["PGPASSWORD"] = url.password
    sslmode = url.query.get("sslmode")
    if isinstance(sslmode, (list, tuple)):
        sslmode = sslmode[-1] if sslmode else None
    if isinstance(sslmode, str) and sslmode.strip():
        env["PGSSLMODE"] = sslmode.strip()
    args: list[str] = []
    if url.host:
        args.extend(["-h", url.host])
    if url.port:
        args.extend(["-p", str(url.port)])
    if url.username:
        args.extend(["-U", url.username])
    if url.database:
        args.extend(["-d", url.database])
    return env, args


def _query_pg_metadata(database_url: str) -> tuple[str, str]:
    engine = create_engine(normalize_database_url(database_url), future=True)
    try:
        with engine.connect() as conn:
            db_version = str(conn.execute(text("SHOW server_version;")).scalar() or "unknown")
            try:
                alembic_rev = str(
                    conn.execute(text("SELECT version_num FROM alembic_version LIMIT 1;")).scalar()
                    or "unknown"
                )
            except Exception:
                alembic_rev = "unknown"
            return db_version, alembic_rev
    finally:
        engine.dispose()


def _write_json_atomic(path: Path, payload: dict[str, Any], *, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=str(path.parent),
            prefix=".tmp_",
            suffix=".json",
            mode="w",
            encoding="utf-8",
            delete=False,
        ) as tmp:
            tmp_path = Path(tmp.name)
            json.dump(payload, tmp, indent=2, sort_keys=True)
            tmp.flush()
            os.fsync(tmp.fileno())
        os.chmod(tmp_path, mode)
        os.replace(str(tmp_path), str(path))
        tmp_path = None
    finally:
        if tmp_path is not None and tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


def verify_postgres_dump(dump_path: Path) -> None:
    """Verify custom-format PostgreSQL dump integrity using `pg_restore --list`."""
    if not dump_path.is_file() or dump_path.stat().st_size == 0:
        raise BackupError("PostgreSQL backup file is missing or empty.")
    pg_restore = shutil.which("pg_restore")
    if not pg_restore:
        raise BackupError("pg_restore executable not found in PATH.")
    proc = subprocess.run(
        [pg_restore, "--list", str(dump_path)],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        raise BackupError("PostgreSQL backup integrity verification failed.")


def backup_postgres(
    *,
    database_url: str,
    dest_dir: Path,
) -> BackupArtifact:
    """Create and verify a custom-format `pg_dump` backup without logging credentials."""
    pg_dump = shutil.which("pg_dump")
    if not pg_dump:
        raise BackupError("pg_dump executable not found in PATH.")
    dest_dir.mkdir(parents=True, exist_ok=True)
    started = time.perf_counter()
    env, conn_args = _pg_env_and_args(database_url)
    db_version, alembic_rev = _query_pg_metadata(database_url)

    stamp = _timestamp_slug()
    final_path = dest_dir / f"vaidh_pg_{stamp}.dump"
    meta_path = dest_dir / f"vaidh_pg_{stamp}.meta.json"
    tmp_path = dest_dir / f".tmp_vaidh_pg_{stamp}.dump"

    try:
        proc = subprocess.run(
            [pg_dump, "--format=custom", "--no-owner", "--no-acl", *conn_args, "-f", str(tmp_path)],
            env=env,
            capture_output=True,
            text=True,
            check=False,
            timeout=300,
        )
        if proc.returncode != 0:
            raise BackupError("pg_dump failed while creating PostgreSQL backup.")
        verify_postgres_dump(tmp_path)
        os.chmod(tmp_path, 0o600)
        os.replace(str(tmp_path), str(final_path))
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise

    digest = sha256_file(final_path)
    size_bytes = final_path.stat().st_size
    duration_ms = round((time.perf_counter() - started) * 1000.0, 2)
    created_at = _utcnow_iso()
    _write_json_atomic(
        meta_path,
        {
            "artifact_type": "postgresql_logical_dump",
            "format": "pg_dump_custom",
            "filename": final_path.name,
            "created_at": created_at,
            "db_version": db_version,
            "alembic_revision": alembic_rev,
            "size_bytes": size_bytes,
            "sha256": digest,
            "duration_ms": duration_ms,
        },
    )
    return BackupArtifact("postgresql", final_path, meta_path, digest, size_bytes, duration_ms, created_at)


def verify_blob_archive(archive_path: Path) -> int:
    """Verify `.tar.gz` readability, disallow unsafe member paths, and return file count."""
    if not archive_path.is_file() or archive_path.stat().st_size == 0:
        raise BackupError("Blob archive is missing or empty.")
    count = 0
    try:
        with tarfile.open(archive_path, "r:gz") as tf:
            for member in tf.getmembers():
                mpath = Path(member.name)
                if mpath.is_absolute() or ".." in mpath.parts:
                    raise BackupError("Blob archive contains an unsafe path entry.")
                if member.isfile():
                    fh = tf.extractfile(member)
                    if fh is None:
                        raise BackupError("Unable to read entry from blob archive.")
                    while fh.read(65536):
                        pass
                    count += 1
    except tarfile.TarError as exc:
        raise BackupError("Blob archive integrity verification failed.") from exc
    return count


def backup_encrypted_blobs(*, storage_root: Path, dest_dir: Path) -> BackupArtifact:
    """Archive encrypted blobs without decrypting or modifying source files."""
    if not storage_root.is_dir():
        raise BackupError("Encrypted storage directory does not exist.")
    dest_dir.mkdir(parents=True, exist_ok=True)
    started = time.perf_counter()

    stamp = _timestamp_slug()
    final_path = dest_dir / f"vaidh_blobs_{stamp}.tar.gz"
    meta_path = dest_dir / f"vaidh_blobs_{stamp}.meta.json"
    tmp_path = dest_dir / f".tmp_vaidh_blobs_{stamp}.tar.gz"

    try:
        with tarfile.open(tmp_path, "w:gz") as tf:
            for entry in sorted(storage_root.rglob("*")):
                if entry.name.startswith((".tmp_", ".rot_")) or entry.name == MUTATION_LOCK_FILENAME:
                    continue
                if entry.is_symlink():
                    raise BackupError("Symlink entry is not permitted in encrypted storage.")
                if entry.is_file():
                    rel = entry.relative_to(storage_root)
                    tf.add(entry, arcname=str(rel))
        file_count = verify_blob_archive(tmp_path)
        os.chmod(tmp_path, 0o600)
        os.replace(str(tmp_path), str(final_path))
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise

    digest = sha256_file(final_path)
    size_bytes = final_path.stat().st_size
    duration_ms = round((time.perf_counter() - started) * 1000.0, 2)
    created_at = _utcnow_iso()
    _write_json_atomic(
        meta_path,
        {
            "artifact_type": "encrypted_blobs",
            "format": "tar.gz",
            "filename": final_path.name,
            "created_at": created_at,
            "blob_count": file_count,
            "size_bytes": size_bytes,
            "sha256": digest,
            "duration_ms": duration_ms,
        },
    )
    return BackupArtifact("encrypted_blobs", final_path, meta_path, digest, size_bytes, duration_ms, created_at)


def export_key_inventory(
    *,
    active_key_id: str,
    active_key_b64: str | None,
    previous_keys_json: str | None,
    key_backup_dir: Path,
    disallowed_dirs: tuple[Path, ...] = (),
) -> Path:
    """Export active + historical key inventory to a SEPARATE protected directory (mode 0600)."""
    clean_active_id = (active_key_id or "").strip()
    clean_active_b64 = (active_key_b64 or "").strip()
    if not clean_active_id or not clean_active_b64:
        raise BackupError("Active encryption key ID and key material are required for key backup.")

    resolved_dest = key_backup_dir.resolve()
    for other in disallowed_dirs:
        other_resolved = other.resolve()
        if (
            resolved_dest == other_resolved
            or resolved_dest.is_relative_to(other_resolved)
            or other_resolved.is_relative_to(resolved_dest)
        ):
            raise BackupError(
                "Encryption key backup directory must be strictly separate from database, blob, and storage directories."
            )

    try:
        active_bytes = base64.b64decode(clean_active_b64, validate=True)
    except Exception as exc:
        raise BackupError("Active encryption key is not valid base64.") from exc
    if len(active_bytes) != KEY_BYTES:
        raise BackupError("Active encryption key must decode to exactly 32 bytes.")

    try:
        prev_ring = parse_key_ring_json(previous_keys_json, active_key_id=clean_active_id)
    except StorageError as exc:
        raise BackupError(str(exc)) from exc

    keys_b64: dict[str, str] = {
        kid: base64.b64encode(kbytes).decode("ascii") for kid, kbytes in sorted(prev_ring.items())
    }
    keys_b64[clean_active_id] = clean_active_b64

    out_path = key_backup_dir / f"vaidh_key_inventory_{_timestamp_slug()}.json"
    _write_json_atomic(
        out_path,
        {
            "created_at": _utcnow_iso(),
            "active_key_id": clean_active_id,
            "key_ids": sorted(keys_b64.keys()),
            "keys_b64": keys_b64,
        },
        mode=0o600,
    )
    return out_path


def prune_backups(*, backup_dir: Path, prefix: str, suffix: str, keep_count: int) -> list[Path]:
    """Delete oldest backup files beyond `keep_count` (and matching `.meta.json`)."""
    if keep_count < 1 or not backup_dir.is_dir():
        return []
    matches = sorted(
        (p for p in backup_dir.iterdir() if p.is_file() and p.name.startswith(prefix) and p.name.endswith(suffix)),
        key=lambda p: p.name,
        reverse=True,
    )
    removed: list[Path] = []
    for stale in matches[keep_count:]:
        stale.unlink(missing_ok=True)
        removed.append(stale)
        meta = stale.with_name(stale.name[: -len(suffix)] + ".meta.json")
        if meta.is_file():
            meta.unlink(missing_ok=True)
    return removed


def restore_postgres_dump(*, dump_path: Path, target_database_url: str) -> None:
    """Restore a verified dump into a disposable target PostgreSQL database only."""
    verify_postgres_dump(dump_path)
    try:
        url = make_url(normalize_database_url(target_database_url))
    except Exception:
        raise BackupError("PostgreSQL restore requires a valid postgresql:// database URL.") from None
    db_name = (url.database or "").lower()
    if "test" not in db_name and "restore" not in db_name:
        raise BackupError(
            "Refusing to restore into a PostgreSQL database whose name does not contain 'test' or 'restore'."
        )
    pg_restore = shutil.which("pg_restore")
    if not pg_restore:
        raise BackupError("pg_restore executable not found in PATH.")
    env, conn_args = _pg_env_and_args(target_database_url)
    proc = subprocess.run(
        [pg_restore, "--no-owner", "--no-acl", "--clean", "--if-exists", *conn_args, str(dump_path)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=300,
    )
    if proc.returncode != 0:
        raise BackupError("pg_restore failed during disposable restore.")


def restore_blob_archive(*, archive_path: Path, target_dir: Path) -> int:
    """Safely extract encrypted blobs into `target_dir` with traversal protection and mode 0600."""
    verify_blob_archive(archive_path)
    target_dir.mkdir(parents=True, exist_ok=True)
    resolved_root = target_dir.resolve()
    count = 0
    with tarfile.open(archive_path, "r:gz") as tf:
        for member in tf.getmembers():
            dest = (resolved_root / member.name).resolve()
            if not dest.is_relative_to(resolved_root):
                raise BackupError("Refusing to extract archive member outside target directory.")
            if member.isdir():
                dest.mkdir(parents=True, exist_ok=True)
            elif member.isfile():
                dest.parent.mkdir(parents=True, exist_ok=True)
                src = tf.extractfile(member)
                if src is None:
                    raise BackupError("Unable to extract blob file.")
                with dest.open("wb") as out:
                    shutil.copyfileobj(src, out)
                os.chmod(dest, 0o600)
                count += 1
    return count


def verify_restored_documents(
    *,
    database_url: str,
    storage_root: Path,
    storage: EncryptedFileStorage,
    expected_alembic_revision: str | None = None,
) -> dict[str, Any]:
    """Verify DB alembic revision, blob existence, key-ring decryption, and SHA-256 checksums."""
    normalized_url = normalize_database_url(database_url)
    engine = create_engine(normalized_url, future=True)
    try:
        with engine.connect() as conn:
            alembic_rev = str(
                conn.execute(text("SELECT version_num FROM alembic_version LIMIT 1;")).scalar() or ""
            )
            if expected_alembic_revision and alembic_rev != expected_alembic_revision:
                raise BackupError(
                    f"Restored DB revision '{alembic_rev}' does not match expected '{expected_alembic_revision}'."
                )
            rows = conn.execute(
                text(
                    """
                    SELECT id, matter_id, firm_id, storage_key, encryption_nonce_b64,
                           encryption_key_id, sha256_checksum
                    FROM documents
                    """
                )
            ).all()
    finally:
        engine.dispose()

    verified_count = 0
    if storage.backend == "database":
        from sqlalchemy.orm import Session as _Session

        engine = create_engine(normalized_url, future=True)
        try:
            with _Session(engine) as verify_db:
                for doc_id, matter_id, firm_id, storage_key, nonce_b64, key_id, expected_sha in rows:
                    storage.get_bytes(
                        storage_key,
                        nonce_b64=nonce_b64,
                        document_id=doc_id,
                        matter_id=matter_id,
                        firm_id=firm_id,
                        expected_sha256=expected_sha,
                        key_id=key_id,
                        db=verify_db,
                    )
                    verified_count += 1
        finally:
            engine.dispose()
    else:
        for doc_id, matter_id, firm_id, storage_key, nonce_b64, key_id, expected_sha in rows:
            storage.get_bytes(
                storage_key,
                nonce_b64=nonce_b64,
                document_id=doc_id,
                matter_id=matter_id,
                firm_id=firm_id,
                expected_sha256=expected_sha,
                key_id=key_id,
            )
            verified_count += 1

    return {"alembic_revision": alembic_rev, "verified_documents": verified_count}


def check_backup_freshness(status_file: Path, *, max_age_hours: float = 25.0) -> tuple[bool, str]:
    """Check whether the recorded last successful backup is present and within `max_age_hours`."""
    if not status_file.is_file():
        return False, "backup_status_missing"
    try:
        data = json.loads(status_file.read_text(encoding="utf-8"))
        last_iso = data.get("last_success_at")
        if not isinstance(last_iso, str):
            return False, "backup_never_succeeded"
        last_dt = datetime.fromisoformat(last_iso)
        if last_dt.tzinfo is None:
            last_dt = last_dt.replace(tzinfo=timezone.utc)
        age_hours = (datetime.now(timezone.utc) - last_dt).total_seconds() / 3600.0
        if age_hours > max_age_hours:
            return False, f"backup_stale_{age_hours:.1f}h"
        return True, "ok"
    except Exception:
        return False, "backup_status_unreadable"


def send_backup_alert(webhook_url: str | None, *, event: str, detail: str) -> tuple[bool, str]:
    """Optional alert delivery boundary; never claims delivery when unconfigured."""
    url = (webhook_url or "").strip()
    if not url:
        return False, "alert_webhook_not_configured"
    import urllib.request

    body = json.dumps({"event": event, "detail": detail, "timestamp": _utcnow_iso()}).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return (200 <= resp.status < 300), f"http_{resp.status}"
    except Exception:
        return False, "alert_delivery_failed"


def _persist_backup_status(
    status_file: Path,
    *,
    succeeded: bool,
    backup_set_id: str | None = None,
    duration_ms: float | None = None,
    db_size_bytes: int | None = None,
    blob_size_bytes: int | None = None,
) -> dict[str, Any]:
    existing: dict[str, Any] = {}
    if status_file.is_file():
        try:
            existing = json.loads(status_file.read_text(encoding="utf-8"))
        except Exception:
            existing = {}
    now_iso = _utcnow_iso()
    total_failures = int(existing.get("total_failures", 0))
    if succeeded:
        payload = {
            "last_success_at": now_iso,
            "last_success_epoch": time.time(),
            "last_backup_set_id": backup_set_id,
            "last_duration_ms": duration_ms,
            "last_db_size_bytes": db_size_bytes,
            "last_blob_size_bytes": blob_size_bytes,
            "total_failures": total_failures,
        }
    else:
        payload = {
            "last_success_at": existing.get("last_success_at"),
            "last_success_epoch": existing.get("last_success_epoch", 0.0),
            "last_backup_set_id": existing.get("last_backup_set_id"),
            "last_failure_at": now_iso,
            "total_failures": total_failures + 1,
        }
    _write_json_atomic(status_file, payload, mode=0o600)
    return payload


def prune_backup_sets(*, backup_dir: Path, keep_count: int) -> list[str]:
    """Prune oldest COMPLETE backup sets together; never deletes the last known-good set."""
    safe_keep = max(1, keep_count)
    if not backup_dir.is_dir():
        return []
    manifests = sorted(
        (p for p in backup_dir.iterdir() if p.is_file() and p.name.startswith("vaidh_set_") and p.name.endswith(".manifest.json")),
        key=lambda p: p.name,
        reverse=True,
    )
    complete: list[tuple[Path, dict[str, Any]]] = []
    for mp in manifests:
        try:
            data = json.loads(mp.read_text(encoding="utf-8"))
        except Exception:
            continue
        if data.get("status") == "complete":
            complete.append((mp, data))

    removed_ids: list[str] = []
    for mp, data in complete[safe_keep:]:
        set_id = str(data.get("backup_set_id", mp.name))
        for fname in (data.get("db_filename"), data.get("blob_filename")):
            if isinstance(fname, str) and fname:
                target = backup_dir / fname
                target.unlink(missing_ok=True)
                meta_name = fname.rsplit(".", 1)[0]
                if fname.endswith(".tar.gz"):
                    meta_name = fname[: -len(".tar.gz")]
                (backup_dir / f"{meta_name}.meta.json").unlink(missing_ok=True)
        mp.unlink(missing_ok=True)
        removed_ids.append(set_id)
    return removed_ids


def run_coordinated_backup(
    *,
    database_url: str,
    storage_root: Path,
    backup_dir: Path,
    keep_count: int = 7,
    alert_webhook_url: str | None = None,
    lock_timeout_seconds: float = 30.0,
    storage_backend: str | None = None,
) -> dict[str, Any]:
    """Run an atomic, coordinated DB + encrypted blob backup set with manifest, status, metrics, and pruning.

    - In ``filesystem`` mode: acquires `backup_lock` then `blob_mutation_lock`, dumps PostgreSQL,
      and archives encrypted `.enc` blobs from `storage_root`.
    - In ``database`` mode: acquires `backup_lock` and dumps PostgreSQL only (encrypted blobs in
      `document_blobs` are included in the PostgreSQL dump; `storage_root` is not required).
    """
    from app.config import get_settings

    chosen_backend = (storage_backend or get_settings().storage_backend or "filesystem").strip().lower()
    if chosen_backend not in {"filesystem", "database"}:
        raise BackupError(f"Unsupported storage backend: '{chosen_backend}'.")

    backup_dir.mkdir(parents=True, exist_ok=True)
    status_file = backup_dir / "backup_status.json"
    metrics = get_metrics()
    started = time.perf_counter()
    set_id = f"set_{_timestamp_slug()}_{secrets.token_hex(4)}"

    with backup_lock(backup_dir):
        try:
            if chosen_backend == "database":
                db_art = backup_postgres(database_url=database_url, dest_dir=backup_dir)
                blob_art: BackupArtifact | None = None
            else:
                with blob_mutation_lock(
                    storage_root,
                    exclusive=True,
                    timeout_seconds=lock_timeout_seconds,
                ):
                    db_art = backup_postgres(database_url=database_url, dest_dir=backup_dir)
                    blob_art = backup_encrypted_blobs(storage_root=storage_root, dest_dir=backup_dir)

            db_meta = json.loads(db_art.metadata_path.read_text(encoding="utf-8"))
            duration_ms = round((time.perf_counter() - started) * 1000.0, 2)
            manifest_path = backup_dir / f"vaidh_set_{set_id}.manifest.json"
            manifest = {
                "backup_set_id": set_id,
                "status": "complete",
                "created_at": _utcnow_iso(),
                "storage_backend": chosen_backend,
                "db_filename": db_art.path.name,
                "db_sha256": db_art.sha256,
                "db_size_bytes": db_art.size_bytes,
                "db_version": db_meta.get("db_version", "unknown"),
                "alembic_revision": db_meta.get("alembic_revision", "unknown"),
                "blob_storage": (
                    "included_in_database_dump" if chosen_backend == "database" else "filesystem_archive"
                ),
                "blob_filename": blob_art.path.name if blob_art is not None else None,
                "blob_sha256": blob_art.sha256 if blob_art is not None else None,
                "blob_size_bytes": blob_art.size_bytes if blob_art is not None else 0,
                "duration_ms": duration_ms,
            }
            _write_json_atomic(manifest_path, manifest, mode=0o600)
            status = _persist_backup_status(
                status_file,
                succeeded=True,
                backup_set_id=set_id,
                duration_ms=duration_ms,
                db_size_bytes=db_art.size_bytes,
                blob_size_bytes=blob_art.size_bytes if blob_art is not None else 0,
            )
            metrics.record_backup_success(float(status["last_success_epoch"]))
            pruned = prune_backup_sets(backup_dir=backup_dir, keep_count=keep_count)
            return {
                "status": "complete",
                "backup_set_id": set_id,
                "manifest_path": str(manifest_path),
                "pruned_sets": pruned,
                "duration_ms": duration_ms,
            }
        except Exception as exc:
            _persist_backup_status(status_file, succeeded=False)
            metrics.inc_backup_failure()
            delivered, alert_status = send_backup_alert(
                alert_webhook_url,
                event="backup_failed",
                detail=f"backup_set_id={set_id} error={type(exc).__name__}",
            )
            logger.error(
                "Coordinated backup failed for %s (alert_delivered=%s, alert_status=%s)",
                set_id,
                delivered,
                alert_status,
            )
            raise


def main() -> None:
    parser = argparse.ArgumentParser(description="VAIDH coordinated backup orchestrator.")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("run", help="Execute a coordinated DB + encrypted blob backup set.")
    args = parser.parse_args()

    if args.command == "run":
        from app.config import get_settings

        settings = get_settings()
        backup_dir = Path(os.environ.get("VAIDH_BACKUP_DIR", str(Path.home() / ".vaidh" / "backups")))
        keep_count = int(os.environ.get("VAIDH_BACKUP_KEEP_COUNT", "7"))
        webhook = os.environ.get("VAIDH_BACKUP_ALERT_WEBHOOK_URL")
        try:
            result = run_coordinated_backup(
                database_url=settings.database_url,
                storage_root=Path(settings.storage_root).expanduser(),
                backup_dir=backup_dir.expanduser(),
                keep_count=keep_count,
                alert_webhook_url=webhook,
                storage_backend=settings.storage_backend,
            )
        except BackupLockedError as exc:
            print(str(exc), file=sys.stderr)
            raise SystemExit(2) from exc
        except Exception as exc:
            print(f"Backup failed: {type(exc).__name__}", file=sys.stderr)
            raise SystemExit(1) from exc
        print(json.dumps(result))


if __name__ == "__main__":
    main()
