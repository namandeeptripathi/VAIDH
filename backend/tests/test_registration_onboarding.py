"""Phase 1 tests: registration, first-time workspace onboarding, CSRF, and cross-site cookies."""

from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
import secrets
from unittest.mock import patch

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings, get_settings, validate_production_settings
from app.db import get_db
from app.main import create_app
from app.models.identity import Firm, FirmMembership, User, UserSession
from app.security.csrf import CSRF_HEADER_NAME
from app.security.passwords import verify_password
from app.security.rate_limit import get_rate_limiter


def _raw_client(db_session: Session) -> TestClient:
    """Create a raw TestClient with NO automatic CSRF header injection."""
    app = create_app()

    def _override_get_db():
        yield db_session

    app.dependency_overrides[get_db] = _override_get_db
    return TestClient(app)


def _valid_prod_cross_site_settings() -> Settings:
    return Settings(
        env="production",
        database_url="postgresql+psycopg://vaidh_app:placeholder@db.internal:5432/vaidh",
        frontend_origin="https://vaidh-kappa.vercel.app",
        session_cookie_name="vaidh_session",
        session_ttl_hours=24,
        session_cookie_secure=True,
        session_cookie_samesite="none",
        storage_backend="database",
        storage_key_b64=base64.b64encode(secrets.token_bytes(32)).decode("ascii"),
        storage_key_id="prod-key-2026-12",
    )


