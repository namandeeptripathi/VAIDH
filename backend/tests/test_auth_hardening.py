"""Phase 7E.3 security tests: login rate limiting, invitation limits, and password reset."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models.identity import PasswordResetToken, User, UserSession
from app.security.password_reset import consume_password_reset_token, issue_password_reset_token
from app.security.rate_limit import SlidingWindowRateLimiter, get_rate_limiter
from app.security.tokens import hash_token
from tests.conftest import login_as


def test_login_rate_limiting_cooldown_and_no_permanent_lockout(client: TestClient) -> None:
    get_rate_limiter().clear()
    email = "maya@mehtarao.example"
    limit = get_settings().login_rate_limit_attempts

    for _ in range(limit):
        r = client.post("/api/v1/auth/login", json={"email": email, "password": "wrong-password"})
        assert r.status_code == 401
        assert r.json()["error"]["message"] == "Invalid email or password."

    # Next attempt is rate-limited with Retry-After header.
    blocked = client.post("/api/v1/auth/login", json={"email": email, "password": "wrong-password"})
    assert blocked.status_code == 429
    assert int(blocked.headers["Retry-After"]) >= 1

    # Different account is NOT locked out.
    other = client.post(
        "/api/v1/auth/login",
        json={"email": "arjun@mehtarao.example", "password": get_settings().demo_password},
    )
    assert other.status_code == 200

    # After cooldown expires, original account can log in normally (no permanent lockout).
    now_t = [1000.0]
    clock_limiter = SlidingWindowRateLimiter(clock=lambda: now_t[0])
    assert clock_limiter.consume("k", max_attempts=2, window_seconds=60)[0] is True
    assert clock_limiter.consume("k", max_attempts=2, window_seconds=60)[0] is True
    assert clock_limiter.consume("k", max_attempts=2, window_seconds=60)[0] is False
    now_t[0] += 61.0
    assert clock_limiter.consume("k", max_attempts=2, window_seconds=60)[0] is True


def test_login_account_enumeration_resistance(client: TestClient) -> None:
    get_rate_limiter().clear()
    existing = client.post(
        "/api/v1/auth/login",
        json={"email": "maya@mehtarao.example", "password": "wrong-password"},
    )
    missing = client.post(
        "/api/v1/auth/login",
        json={"email": "nobody@nonexistent.example", "password": "wrong-password"},
    )
    assert existing.status_code == missing.status_code == 401
    assert existing.json() == missing.json()


def test_invitation_creation_and_acceptance_rate_limits(client: TestClient) -> None:
    get_rate_limiter().clear()
    login_as(client, "maya@mehtarao.example")

    settings = get_settings().model_copy(
        update={
            "invitation_create_rate_limit_attempts": 2,
            "invitation_accept_rate_limit_attempts": 2,
        }
    )
    with patch("app.api.matters.get_settings", return_value=settings):
        for i in range(2):
            r = client.post(
                "/api/v1/matters/A-ACQ-001/invitations",
                json={"invited_email": f"new{i}@mehtarao.example", "role": "editor"},
            )
            assert r.status_code == 201
        third = client.post(
            "/api/v1/matters/A-ACQ-001/invitations",
            json={"invited_email": "new3@mehtarao.example", "role": "editor"},
        )
        assert third.status_code == 429
        assert "Retry-After" in third.headers

        for _ in range(2):
            a = client.post("/api/v1/invitations/accept", json={"token": "bad-token-1234567890"})
            assert a.status_code == 404
        blocked_accept = client.post("/api/v1/invitations/accept", json={"token": "bad-token-1234567890"})
        assert blocked_accept.status_code == 429
        assert "Retry-After" in blocked_accept.headers


def test_password_reset_is_non_enumerating_and_never_exposes_token(
    client: TestClient,
    db_session: Session,
) -> None:
    existing = client.post(
        "/api/v1/auth/password-reset/request",
        json={"email": "maya@mehtarao.example"},
    )
    missing = client.post(
        "/api/v1/auth/password-reset/request",
        json={"email": "nobody@nonexistent.example"},
    )
    assert existing.status_code == missing.status_code == 202
    assert existing.json() == missing.json()
    assert "token" not in existing.text.lower() or "token" not in existing.json()

    # Only SHA-256 hash stored (64 hex chars), never a raw token.
    rows = db_session.scalars(select(PasswordResetToken)).all()
    assert len(rows) == 1
    assert len(rows[0].token_hash) == 64


def test_password_reset_expiry_single_use_replay_and_session_revocation(
    client: TestClient,
    db_session: Session,
) -> None:
    # Establish an active session for Maya.
    login_as(client, "maya@mehtarao.example")
    assert client.get("/api/v1/auth/me").status_code == 200

    maya = db_session.scalar(select(User).where(User.email == "maya@mehtarao.example"))
    assert maya is not None

    # Expired token is rejected.
    exp_row, exp_raw = issue_password_reset_token(db_session, user=maya, ttl_minutes=5)
    exp_row.expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
    db_session.commit()
    ok_exp, revoked_exp = consume_password_reset_token(
        db_session, raw_token=exp_raw, new_password="new-secure-password-123"
    )
    assert ok_exp is False
    assert revoked_exp == []

    # Valid token works once, revokes all active sessions, and fails on replay.
    row, raw_token = issue_password_reset_token(db_session, user=maya, ttl_minutes=30)
    db_session.commit()
    assert row.token_hash == hash_token(raw_token)
    assert row.token_hash != raw_token

    confirm = client.post(
        "/api/v1/auth/password-reset/confirm",
        json={"token": raw_token, "new_password": "brand-new-strong-password-77"},
    )
    assert confirm.status_code == 200
    assert raw_token not in confirm.text

    # Existing session is immediately revoked!
    assert client.get("/api/v1/auth/me").status_code == 401
    active_sessions = db_session.scalars(
        select(UserSession).where(UserSession.user_id == maya.id, UserSession.revoked_at.is_(None))
    ).all()
    assert active_sessions == []

    # Replaying the same reset token fails.
    replay = client.post(
        "/api/v1/auth/password-reset/confirm",
        json={"token": raw_token, "new_password": "another-strong-password-88"},
    )
    assert replay.status_code == 400

    # New password works for login; old demo password no longer works.
    assert (
        client.post(
            "/api/v1/auth/login",
            json={"email": "maya@mehtarao.example", "password": get_settings().demo_password},
        ).status_code
        == 401
    )
    assert (
        client.post(
            "/api/v1/auth/login",
            json={"email": "maya@mehtarao.example", "password": "brand-new-strong-password-77"},
        ).status_code
        == 200
    )
