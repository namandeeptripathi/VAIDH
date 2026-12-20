"""Authentication tests: login success/failure, cookies, logout revocation."""

from fastapi.testclient import TestClient

from app.config import get_settings


def test_login_success_sets_httponly_cookie_and_allows_me(client: TestClient) -> None:
    resp = client.post(
        "/api/v1/auth/login",
        json={"email": "maya@mehtarao.example", "password": get_settings().demo_password},
    )
    assert resp.status_code == 200
    assert resp.json()["user"]["id"] == "A-PARTNER"

    cookie_header = resp.headers.get("set-cookie", "").lower()
    assert "httponly" in cookie_header
    assert "samesite=lax" in cookie_header

    me = client.get("/api/v1/auth/me")
    assert me.status_code == 200
    assert me.json()["email"] == "maya@mehtarao.example"


def test_login_failure_rejects_wrong_password(client: TestClient) -> None:
    resp = client.post(
        "/api/v1/auth/login",
        json={"email": "maya@mehtarao.example", "password": "wrong-password"},
    )
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "http_401"


def test_login_failure_rejects_unknown_email(client: TestClient) -> None:
    resp = client.post(
        "/api/v1/auth/login",
        json={"email": "nobody@mehtarao.example", "password": "any-password"},
    )
    assert resp.status_code == 401


def test_me_requires_authentication(client: TestClient) -> None:
    resp = client.get("/api/v1/auth/me")
    assert resp.status_code == 401


def test_logout_revokes_session(client: TestClient) -> None:
    resp = client.post(
        "/api/v1/auth/login",
        json={"email": "arjun@mehtarao.example", "password": get_settings().demo_password},
    )
    assert resp.status_code == 200

    logout = client.post("/api/v1/auth/logout")
    assert logout.status_code == 200

    me = client.get("/api/v1/auth/me")
    assert me.status_code == 401
