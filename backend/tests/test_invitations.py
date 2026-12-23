"""Invitation security tests: onboarding, expiry, single-use, concurrency, and cross-firm denial."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
import threading

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, func, select
from sqlalchemy.orm import Session, sessionmaker

from app.db import Base, get_db
from app.main import create_app
from app.models.identity import FirmMembership, Invitation, User
from app.models.matter import MatterMembership
from app.config import get_settings
from app.seed import seed_database
from app.security.tokens import hash_token
from tests.conftest import attach_csrf_propagation, login_as


def _register_user(client: TestClient, *, full_name: str, email: str, password: str = "StrongPass123!") -> dict:
    resp = client.post(
        "/api/v1/auth/register",
        json={
            "full_name": full_name,
            "email": email,
            "password": password,
            "password_confirm": password,
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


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
    body = first.json()
    assert body["firm_id"] == "FIRM-A"
    assert body["firm_name"]
    assert body["matter_id"] == "A-RESTRICTED-002"
    assert body["matter_name"]
    assert body["role"] == "editor"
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
    assert "FIRM-A" not in accept.text
    assert "Mehta" not in accept.text
    assert client.get("/api/v1/matters/A-ACQ-001").status_code == 404


def test_new_registered_user_accepts_editor_invitation_and_onboards(
    client: TestClient,
    db_session: Session,
) -> None:
    login_as(client, "maya@mehtarao.example")
    inv_resp = client.post(
        "/api/v1/matters/A-RESTRICTED-002/invitations",
        json={"invited_email": "new.counsel@external.example", "role": "editor"},
    )
    assert inv_resp.status_code == 201
    token = inv_resp.json()["token"]
    client.post("/api/v1/auth/logout")

    reg = _register_user(
        client,
        full_name="New External Counsel",
        email="new.counsel@external.example",
    )
    new_user_id = reg["user"]["id"]
    assert reg["user"]["firms"] == []
    assert reg["user"]["needs_onboarding"] is True

    accept = client.post("/api/v1/invitations/accept", json={"token": token})
    assert accept.status_code == 200, accept.text
    payload = accept.json()
    assert payload["status"] == "accepted"
    assert payload["firm_id"] == "FIRM-A"
    assert payload["matter_id"] == "A-RESTRICTED-002"
    assert payload["role"] == "editor"

    me = client.get("/api/v1/auth/me")
    assert me.status_code == 200
    assert me.json()["needs_onboarding"] is False
    assert me.json()["firms"] == [
        {"id": "FIRM-A", "name": "Mehta & Rao Legal", "role": "editor"}
    ]

    fm = db_session.scalar(
        select(FirmMembership).where(
            FirmMembership.user_id == new_user_id,
            FirmMembership.firm_id == "FIRM-A",
        )
    )
    assert fm is not None
    assert fm.role == "editor"
    assert fm.status == "active"

    mm = db_session.scalar(
        select(MatterMembership).where(
            MatterMembership.user_id == new_user_id,
            MatterMembership.matter_id == "A-RESTRICTED-002",
        )
    )
    assert mm is not None
    assert mm.role == "editor"
    assert mm.status == "active"

    # Can open invited matter, can edit check, cannot approve/merge/invite or access other matters.
    assert client.get("/api/v1/matters/A-RESTRICTED-002").status_code == 200
    assert client.post("/api/v1/matters/A-RESTRICTED-002/documents/edit-check").status_code == 501
    assert client.post("/api/v1/matters/A-RESTRICTED-002/reviews/approve-check").status_code == 403
    assert client.post("/api/v1/matters/A-RESTRICTED-002/branches/merge-check").status_code == 403
    assert (
        client.post(
            "/api/v1/matters/A-RESTRICTED-002/invitations",
            json={"invited_email": "another@external.example", "role": "editor"},
        ).status_code
        == 403
    )
    assert client.get("/api/v1/matters/A-ACQ-001").status_code == 404

    # Single-use replay is rejected.
    replay = client.post("/api/v1/invitations/accept", json={"token": token})
    assert replay.status_code == 409


def test_new_registered_user_accepts_reviewer_invitation_with_strict_least_privilege(
    client: TestClient,
    db_session: Session,
) -> None:
    login_as(client, "maya@mehtarao.example")
    inv_resp = client.post(
        "/api/v1/matters/A-RESTRICTED-002/invitations",
        json={"invited_email": "audit.reviewer@external.example", "role": "invited_reviewer"},
    )
    assert inv_resp.status_code == 201
    token = inv_resp.json()["token"]
    client.post("/api/v1/auth/logout")

    reg = _register_user(
        client,
        full_name="Audit Reviewer",
        email="audit.reviewer@external.example",
    )
    reviewer_id = reg["user"]["id"]

    accept = client.post("/api/v1/invitations/accept", json={"token": token})
    assert accept.status_code == 200
    assert accept.json()["role"] == "invited_reviewer"

    fm = db_session.scalar(
        select(FirmMembership).where(
            FirmMembership.user_id == reviewer_id,
            FirmMembership.firm_id == "FIRM-A",
        )
    )
    assert fm is not None
    assert fm.role == "invited_reviewer"
    assert fm.status == "active"

    # Reviewer can read the matter, cannot edit/approve/merge/invite or create clients/matters.
    assert client.get("/api/v1/matters/A-RESTRICTED-002").status_code == 200
    assert client.get("/api/v1/matters/A-RESTRICTED-002/workspace").status_code == 200
    assert [m["id"] for m in client.get("/api/v1/matters").json()] == ["A-RESTRICTED-002"]
    assert client.get("/api/v1/matters/A-ACQ-001").status_code == 404
    assert client.get("/api/v1/clients").status_code == 403
    assert client.get("/api/v1/clients?firm_id=FIRM-A").status_code == 403
    assert client.get("/api/v1/clients?firm_id=FIRM-B").status_code == 404
    assert client.post("/api/v1/matters/A-RESTRICTED-002/documents/edit-check").status_code == 403
    assert client.post("/api/v1/matters/A-RESTRICTED-002/reviews/approve-check").status_code == 403
    assert client.post("/api/v1/matters/A-RESTRICTED-002/branches/merge-check").status_code == 403
    assert client.post("/api/v1/clients", json={"name": "Unauthorized Client"}).status_code == 403
    assert (
        client.post(
            "/api/v1/matters",
            json={"name": "Unauthorized Matter", "client_id": "CLIENT-A1"},
        ).status_code
        == 403
    )


def test_client_listing_role_boundaries_partner_editor_and_reviewer(
    client: TestClient,
    db_session: Session,
) -> None:
    # Partner (Maya) can list firm clients.
    login_as(client, "maya@mehtarao.example")
    partner_clients = client.get("/api/v1/clients")
    assert partner_clients.status_code == 200
    assert len(partner_clients.json()) >= 1
    assert all(c["firm_id"] == "FIRM-A" for c in partner_clients.json())
    client.post("/api/v1/auth/logout")

    # Editor (Arjun) can list firm clients.
    login_as(client, "arjun@mehtarao.example")
    editor_clients = client.get("/api/v1/clients")
    assert editor_clients.status_code == 200
    assert editor_clients.json() == partner_clients.json()
    client.post("/api/v1/auth/logout")

    # Seeded Invited Reviewer (Kabir) cannot list firm-wide clients and still accesses authorized matter only.
    login_as(client, "kabir@reviewer.example")
    assert client.get("/api/v1/clients").status_code == 403
    assert client.get("/api/v1/clients?firm_id=FIRM-A").status_code == 403
    assert client.get("/api/v1/clients?firm_id=FIRM-B").status_code == 404
    assert client.get("/api/v1/matters/A-ACQ-001").status_code == 200
    assert client.get("/api/v1/matters/A-RESTRICTED-002").status_code == 404
    client.post("/api/v1/auth/logout")

    # Multi-firm user (Partner in their own firm, invited_reviewer in FIRM-A):
    # GET /api/v1/clients only returns own firm's clients and excludes FIRM-A.
    login_as(client, "maya@mehtarao.example")
    client.post("/api/v1/auth/logout")
    reg = _register_user(client, full_name="Multi Role", email="multi.role@external.example")
    user_id = reg["user"]["id"]
    ws = client.post("/api/v1/workspaces", json={"name": "External Advisory LLP"})
    assert ws.status_code == 201
    own_firm_id = ws.json()["firm"]["id"]
    assert client.post("/api/v1/clients", json={"name": "Own Firm Client"}).status_code == 201
    db_session.add(
        FirmMembership(
            firm_id="FIRM-A",
            user_id=user_id,
            role="invited_reviewer",
            status="active",
        )
    )
    db_session.commit()

    listed = client.get("/api/v1/clients")
    assert listed.status_code == 200
    assert [c["firm_id"] for c in listed.json()] == [own_firm_id]
    assert client.get("/api/v1/clients?firm_id=FIRM-A").status_code == 403


def test_invitation_exact_email_match_and_invalid_token(
    client: TestClient,
    db_session: Session,
) -> None:
    login_as(client, "maya@mehtarao.example")
    inv_resp = client.post(
        "/api/v1/matters/A-RESTRICTED-002/invitations",
        json={"invited_email": "Exact.Invite@External.EXAMPLE", "role": "editor"},
    )
    assert inv_resp.status_code == 201
    token = inv_resp.json()["token"]
    client.post("/api/v1/auth/logout")

    # Wrong newly registered user cannot claim token and does not consume it.
    wrong_reg = _register_user(
        client,
        full_name="Wrong Person",
        email="wrong.person@external.example",
    )
    wrong_id = wrong_reg["user"]["id"]
    wrong_accept = client.post("/api/v1/invitations/accept", json={"token": token})
    assert wrong_accept.status_code == 403
    assert "Exact.Invite" not in wrong_accept.text
    assert "FIRM-A" not in wrong_accept.text
    assert (
        db_session.scalar(select(FirmMembership).where(FirmMembership.user_id == wrong_id)) is None
    )

    # Bogus token returns 404.
    bad_token = client.post(
        "/api/v1/invitations/accept",
        json={"token": "nonexistent-invitation-token-123456"},
    )
    assert bad_token.status_code == 404
    client.post("/api/v1/auth/logout")

    # Exact invited user (lowercase) succeeds.
    _register_user(
        client,
        full_name="Exact Person",
        email="exact.invite@external.example",
    )
    exact_accept = client.post("/api/v1/invitations/accept", json={"token": token})
    assert exact_accept.status_code == 200


def test_revoked_firm_member_cannot_accept_invitation(
    client: TestClient,
    db_session: Session,
) -> None:
    login_as(client, "maya@mehtarao.example")
    inv_resp = client.post(
        "/api/v1/matters/A-RESTRICTED-002/invitations",
        json={"invited_email": "nisha@mehtarao.example", "role": "editor"},
    )
    assert inv_resp.status_code == 201
    token = inv_resp.json()["token"]
    client.post("/api/v1/auth/logout")

    nisha_fm = db_session.scalar(
        select(FirmMembership).where(
            FirmMembership.user_id == "A-EDITOR-2",
            FirmMembership.firm_id == "FIRM-A",
        )
    )
    assert nisha_fm is not None
    nisha_fm.status = "revoked"
    db_session.commit()

    login_as(client, "nisha@mehtarao.example")
    resp = client.post("/api/v1/invitations/accept", json={"token": token})
    assert resp.status_code == 403

    inv = db_session.scalar(select(Invitation).where(Invitation.token_hash == hash_token(token)))
    assert inv is not None
    assert inv.used_at is None


def test_partner_role_cannot_be_created_or_accepted_via_invitation(
    client: TestClient,
    db_session: Session,
) -> None:
    login_as(client, "maya@mehtarao.example")
    bad_role = client.post(
        "/api/v1/matters/A-ACQ-001/invitations",
        json={"invited_email": "aspiring.partner@external.example", "role": "partner"},
    )
    assert bad_role.status_code == 422

    # Even if an invitation row were forced to 'partner', accept_invitation blocks escalation.
    valid_inv = client.post(
        "/api/v1/matters/A-RESTRICTED-002/invitations",
        json={"invited_email": "aspiring.partner@external.example", "role": "editor"},
    )
    assert valid_inv.status_code == 201
    token = valid_inv.json()["token"]
    inv = db_session.scalar(select(Invitation).where(Invitation.token_hash == hash_token(token)))
    assert inv is not None
    inv.role = "partner"
    db_session.commit()
    client.post("/api/v1/auth/logout")

    reg = _register_user(
        client,
        full_name="Aspiring Partner",
        email="aspiring.partner@external.example",
    )
    user_id = reg["user"]["id"]
    accept = client.post("/api/v1/invitations/accept", json={"token": token})
    assert accept.status_code == 403
    assert db_session.scalar(select(FirmMembership).where(FirmMembership.user_id == user_id)) is None


def test_concurrent_new_user_invitation_acceptance_is_atomic(tmp_path: Path) -> None:
    db_file = tmp_path / "concurrent_invite.db"
    engine = create_engine(
        f"sqlite:///{db_file}",
        connect_args={"check_same_thread": False, "timeout": 30},
        future=True,
    )

    @event.listens_for(engine, "connect")
    def _configure_sqlite(dbapi_conn, _record) -> None:
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA foreign_keys = ON;")
        cursor.execute("PRAGMA journal_mode = WAL;")
        cursor.close()

    Base.metadata.create_all(bind=engine)
    SessionCls = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)

    with SessionCls() as setup_db:
        seed_database(setup_db, demo_password=get_settings().demo_password)

    def _make_client() -> TestClient:
        app = create_app()

        def _override_db():
            with SessionCls() as session:
                yield session

        app.dependency_overrides[get_db] = _override_db
        tc = TestClient(app)
        attach_csrf_propagation(tc)
        return tc

    with _make_client() as tc_setup:
        login_as(tc_setup, "maya@mehtarao.example")
        inv_resp = tc_setup.post(
            "/api/v1/matters/A-RESTRICTED-002/invitations",
            json={"invited_email": "race.invite@external.example", "role": "editor"},
        )
        assert inv_resp.status_code == 201
        token = inv_resp.json()["token"]
        tc_setup.post("/api/v1/auth/logout")
        reg = _register_user(
            tc_setup,
            full_name="Race Invitee",
            email="race.invite@external.example",
        )
        invitee_id = reg["user"]["id"]

    barrier = threading.Barrier(2)

    def _worker_accept() -> int:
        with _make_client() as tc:
            resp_login = tc.post(
                "/api/v1/auth/login",
                json={"email": "race.invite@external.example", "password": "StrongPass123!"},
            )
            assert resp_login.status_code == 200
            barrier.wait(timeout=5)
            resp = tc.post("/api/v1/invitations/accept", json={"token": token})
            return resp.status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(_worker_accept)
        f2 = pool.submit(_worker_accept)
        statuses = sorted([f1.result(), f2.result()])

    assert statuses == [200, 409], f"Expected [200, 409], got {statuses}"

    with SessionCls() as verify_db:
        fm_count = verify_db.scalar(
            select(func.count())
            .select_from(FirmMembership)
            .where(FirmMembership.user_id == invitee_id)
        )
        mm_count = verify_db.scalar(
            select(func.count())
            .select_from(MatterMembership)
            .where(MatterMembership.user_id == invitee_id)
        )
        assert fm_count == 1
        assert mm_count == 1
    engine.dispose()