def test_register_success_hashes_password_sets_cookie_and_needs_onboarding(
    client: TestClient,
    db_session: Session,
) -> None:
    resp = client.post(
        "/api/v1/auth/register",
        json={
            "full_name": "  Ananya   Sharma  ",
            "email": "  Ananya.Sharma@NewFirm.EXAMPLE  ",
            "password": "StrongPassword123",
            "password_confirm": "StrongPassword123",
        },
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["user"]["email"] == "ananya.sharma@newfirm.example"
    assert body["user"]["full_name"] == "Ananya Sharma"
    assert body["user"]["firms"] == []
    assert body["user"]["needs_onboarding"] is True
    assert body["csrf_token"]
    assert resp.headers.get(CSRF_HEADER_NAME) == body["csrf_token"]

    cookie_header = resp.headers.get("set-cookie", "").lower()
    assert "httponly" in cookie_header
    assert "vaidh_session=" in cookie_header

    user_row = db_session.scalar(select(User).where(User.email == "ananya.sharma@newfirm.example"))
    assert user_row is not None
    assert user_row.password_hash != "StrongPassword123"
    assert user_row.password_hash.startswith("$argon2id$")
    assert verify_password("StrongPassword123", user_row.password_hash)

    # No firm membership created automatically, and never added to demo firms.
    memberships = db_session.scalars(
        select(FirmMembership).where(FirmMembership.user_id == user_row.id)
    ).all()
    assert memberships == []


@pytest.mark.parametrize(
    "bad_email",
    [
        "not-an-email",
        "missing@domain",
        "@example.com",
        "user with space@example.com",
    ],
)
def test_register_rejects_invalid_email(client: TestClient, bad_email: str) -> None:
    resp = client.post(
        "/api/v1/auth/register",
        json={
            "full_name": "Test User",
            "email": bad_email,
            "password": "StrongPassword123",
            "password_confirm": "StrongPassword123",
        },
    )
    assert resp.status_code == 422


@pytest.mark.parametrize(
    "weak_password",
    [
        "short1",
        "alllettersonlypassword",
        "123456789012345",
        "            ",
        "counsel@example.com",
    ],
)
def test_register_rejects_weak_password(client: TestClient, weak_password: str) -> None:
    resp = client.post(
        "/api/v1/auth/register",
        json={
            "full_name": "Test User",
            "email": "counsel@example.com",
            "password": weak_password,
            "password_confirm": weak_password,
        },
    )
    assert resp.status_code == 422


def test_register_rejects_password_mismatch(client: TestClient) -> None:
    resp = client.post(
        "/api/v1/auth/register",
        json={
            "full_name": "Test User",
            "email": "mismatch@example.com",
            "password": "StrongPassword123",
            "password_confirm": "DifferentPassword456",
        },
    )
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "password_mismatch"


def test_register_rejects_duplicate_and_demo_emails_safely(client: TestClient) -> None:
    first = client.post(
        "/api/v1/auth/register",
        json={
            "full_name": "First User",
            "email": "dup@example.com",
            "password": "StrongPassword123",
            "password_confirm": "StrongPassword123",
        },
    )
    assert first.status_code == 201

    dup = client.post(
        "/api/v1/auth/register",
        json={
            "full_name": "Second User",
            "email": "DUP@EXAMPLE.COM",
            "password": "StrongPassword123",
            "password_confirm": "StrongPassword123",
        },
    )
    demo = client.post(
        "/api/v1/auth/register",
        json={
            "full_name": "Spoofed Partner",
            "email": "maya@mehtarao.example",
            "password": "StrongPassword123",
            "password_confirm": "StrongPassword123",
        },
    )
    assert dup.status_code == demo.status_code == 409
    assert dup.json() == demo.json()


def test_register_rejects_privileged_role_and_firm_injection(client: TestClient) -> None:
    for injected in (
        {"role": "partner"},
        {"is_admin": True},
        {"firm_id": "FIRM-A"},
        {"is_active": False},
    ):
        payload = {
            "full_name": "Injected User",
            "email": "inject@example.com",
            "password": "StrongPassword123",
            "password_confirm": "StrongPassword123",
            **injected,
        }
        resp = client.post("/api/v1/auth/register", json=payload)
        assert resp.status_code == 422, f"Expected 422 for {injected}, got {resp.status_code}"


def test_register_rate_limiting(client: TestClient) -> None:
    get_rate_limiter().clear()
    settings = get_settings().model_copy(
        update={"register_rate_limit_attempts": 2, "register_rate_limit_window_seconds": 300}
    )
    with patch("app.api.auth.get_settings", return_value=settings):
        for i in range(2):
            r = client.post(
                "/api/v1/auth/register",
                json={
                    "full_name": f"User {i}",
                    "email": f"rl{i}@example.com",
                    "password": "StrongPassword123",
                    "password_confirm": "StrongPassword123",
                },
            )
            assert r.status_code == 201
        blocked = client.post(
            "/api/v1/auth/register",
            json={
                "full_name": "User 3",
                "email": "rl3@example.com",
                "password": "StrongPassword123",
                "password_confirm": "StrongPassword123",
            },
        )
        assert blocked.status_code == 429
        assert "Retry-After" in blocked.headers


def test_workspace_onboarding_full_lifecycle_and_isolation(
    client: TestClient,
    db_session: Session,
) -> None:
    # Unauthenticated workspace creation fails.
    assert client.post("/api/v1/workspaces", json={"name": "No Auth Firm"}).status_code == 401

    # Register new user.
    reg = client.post(
        "/api/v1/auth/register",
        json={
            "full_name": "Rohan Verma",
            "email": "rohan@vermalaw.example",
            "password": "StrongPassword123",
            "password_confirm": "StrongPassword123",
        },
    )
    assert reg.status_code == 201
    assert reg.json()["user"]["needs_onboarding"] is True

    # Mass-assignment / existing firm injection rejected.
    for injected in (
        {"firm_id": "FIRM-A"},
        {"role": "partner"},
        {"user_id": "A-PARTNER"},
    ):
        bad = client.post("/api/v1/workspaces", json={"name": "Test Firm", **injected})
        assert bad.status_code == 422

    # Create first workspace.
    ws = client.post("/api/v1/workspaces", json={"name": "  Verma  Legal  LLP  "})
    assert ws.status_code == 201, ws.text
    ws_body = ws.json()
    assert ws_body["firm"]["name"] == "Verma Legal LLP"
    assert ws_body["firm"]["role"] == "partner"
    assert ws_body["user"]["needs_onboarding"] is False
    assert len(ws_body["user"]["firms"]) == 1

    # Duplicate workspace name (case-insensitive) for same user is rejected.
    dup_ws = client.post("/api/v1/workspaces", json={"name": "verma legal llp"})
    assert dup_ws.status_code == 409

    # Additional distinct workspace is allowed (preserves multi-workspace support).
    second_ws = client.post("/api/v1/workspaces", json={"name": "Verma Advisory"})
    assert second_ws.status_code == 201
    assert len(second_ws.json()["user"]["firms"]) == 2

    # Session persistence check via /me.
    me = client.get("/api/v1/auth/me")
    assert me.status_code == 200
    assert me.json()["needs_onboarding"] is False
    assert len(me.json()["firms"]) == 2

    # Cross-firm isolation: cannot list or access demo firm matters.
    assert client.get("/api/v1/matters").json() == []
    assert client.get("/api/v1/matters/A-ACQ-001").status_code == 404

    # Logout invalidates session; login afterwards works and preserves workspace.
    assert client.post("/api/v1/auth/logout").status_code == 200
    assert client.get("/api/v1/auth/me").status_code == 401

    login_resp = client.post(
        "/api/v1/auth/login",
        json={"email": "rohan@vermalaw.example", "password": "StrongPassword123"},
    )
    assert login_resp.status_code == 200
    assert login_resp.json()["user"]["needs_onboarding"] is False
    assert len(login_resp.json()["user"]["firms"]) == 2

    # Expired session is rejected.
    session_row = db_session.scalar(
        select(UserSession)
        .where(UserSession.user_id == login_resp.json()["user"]["id"], UserSession.revoked_at.is_(None))
    )
    assert session_row is not None
    session_row.expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
    db_session.commit()
    assert client.get("/api/v1/auth/me").status_code == 401


def test_workspace_creation_rolls_back_on_failure(
    client: TestClient,
    db_session: Session,
) -> None:
    client.post(
        "/api/v1/auth/register",
        json={
            "full_name": "Rollback User",
            "email": "rollback@example.com",
            "password": "StrongPassword123",
            "password_confirm": "StrongPassword123",
        },
    )
    initial_firms = db_session.scalars(select(Firm)).all()

    with patch("app.api.workspaces.record_audit_event", side_effect=RuntimeError("boom")):
        with pytest.raises(RuntimeError, match="boom"):
            client.post("/api/v1/workspaces", json={"name": "Should Not Persist"})

    remaining_firms = db_session.scalars(select(Firm)).all()
    assert len(remaining_firms) == len(initial_firms)


def test_csrf_protection_enforces_token_and_origin(db_session: Session) -> None:
    with _raw_client(db_session) as raw:
        # Cross-origin pre-auth mutation is rejected.
        bad_origin = raw.post(
            "/api/v1/auth/register",
            json={
                "full_name": "Evil Origin",
                "email": "evil@example.com",
                "password": "StrongPassword123",
                "password_confirm": "StrongPassword123",
            },
            headers={"Origin": "https://attacker.example"},
        )
        assert bad_origin.status_code == 403
        assert bad_origin.json()["error"]["code"] == "csrf_origin_mismatch"

        # Matching Origin succeeds and issues CSRF token.
        reg = raw.post(
            "/api/v1/auth/register",
            json={
                "full_name": "Legit User",
                "email": "legit@example.com",
                "password": "StrongPassword123",
                "password_confirm": "StrongPassword123",
            },
            headers={"Origin": get_settings().frontend_origin},
        )
        assert reg.status_code == 201
        csrf_token = reg.headers[CSRF_HEADER_NAME]

        # Missing CSRF token on authenticated mutation -> 403.
        no_csrf = raw.post("/api/v1/workspaces", json={"name": "No CSRF Firm"})
        assert no_csrf.status_code == 403
        assert no_csrf.json()["error"]["code"] == "csrf_token_invalid"

        # Wrong CSRF token -> 403.
        bad_csrf = raw.post(
            "/api/v1/workspaces",
            json={"name": "Bad CSRF Firm"},
            headers={CSRF_HEADER_NAME: "0" * 64},
        )
        assert bad_csrf.status_code == 403
        assert bad_csrf.json()["error"]["code"] == "csrf_token_invalid"

        # Mismatched Referer -> 403.
        bad_referer = raw.post(
            "/api/v1/workspaces",
            json={"name": "Bad Referer Firm"},
            headers={
                CSRF_HEADER_NAME: csrf_token,
                "Referer": "https://evil.example/phish",
            },
        )
        assert bad_referer.status_code == 403
        assert bad_referer.json()["error"]["code"] == "csrf_origin_mismatch"

        # Valid CSRF token + matching Origin -> 201.
        ok = raw.post(
            "/api/v1/workspaces",
            json={"name": "Verified Firm"},
            headers={
                CSRF_HEADER_NAME: csrf_token,
                "Origin": get_settings().frontend_origin,
            },
        )
        assert ok.status_code == 201

        # GET /auth/csrf returns the active token.
        csrf_resp = raw.get("/api/v1/auth/csrf")
        assert csrf_resp.status_code == 200
        assert csrf_resp.json()["csrf_token"] == csrf_token


def test_production_cross_site_cookie_settings_for_vercel_render(db_session: Session) -> None:
    prod_settings = _valid_prod_cross_site_settings()
    validate_production_settings(prod_settings)

    with (
        patch("app.main.get_settings", return_value=prod_settings),
        patch("app.api.auth.get_settings", return_value=prod_settings),
    ):
        with _raw_client(db_session) as prod_client:
            reg = prod_client.post(
                "/api/v1/auth/register",
                json={
                    "full_name": "Prod User",
                    "email": "prod.user@example.com",
                    "password": "StrongPassword123",
                    "password_confirm": "StrongPassword123",
                },
                headers={"Origin": "https://vaidh-kappa.vercel.app"},
            )
            assert reg.status_code == 201, reg.text
            set_cookie = reg.headers.get("set-cookie", "").lower()
            assert "httponly" in set_cookie
            assert "secure" in set_cookie
            assert "samesite=none" in set_cookie
            assert reg.headers.get("access-control-allow-origin") == "https://vaidh-kappa.vercel.app"
            assert reg.headers.get("access-control-allow-credentials") == "true"


def test_relogin_with_existing_cookie_and_cors_on_csrf_403(db_session: Session) -> None:
    with _raw_client(db_session) as raw:
        origin = get_settings().frontend_origin

        # Missing CSRF token on authenticated mutation still returns 403 WITH CORS headers.
        reg = raw.post(
            "/api/v1/auth/register",
            json={
                "full_name": "Cookie Holder",
                "email": "cookie.holder@example.com",
                "password": "StrongPassword123",
                "password_confirm": "StrongPassword123",
            },
            headers={"Origin": origin},
        )
        assert reg.status_code == 201

        no_csrf = raw.post(
            "/api/v1/workspaces",
            json={"name": "Blocked Firm"},
            headers={"Origin": origin},
        )
        assert no_csrf.status_code == 403
        assert no_csrf.json()["error"]["code"] == "csrf_token_invalid"
        assert no_csrf.headers.get("access-control-allow-origin") == origin
        assert no_csrf.headers.get("access-control-allow-credentials") == "true"

        # Logout without X-CSRF-Token is still rejected with 403.
        bad_logout = raw.post("/api/v1/auth/logout", headers={"Origin": origin})
        assert bad_logout.status_code == 403
        assert bad_logout.json()["error"]["code"] == "csrf_token_invalid"

        # Re-login with an active session cookie and no X-CSRF-Token succeeds and rotates CSRF token.
        relogin = raw.post(
            "/api/v1/auth/login",
            json={
                "email": "cookie.holder@example.com",
                "password": "StrongPassword123",
            },
            headers={"Origin": origin},
        )
        assert relogin.status_code == 200, relogin.text
        new_csrf = relogin.headers.get(CSRF_HEADER_NAME)
        assert new_csrf

        # Subsequent /auth/me authenticates, and logout with the rotated CSRF token revokes it.
        me = raw.get("/api/v1/auth/me", headers={"Origin": origin})
        assert me.status_code == 200
        assert me.json()["email"] == "cookie.holder@example.com"

        logout_ok = raw.post(
            "/api/v1/auth/logout",
            headers={"Origin": origin, CSRF_HEADER_NAME: new_csrf},
        )
        assert logout_ok.status_code == 200
        assert raw.get("/api/v1/auth/me").status_code == 401

        # Cross-origin login still returns 403 csrf_origin_mismatch.
        evil_login = raw.post(
            "/api/v1/auth/login",
            json={
                "email": "cookie.holder@example.com",
                "password": "StrongPassword123",
            },
            headers={"Origin": "https://attacker.example"},
        )
        assert evil_login.status_code == 403
        assert evil_login.json()["error"]["code"] == "csrf_origin_mismatch"
