"""Safe password-reset token service (hashed single-use tokens + full session revocation).

Note: No external email delivery provider is configured in this repository.
Ordinary API responses NEVER expose raw reset tokens. Call `issue_password_reset_token()`
from a trusted out-of-band delivery integration when wiring email delivery in production.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import uuid

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models.identity import PasswordResetToken, User, UserSession
from app.security.audit import record_audit_event
from app.security.passwords import hash_password, validate_password_strength
from app.security.tokens import generate_token, hash_token


def _as_utc(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def issue_password_reset_token(
    db: Session,
    *,
    user: User,
    ttl_minutes: int | None = None,
) -> tuple[PasswordResetToken, str]:
    """Create a CSPRNG single-use reset token, persisting only its SHA-256 hash.

    Returns `(token_row, raw_token)`. Callers must NEVER return `raw_token` in
    ordinary public HTTP responses or write it to logs/audit metadata.
    """
    settings = get_settings()
    effective_ttl = ttl_minutes if ttl_minutes is not None else settings.password_reset_ttl_minutes
    now = datetime.now(timezone.utc)
    raw_token = generate_token(32)
    row = PasswordResetToken(
        id=str(uuid.uuid4()),
        user_id=user.id,
        token_hash=hash_token(raw_token),
        expires_at=now + timedelta(minutes=effective_ttl),
    )
    db.add(row)
    record_audit_event(
        db,
        actor_user_id=user.id,
        action="auth.password_reset.issued",
        outcome="succeeded",
        target_type="password_reset_token",
        target_id=row.id,
    )
    db.flush()
    return row, raw_token


def consume_password_reset_token(
    db: Session,
    *,
    raw_token: str,
    new_password: str,
) -> tuple[bool, list[str]]:
    """Atomically redeem a valid reset token, update password, and revoke ALL user sessions.

    Returns `(succeeded, revoked_session_ids)`.
    """
    token_hash = hash_token(raw_token)
    now = datetime.now(timezone.utc)
    row = db.scalar(select(PasswordResetToken).where(PasswordResetToken.token_hash == token_hash))
    if row is None or row.used_at is not None or _as_utc(row.expires_at) <= now:
        record_audit_event(
            db,
            actor_user_id=row.user_id if row else None,
            action="auth.password_reset.confirm",
            outcome="failed",
            metadata={"reason": "invalid_or_expired_token"},
        )
        db.commit()
        return False, []

    user = db.get(User, row.user_id)
    if user is None or not user.is_active:
        record_audit_event(
            db,
            actor_user_id=row.user_id,
            action="auth.password_reset.confirm",
            outcome="failed",
            metadata={"reason": "invalid_or_expired_token"},
        )
        db.commit()
        return False, []

    pw_error = validate_password_strength(new_password, email=user.email)
    if pw_error is not None:
        raise ValueError(pw_error)

    # Atomic single-use CAS claim prevents replay and concurrent double-redemption.
    claim = db.execute(
        update(PasswordResetToken)
        .where(
            PasswordResetToken.id == row.id,
            PasswordResetToken.used_at.is_(None),
            PasswordResetToken.expires_at > now,
        )
        .values(used_at=now)
        .execution_options(synchronize_session=False)
    )
    if claim.rowcount != 1:
        db.rollback()
        return False, []

    user.password_hash = hash_password(new_password)

    active_sessions = list(
        db.scalars(
            select(UserSession).where(
                UserSession.user_id == user.id,
                UserSession.revoked_at.is_(None),
            )
        ).all()
    )
    revoked_ids: list[str] = []
    for sess in active_sessions:
        sess.revoked_at = now
        revoked_ids.append(sess.id)

    record_audit_event(
        db,
        actor_user_id=user.id,
        action="auth.password_reset.confirm",
        outcome="succeeded",
        target_type="user",
        target_id=user.id,
        metadata={"revoked_sessions": len(revoked_ids)},
    )
    db.commit()
    return True, revoked_ids
