"""Session-based authentication dependency (HttpOnly cookie + hashed DB lookup)."""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.models.identity import User, UserSession
from app.security.tokens import hash_token


def _as_utc(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def get_session_by_token(raw_token: str | None, db: Session) -> tuple[UserSession, User] | None:
    """Validate a raw session token against the hashed DB row, expiry, revocation, and user status."""
    if not raw_token:
        return None

    token_hash = hash_token(raw_token)
    stmt = (
        select(UserSession, User)
        .join(User, User.id == UserSession.user_id)
        .where(UserSession.token_hash == token_hash)
    )
    row = db.execute(stmt).first()
    if not row:
        return None

    session_obj, user = row
    if session_obj.revoked_at is not None:
        return None
    if _as_utc(session_obj.expires_at) <= datetime.now(timezone.utc):
        return None
    if not user.is_active:
        return None
    return session_obj, user


def get_session_from_request(request: Request, db: Session) -> tuple[UserSession, User] | None:
    settings = get_settings()
    raw_token = request.cookies.get(settings.session_cookie_name)
    return get_session_by_token(raw_token, db)


def get_current_user(request: Request, db: Session = Depends(get_db)) -> User:
    result = get_session_from_request(request, db)
    if not result:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required.",
        )
    return result[1]
