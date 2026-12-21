"""Repeatable, idempotent database seed and reset utility.

Loads the authoritative assignment `sample_data/seed_data.json` directly:
- Maps `users[].name` -> `User.full_name`
- Derives `FirmMembership` rows from `users[].firm_id` and `users[].role`
- Preserves exact firm, client, matter, and user IDs and role names
  (`partner`, `editor`, `invited_reviewer`).

Usage:
    python -m app.seed           # Idempotently upsert seeded records
    python -m app.seed --reset   # Clear M1-M6 DB tables (FK-safe) and re-seed cleanly

Note on source files & encrypted storage:
    `--reset` only clears SQLite rows across Milestones 1-6. It does NOT delete
    `sample_data/sources/` or encrypted blobs under `VAIDH_STORAGE_ROOT`
    (`~/.vaidh/storage/`). To restore seeded `documents` rows after a reset,
    re-run: `python -m app.import_sources --import-db`.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.config import DEFAULT_DEMO_PASSWORD, ProductionConfigurationError, get_settings
from app.db import SessionLocal
from app.models.ai import (
    AIAttempt,
    AICaseInstruction,
    AIFeedback,
    AIRequest,
    AISuggestion,
)
from app.models.audit import AuditEvent
from app.models.branching import (
    DocumentBranch,
    MergeRecord,
    ReviewApproval,
    ReviewComment,
    ReviewRequest,
)
from app.models.document import Document, Folder
from app.models.editor import (
    DocumentComment,
    DocumentReference,
    DocumentRevision,
    EditableDocument,
)
from app.models.identity import Firm, FirmMembership, Invitation, User, UserSession
from app.models.matter import Client, Matter, MatterMembership
from app.security.passwords import hash_password, validate_password_strength


def load_seed_payload(seed_path: str | Path | None = None) -> dict:
    settings = get_settings()
    path = Path(seed_path or settings.seed_data_path)
    if not path.is_file():
        raise FileNotFoundError(f"Seed data file not found: {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def reset_database(db: Session) -> None:
    """Clear all Milestones 1-6 tables in foreign-key safe order."""
    if get_settings().env == "production":
        raise ProductionConfigurationError(
            "Database reset is disabled when VAIDH_ENV=production."
        )
    for model in (
        AIFeedback,
        AISuggestion,
        AIAttempt,
        AIRequest,
        AICaseInstruction,
        MergeRecord,
        ReviewApproval,
        ReviewComment,
        ReviewRequest,
        DocumentComment,
        DocumentReference,
        DocumentBranch,
    ):
        db.execute(delete(model))

    # Delete DocumentRevision rows child-first (highest revision_number first)
    # to satisfy self-referential parent_revision_id / second_parent_revision_id
    # ON DELETE RESTRICT constraints while keeping PRAGMA foreign_keys = ON.
    rev_ids = db.scalars(
        select(DocumentRevision.id).order_by(DocumentRevision.revision_number.desc())
    ).all()
    for rev_id in rev_ids:
        db.execute(delete(DocumentRevision).where(DocumentRevision.id == rev_id))

    for model in (
        EditableDocument,
        AuditEvent,
        Document,
        Folder,
        Invitation,
        UserSession,
        MatterMembership,
        FirmMembership,
        Matter,
        Client,
        User,
        Firm,
    ):
        db.execute(delete(model))
    db.commit()


def seed_database(
    db: Session,
    *,
    seed_path: str | Path | None = None,
    demo_password: str | None = None,
    sync_passwords: bool = False,
) -> dict[str, int]:
    """Idempotently upsert firms, clients, users, memberships, and matters.

    In production (`VAIDH_ENV=production`), seeding is permitted ONLY when
    `VAIDH_DEMO_MODE_ENABLED=true` and a strong, non-default `VAIDH_DEMO_PASSWORD`
    is configured. Existing user passwords are preserved unless `sync_passwords=True`.
    """
    settings = get_settings()
    if settings.env == "production" and not settings.demo_mode_enabled:
        raise ProductionConfigurationError(
            "Demo account seeding is disabled when VAIDH_ENV=production."
        )
    effective_password = (demo_password if demo_password is not None else settings.demo_password) or ""
    if not effective_password.strip():
        raise ValueError("Demo seed password must be non-empty.")
    if settings.env == "production":
        if effective_password.strip() == DEFAULT_DEMO_PASSWORD:
            raise ProductionConfigurationError(
                "VAIDH_DEMO_PASSWORD must not use the insecure local default password in production."
            )
        pw_error = validate_password_strength(effective_password)
        if pw_error is not None:
            raise ProductionConfigurationError(
                f"VAIDH_DEMO_PASSWORD does not meet production strength requirements: {pw_error}"
            )
    payload = load_seed_payload(seed_path)
    pw_hash = hash_password(effective_password)

    try:
        for firm in payload.get("firms", []):
            obj = db.get(Firm, firm["id"])
            if obj is None:
                db.add(Firm(id=firm["id"], name=firm["name"]))

        for client in payload.get("clients", []):
            obj = db.get(Client, client["id"])
            if obj is None:
                db.add(Client(id=client["id"], firm_id=client["firm_id"], name=client["name"]))

        derived_firm_memberships: list[dict[str, str]] = []
        for user in payload.get("users", []):
            email = user["email"].strip().lower()
            full_name = user.get("full_name") or user["name"]
            obj = db.get(User, user["id"])
            if obj is not None:
                if sync_passwords:
                    obj.password_hash = pw_hash
            else:
                db.add(
                    User(
                        id=user["id"],
                        email=email,
                        full_name=full_name,
                        password_hash=pw_hash,
                        is_active=True,
                    )
                )
            if "firm_id" in user and "role" in user:
                derived_firm_memberships.append(
                    {"firm_id": user["firm_id"], "user_id": user["id"], "role": user["role"]}
                )

        db.flush()

        firm_memberships = payload.get("firm_memberships") or derived_firm_memberships
        for fm in firm_memberships:
            existing = db.scalar(
                select(FirmMembership).where(
                    FirmMembership.firm_id == fm["firm_id"],
                    FirmMembership.user_id == fm["user_id"],
                )
            )
            if existing is None:
                db.add(
                    FirmMembership(
                        firm_id=fm["firm_id"],
                        user_id=fm["user_id"],
                        role=fm["role"],
                        status="active",
                    )
                )

        for matter in payload.get("matters", []):
            obj = db.get(Matter, matter["id"])
            if obj is None:
                db.add(
                    Matter(
                        id=matter["id"],
                        firm_id=matter["firm_id"],
                        client_id=matter.get("client_id"),
                        name=matter["name"],
                        description=matter.get("description", ""),
                        status=matter.get("status", "active"),
                    )
                )

        db.flush()

        for mm in payload.get("matter_memberships", []):
            existing = db.scalar(
                select(MatterMembership).where(
                    MatterMembership.matter_id == mm["matter_id"],
                    MatterMembership.user_id == mm["user_id"],
                )
            )
            if existing is None:
                db.add(
                    MatterMembership(
                        matter_id=mm["matter_id"],
                        user_id=mm["user_id"],
                        role=mm["role"],
                        status="active",
                    )
                )

        db.commit()
    except Exception:
        db.rollback()
        raise
    return {
        "firms": len(payload.get("firms", [])),
        "clients": len(payload.get("clients", [])),
        "users": len(payload.get("users", [])),
        "matters": len(payload.get("matters", [])),
        "firm_memberships": len(firm_memberships),
        "matter_memberships": len(payload.get("matter_memberships", [])),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Seed or reset the VAIDH database.")
    parser.add_argument("--reset", action="store_true", help="Clear Milestone 1 tables before seeding.")
    args = parser.parse_args()

    with SessionLocal() as db:
        if args.reset:
            reset_database(db)
        counts = seed_database(db)
    print(f"VAIDH seed complete: {counts}")


if __name__ == "__main__":
    main()
