"""Phase 4 Pass B tests: targeted authorization and role-hierarchy regression coverage."""

from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.document import Document, Folder
from app.models.identity import FirmMembership
from app.models.matter import MatterMembership
from tests.conftest import login_as


def _minimal_pdf() -> bytes:
    import io
    from pypdf import PdfWriter

    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def test_independent_registered_user_cannot_accept_demo_firm_invitation(
    client: TestClient,
) -> None:
    # Partner Maya issues an invitation in FIRM-A for a newly registered independent email.
    login_as(client, "maya@mehtarao.example")
    inv_resp = client.post(
        "/api/v1/matters/A-ACQ-001/invitations",
        json={"invited_email": "indie.invite@newfirm.example", "role": "invited_reviewer"},
    )
    assert inv_resp.status_code == 201
    token = inv_resp.json()["token"]
    client.post("/api/v1/auth/logout")

    # Independent user registers and creates their own separate firm workspace.
    reg = client.post(
        "/api/v1/auth/register",
        json={
            "full_name": "Indie User",
            "email": "indie.invite@newfirm.example",
            "password": "StrongPassword123",
            "password_confirm": "StrongPassword123",
        },
    )
    assert reg.status_code == 201
    ws = client.post("/api/v1/workspaces", json={"name": "Indie Legal LLP"})
    assert ws.status_code == 201

    # Attempting to redeem FIRM-A's invitation MUST be denied (403) and grant no access.
    accept = client.post("/api/v1/invitations/accept", json={"token": token})
    assert accept.status_code == 403
    assert client.get("/api/v1/matters/A-ACQ-001").status_code == 404
    assert client.get("/api/v1/matters").json() == []


def test_cross_firm_and_reviewer_folder_deletion_denied(
    client: TestClient,
    db_session: Session,
) -> None:
    login_as(client, "maya@mehtarao.example")
    created = client.post(
        "/api/v1/matters/A-ACQ-001/folders",
        json={"name": "Audit Protected Folder"},
    )
    assert created.status_code == 201
    folder_id = created.json()["id"]
    client.post("/api/v1/auth/logout")

    # Cross-firm user (Leena, FIRM-B) gets non-leaking 404.
    login_as(client, "leena@iyermenon.example")
    assert client.delete(f"/api/v1/folders/{folder_id}").status_code == 404
    client.post("/api/v1/auth/logout")

    # Same-matter invited_reviewer (Kabir) gets 403.
    login_as(client, "kabir@reviewer.example")
    assert client.delete(f"/api/v1/folders/{folder_id}").status_code == 403

    # Folder remains intact in DB.
    assert db_session.get(Folder, folder_id) is not None


def test_document_move_rejects_target_folder_in_another_matter(
    client: TestClient,
    db_session: Session,
) -> None:
    login_as(client, "maya@mehtarao.example")
    # Create a folder in A-RESTRICTED-002 (different matter, same firm).
    other_folder = client.post(
        "/api/v1/matters/A-RESTRICTED-002/folders",
        json={"name": "Restricted Target Folder"},
    )
    assert other_folder.status_code == 201
    target_folder_id = other_folder.json()["id"]

    # Upload a document into A-ACQ-001.
    up = client.post(
        "/api/v1/matters/A-ACQ-001/documents",
        files={"file": ("move_test.pdf", _minimal_pdf(), "application/pdf")},
    )
    assert up.status_code == 201
    doc_id = up.json()["id"]

    # Moving A-ACQ-001 document into A-RESTRICTED-002 folder MUST fail (404).
    move = client.patch(
        f"/api/v1/documents/{doc_id}/move",
        json={"target_folder_id": target_folder_id},
    )
    assert move.status_code == 404
    db_session.expire_all()
    assert db_session.get(Document, doc_id).folder_id is None


def test_conflicting_firm_and_matter_roles_follow_current_matter_authoritative_policy(
    client: TestClient,
    db_session: Session,
) -> None:
    # 1. Legitimate down-scoping: Nisha (firm role: editor) invited as invited_reviewer on A-RESTRICTED-002.
    login_as(client, "maya@mehtarao.example")
    inv_down = client.post(
        "/api/v1/matters/A-RESTRICTED-002/invitations",
        json={"invited_email": "nisha@mehtarao.example", "role": "invited_reviewer"},
    )
    assert inv_down.status_code == 201
    tok_down = inv_down.json()["token"]
    client.post("/api/v1/auth/logout")

    login_as(client, "nisha@mehtarao.example")
    assert client.post("/api/v1/invitations/accept", json={"token": tok_down}).status_code == 200
    assert client.get("/api/v1/matters/A-RESTRICTED-002").status_code == 200
    assert client.post(
        "/api/v1/matters/A-RESTRICTED-002/folders",
        json={"name": "Should Fail"},
    ).status_code == 403
    client.post("/api/v1/auth/logout")

    # 2. Document current behavior: FirmMembership.role is NOT enforced as a ceiling today.
    # Kabir (firm role: invited_reviewer) can accept an editor invitation in FIRM-A.
    kabir_fm = db_session.scalar(
        select(FirmMembership).where(
            FirmMembership.firm_id == "FIRM-A",
            FirmMembership.user_id == "A-REVIEWER",
        )
    )
    assert kabir_fm is not None and kabir_fm.role == "invited_reviewer"

    login_as(client, "maya@mehtarao.example")
    inv_up = client.post(
        "/api/v1/matters/A-RESTRICTED-002/invitations",
        json={"invited_email": "kabir@reviewer.example", "role": "editor"},
    )
    assert inv_up.status_code == 201
    tok_up = inv_up.json()["token"]
    client.post("/api/v1/auth/logout")

    login_as(client, "kabir@reviewer.example")
    assert client.post("/api/v1/invitations/accept", json={"token": tok_up}).status_code == 200
    kabir_mm = db_session.scalar(
        select(MatterMembership).where(
            MatterMembership.matter_id == "A-RESTRICTED-002",
            MatterMembership.user_id == "A-REVIEWER",
        )
    )
    assert kabir_mm is not None and kabir_mm.role == "editor"
    # MatterMembership.role governs action permissions (can create folder here, still 403 on A-ACQ-001).
    assert client.post(
        "/api/v1/matters/A-RESTRICTED-002/folders",
        json={"name": "Allowed By Matter Editor Role"},
    ).status_code == 201
    assert client.post(
        "/api/v1/matters/A-ACQ-001/folders",
        json={"name": "Denied By Matter Reviewer Role"},
    ).status_code == 403
