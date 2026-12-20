"""Invitation security tests: expiry, single-use, and cross-firm denial."""

from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.identity import Invitation
from app.security.tokens import hash_token
from tests.conftest import login_as


def test_invitation_single_use_enforcement(client: TestClient) -> None:
    login_as(client, "maya@mehtarao.example")
    inv_resp = client.post(
        "/api/v1/matters/A-RESTRICTED-002/invitations",
        json={"invited_email": "nisha@mehtarao.example", "role": "editor"},
    )
    assert inv_resp.status_code == 201
    token = inv_resp.json()["token"]
    client.post("/api/v1/auth/logout")

    login_as(client, "nisha@mehtarao.example")
    first = client.post("/api/v1/invitations/accept", json={"token": token})
    assert first.status_code == 200
    assert client.get("/api/v1/matters/A-RESTRICTED-002").status_code == 200

    second = client.post("/api/v1/invitations/accept", json={"token": token})
    assert second.status_code == 409


def test_expired_invitation_rejected(client: TestClient, db_session: Session) -> None:
    login_as(client, "maya@mehtarao.example")
    inv_resp = client.post(
        "/api/v1/matters/A-RESTRICTED-002/invitations",
        json={"invited_email": "nisha@mehtarao.example", "role": "invited_reviewer"},
    )
    assert inv_resp.status_code == 201
    token = inv_resp.json()["token"]
    client.post("/api/v1/auth/logout")

    inv = db_session.scalar(select(Invitation).where(Invitation.token_hash == hash_token(token)))
    assert inv is not None
    inv.expires_at = datetime.now(timezone.utc) - timedelta(minutes=5)
    db_session.commit()

    login_as(client, "nisha@mehtarao.example")
    resp = client.post("/api/v1/invitations/accept", json={"token": token})
    assert resp.status_code == 410


def test_invitation_cannot_grant_access_to_another_firm(client: TestClient) -> None:
    login_as(client, "maya@mehtarao.example")
    inv_resp = client.post(
        "/api/v1/matters/A-ACQ-001/invitations",
        json={"invited_email": "leena@iyermenon.example", "role": "invited_reviewer"},
    )
    assert inv_resp.status_code == 201
    token = inv_resp.json()["token"]
    client.post("/api/v1/auth/logout")

    login_as(client, "leena@iyermenon.example")
    accept = client.post("/api/v1/invitations/accept", json={"token": token})
    assert accept.status_code == 403
    assert client.get("/api/v1/matters/A-ACQ-001").status_code == 404
