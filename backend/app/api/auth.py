"""Authentication routes: login, logout, and current user."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.models.identity import Firm, FirmMembership, User, UserSession
from app.schemas.auth import FirmSummary, LoginRequest, LoginResponse, LogoutResponse, UserSummary
from app.security.audit import record_audit_event
from app.security.auth import get_current_user, get_session_from_request
from app.security.passwords import verify_password
from app.security.tokens import generate_token, hash_token
from app.realtime.hub import get_realtime_hub

router = APIRouter(prefix="/auth", tags=["auth"])


def _build_user_summary(db: Session, user: User) -> UserSummary:
    stmt = (
        select(Firm.id, Firm.name, FirmMembership.role)
        .join(FirmMembership, FirmMembership.firm_id == Firm.id)
        .where(FirmMembership.user_id == user.id, FirmMembership.status == "active")
        .order_by(Firm.id)
    )
    firms = [FirmSummary(id=fid, name=fname, role=role) for fid, fname, role in db.execute(stmt).all()]
    return UserSummary(id=user.id, email=user.email, full_name=user.full_name, firms=firms)


@router.post("/login", response_model=LoginResponse)
def login(payload: LoginRequest, response: Response, db: Session = Depends(get_db)) -> LoginResponse:
    settings = get_settings()
    email = payload.email.strip().lower()
    user = db.scalar(select(User).where(User.email == email))

    if not user or not user.is_active or not verify_password(payload.password, user.password_hash):
        record_audit_event(
            db,
            actor_user_id=user.id if user else None,
            action="auth.login",
            outcome="failed",
            metadata={"reason": "invalid_credentials"},
        )
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password.",
        )

    raw_token = generate_token(32)
    expires_at = datetime.now(timezone.utc) + timedelta(hours=settings.session_ttl_hours)
    session_obj = UserSession(
        id=str(uuid.uuid4()),
        user_id=user.id,
        token_hash=hash_token(raw_token),
        expires_at=expires_at,
    )
    db.add(session_obj)
    record_audit_event(
        db,
        actor_user_id=user.id,
        action="auth.login",
        outcome="succeeded",
        target_type="session",
        target_id=session_obj.id,
    )
    db.commit()

    response.set_cookie(
        key=settings.session_cookie_name,
        value=raw_token,
        httponly=True,
        secure=settings.session_cookie_secure,
        samesite=settings.session_cookie_samesite,
        max_age=settings.session_ttl_hours * 3600,
        path="/",
    )
    return LoginResponse(user=_build_user_summary(db, user))


@router.post("/logout", response_model=LogoutResponse)
def logout(request: Request, response: Response, db: Session = Depends(get_db)) -> LogoutResponse:
    settings = get_settings()
    current = get_session_from_request(request, db)
    if current:
        session_obj, user = current
        revoked_session_id = session_obj.id
        session_obj.revoked_at = datetime.now(timezone.utc)
        record_audit_event(
            db,
            actor_user_id=user.id,
            action="auth.logout",
            outcome="succeeded",
            target_type="session",
            target_id=session_obj.id,
        )
        db.commit()
        get_realtime_hub().disconnect_session(revoked_session_id, reason="session_revoked")

    response.delete_cookie(
        key=settings.session_cookie_name,
        path="/",
        httponly=True,
        secure=settings.session_cookie_secure,
        samesite=settings.session_cookie_samesite,
    )
    return LogoutResponse(status="logged_out")


@router.get("/me", response_model=UserSummary)
def get_me(user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> UserSummary:
    return _build_user_summary(db, user)
