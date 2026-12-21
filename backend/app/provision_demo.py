"""Idempotent, production-safe demo environment provisioning command.

Provisions the authoritative assignment demo firms, clients, users, memberships,
matters, and encrypted sample documents without resetting or deleting any data.

Usage:
    python -m app.provision_demo
    python -m app.provision_demo --sync-demo-passwords
"""

from __future__ import annotations

import argparse
from pathlib import Path

from app.config import ProductionConfigurationError, get_settings, validate_production_settings
from app.db import SessionLocal
from app.import_sources import build_verified_import_plan, import_sources_to_workspace
from app.seed import seed_database
from app.services.storage import EncryptedFileStorage, load_encryption_key


def provision_demo_environment(
    *,
    sync_passwords: bool = False,
    sample_data_dir: str | Path | None = None,
) -> dict[str, dict[str, int]]:
    """Validate configuration & encryption keys, then idempotently provision demo data."""
    settings = get_settings()
    validate_production_settings(settings)

    if settings.env == "production" and not settings.demo_mode_enabled:
        raise ProductionConfigurationError(
            "Refusing to provision demo data in production when VAIDH_DEMO_MODE_ENABLED is false."
        )

    # Fail fast if encryption key configuration is missing or invalid.
    key = load_encryption_key()
    storage = EncryptedFileStorage(
        root_dir=Path(settings.storage_root).expanduser(),
        key=key,
        key_id=settings.storage_key_id,
        backend=settings.storage_backend,
    )

    base_dir = Path(sample_data_dir) if sample_data_dir else Path(settings.seed_data_path).parent
    build_verified_import_plan(base_dir)

    with SessionLocal() as db:
        seed_counts = seed_database(
            db,
            seed_path=base_dir / "seed_data.json",
            sync_passwords=sync_passwords,
        )
        doc_counts = import_sources_to_workspace(
            db,
            storage,
            sample_data_dir=base_dir,
        )

    return {"seed": seed_counts, "documents": doc_counts}


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Idempotently provision the VAIDH demo firms, accounts, and encrypted sample documents."
    )
    parser.add_argument(
        "--sync-demo-passwords",
        action="store_true",
        help="Update password hashes for existing seeded demo accounts to VAIDH_DEMO_PASSWORD.",
    )
    args = parser.parse_args()

    summary = provision_demo_environment(sync_passwords=args.sync_demo_passwords)
    print(f"VAIDH demo provisioning complete: {summary}")


if __name__ == "__main__":
    main()
