"""Authentication routes: login, logout, and current user."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from functools import lru_cache
import json
from pathlib import Path
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.models.identity import Firm, FirmMembership, User, UserSession
from app.schemas.auth import (
    FirmSummary,
    LoginRequest,
    LoginResponse,
    LogoutResponse,
    PasswordResetConfirmRequest,
    PasswordResetRequest,
    PasswordResetResponse,
    UserSummary,
)
from app.security.audit import record_audit_event
from app.security.auth import get_current_user, get_session_from_request
from app.security.password_reset import consume_password_reset_token, issue_password_reset_token
from app.security.passwords import hash_password, verify_password
from app.security.rate_limit import get_rate_limiter
from app.security.tokens import generate_token, hash_token
from app.realtime.hub import get_realtime_hub

router = APIRouter(prefix="/auth", tags=["auth"])
# Precomputed dummy Argon2id hash to equalize timing when a user does not exist or is blocked.
_DUMMY_PASSWORD_HASH = hash_password("timing-equalizer-never-used-for-login")

_KNOWN_DEMO_USER_IDS = frozenset(
    {"A-PARTNER", "A-EDITOR-1", "A-EDITOR-2", "A-REVIEWER", "B-MEMBER"}
)
_KNOWN_DEMO_EMAILS = frozenset(
    {
        "maya@mehtarao.example",
        "arjun@mehtarao.example",
        "nisha@mehtarao.example",
        "kabir@reviewer.example",
        "leena@iyermenon.example",
    }
)


@lru_cache(maxsize=4)
def _load_demo_account_identities(seed_data_path: str) -> tuple[frozenset[str], frozenset[str]]:
    """Return demo user IDs and lowercase emails from the known set + seed manifest."""
    ids = set(_KNOWN_DEMO_USER_IDS)
    emails = set(_KNOWN_DEMO_EMAILS)
    path = Path(seed_data_path)
    if path.is_file():
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            payload = {}
        for entry in payload.get("users", []):
            if isinstance(entry, dict):
                uid = entry.get("id")
                addr = entry.get("email")
                if isinstance(uid, str) and uid.strip():
                    ids.add(uid.strip())
                if isinstance(addr, str) and addr.strip():
                    emails.add(addr.strip().lower())
    return frozenset(ids), frozenset(emails)


def _is_demo_account(user: User | None, email: str, seed_data_path: str) -> bool:
    demo_ids, demo_emails = _load_demo_account_identities(seed_data_path)
    if user is not None and user.id in demo_ids:
        return True
    return email in demo_emails


def _build_user_summary(db: Session, user: User) -> UserSummary:
    stmt = (
        select(Firm.id, Firm.name, FirmMembership.role)
        .join(FirmMembership, FirmMembership.firm_id == Firm.id)
        .where(FirmMembership.user_id == user.id, FirmMembership.status == "active")
        .order_by(Firm.id)
    )
    firms = [FirmSummary(id=fid, name=fname, role=role) for fid, fname, role in db.execute(stmt).all()]
    return UserSummary(id=user.id, email=user.email, full_name=user.full_name, firms=firms)


def _client_ip(request: Request) -> str:
    return request.client.host if request.client and request.client.host else "unknown"


@router.post("/login", response_model=LoginResponse)
def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> LoginResponse:
    settings = get_settings()
    email = payload.email.strip().lower()
    ip = _client_ip(request)
    limiter = get_rate_limiter()
    rl_key = f"auth.login:{ip}:{email}"

    allowed, retry_after = limiter.check(
        rl_key,
        max_attempts=settings.login_rate_limit_attempts,
        window_seconds=settings.login_rate_limit_window_seconds,
    )
    if not allowed:
        record_audit_event(
            db,
            actor_user_id=None,
            action="auth.login",
            outcome="denied",
            metadata={"reason": "rate_limited"},
        )
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many failed login attempts. Please try again later.",
            headers={"Retry-After": str(retry_after)},
        )

    user = db.scalar(select(User).where(User.email == email))

    if settings.env == "production" and _is_demo_account(user, email, settings.seed_data_path):
        verify_password(payload.password, _DUMMY_PASSWORD_HASH)
        limiter.record(rl_key, window_seconds=settings.login_rate_limit_window_seconds)
        record_audit_event(
            db,
            actor_user_id=user.id if user else None,
            action="auth.login",
            outcome="failed",
            metadata={"reason": "demo_account_blocked"},
        )
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password.",
        )

    if not user or not user.is_active:
        verify_password(payload.password, _DUMMY_PASSWORD_HASH)
        limiter.record(rl_key, window_seconds=settings.login_rate_limit_window_seconds)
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

    if not verify_password(payload.password, user.password_hash):
        limiter.record(rl_key, window_seconds=settings.login_rate_limit_window_seconds)
        record_audit_event(
            db,
            actor_user_id=user.id,
            action="auth.login",
            outcome="failed",
            metadata={"reason": "invalid_credentials"},
        )
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password.",
        )

    limiter.reset(rl_key)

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


@router.post(
    "/password-reset/request",
    response_model=PasswordResetResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def request_password_reset(
    payload: PasswordResetRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> PasswordResetResponse:
    """Non-enumerating password reset request foundation.

    Never reveals whether an account exists and never returns a raw reset token.
    Out-of-band email delivery must be integrated by production operators.
    """
    settings = get_settings()
    email = payload.email.strip().lower()
    ip = _client_ip(request)
    allowed, retry_after = get_rate_limiter().consume(
        f"auth.password_reset.request:{ip}:{email}",
        max_attempts=settings.password_reset_rate_limit_attempts,
        window_seconds=settings.password_reset_rate_limit_window_seconds,
    )
    if not allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many password reset requests. Please try again later.",
            headers={"Retry-After": str(retry_after)},
        )

    user = db.scalar(select(User).where(User.email == email))
    if user and user.is_active and not (
        settings.env == "production" and _is_demo_account(user, email, settings.seed_data_path)
    ):
        issue_password_reset_token(db, user=user)
        db.commit()
    else:
        record_audit_event(
            db,
            actor_user_id=None,
            action="auth.password_reset.requested",
            outcome="ignored",
            metadata={"reason": "non_matching_or_blocked_account"},
        )
        db.commit()

    return PasswordResetResponse(
        status="accepted",
        message="If an eligible account exists, password reset instructions have been queued.",
    )


@router.post("/password-reset/confirm", response_model=PasswordResetResponse)
def confirm_password_reset(
    payload: PasswordResetConfirmRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> PasswordResetResponse:
    settings = get_settings()
    ip = _client_ip(request)
    allowed, retry_after = get_rate_limiter().consume(
        f"auth.password_reset.confirm:{ip}",
        max_attempts=settings.password_reset_rate_limit_attempts,
        window_seconds=settings.password_reset_rate_limit_window_seconds,
    )
    if not allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many password reset attempts. Please try again later.",
            headers={"Retry-After": str(retry_after)},
        )

    succeeded, revoked_session_ids = consume_password_reset_token(
        db,
        raw_token=payload.token,
        new_password=payload.new_password,
    )
    if not succeeded:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or expired password reset token.",
        )

    hub = get_realtime_hub()
    for sess_id in revoked_session_ids:
        hub.disconnect_session(sess_id, reason="password_reset")

    return PasswordResetResponse(
        status="reset_complete",
        message="Password updated and existing sessions revoked.",
    )
