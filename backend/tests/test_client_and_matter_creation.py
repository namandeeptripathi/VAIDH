"""Tests for firm client management and legal matter creation workflows."""

from __future__ import annotations

import io
from unittest.mock import patch

from fastapi.testclient import TestClient
from pypdf import PdfWriter
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models.audit import AuditEvent
from app.models.identity import Firm, FirmMembership, User
from app.models.matter import Matter, MatterMembership
from app.security.passwords import hash_password
from app.security.rate_limit import get_rate_limiter
from tests.conftest import login_as


def _sample_pdf_bytes() -> bytes:
    buf = io.BytesIO()
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    writer.write(buf)
    return buf.getvalue()


def test_partner_can_create_and_list_clients_within_own_firm(
    client: TestClient,
    db_session: Session,
) -> None:
    login_as(client, "maya@mehtarao.example")

    initial = client.get("/api/v1/clients")
    assert initial.status_code == 200
    names = {c["name"] for c in initial.json()}
    assert "Sahyadri Components Private Limited" in names
    assert "Malabar Trading" not in names  # FIRM-B client must never appear

    created = client.post("/api/v1/clients", json={"name": "  Deccan   Holdings LLP  "})
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["name"] == "Deccan Holdings LLP"
    assert body["firm_id"] == "FIRM-A"
    assert body["id"].startswith("CLIENT-")

    # Duplicate client name within same firm (case-insensitive) -> 409.
    dup = client.post("/api/v1/clients", json={"name": "deccan holdings llp"})
    assert dup.status_code == 409
    assert dup.json()["error"]["code"] == "client_already_exists"

    # Cross-firm client creation or listing spoofing firm_id -> 404.
    spoof_create = client.post(
        "/api/v1/clients",
        json={"name": "Unauthorized Client", "firm_id": "FIRM-B"},
    )
    assert spoof_create.status_code == 404

    spoof_list = client.get("/api/v1/clients?firm_id=FIRM-B")
    assert spoof_list.status_code == 404

    # Same client name in a different firm is allowed (tenant-isolated).
    login_as(client, "leena@iyermenon.example")
    other_firm_client = client.post("/api/v1/clients", json={"name": "Deccan Holdings LLP"})
    assert other_firm_client.status_code == 201
    assert other_firm_client.json()["firm_id"] == "FIRM-B"

    audit = db_session.scalar(
        select(AuditEvent)
        .where(AuditEvent.action == "client.created", AuditEvent.target_id == body["id"])
    )
    assert audit is not None
    assert audit.outcome == "succeeded"


def test_editor_can_create_client_and_matter_without_partner_escalation(
    client: TestClient,
    db_session: Session,
) -> None:
    login_as(client, "arjun@mehtarao.example")

    c_resp = client.post("/api/v1/clients", json={"name": "Konkan Logistics Pvt Ltd"})
    assert c_resp.status_code == 201, c_resp.text
    client_id = c_resp.json()["id"]
    assert c_resp.json()["firm_id"] == "FIRM-A"

    m_resp = client.post(
        "/api/v1/matters",
        json={
            "name": "Konkan Freight Agreement",
            "reference": "ED-KONKAN-001",
            "client_id": client_id,
            "description": "Editor-initiated draft matter.",
            "status": "active",
        },
    )
    assert m_resp.status_code == 201, m_resp.text
    detail = m_resp.json()
    assert detail["id"] == "ED-KONKAN-001"
    assert detail["role"] == "editor"
    assert "matter.edit" in detail["permissions"]
    assert "matter.upload" in detail["permissions"]
    assert "matter.approve" not in detail["permissions"]
    assert "matter.merge" not in detail["permissions"]
    assert "matter.members.manage" not in detail["permissions"]

    # Creator receives editor membership; active firm partner receives partner membership.
    arjun_membership = db_session.scalar(
        select(MatterMembership).where(
            MatterMembership.matter_id == "ED-KONKAN-001",
            MatterMembership.user_id == "A-EDITOR-1",
        )
    )
    assert arjun_membership is not None
    assert arjun_membership.role == "editor"
    assert arjun_membership.status == "active"

    maya_membership = db_session.scalar(
        select(MatterMembership).where(
            MatterMembership.matter_id == "ED-KONKAN-001",
            MatterMembership.user_id == "A-PARTNER",
        )
    )
    assert maya_membership is not None
    assert maya_membership.role == "partner"
    assert maya_membership.status == "active"

    # Editor can upload, preview, download, and create drafts on their new matter.
    pdf_bytes = _sample_pdf_bytes()
    upload = client.post(
        "/api/v1/matters/ED-KONKAN-001/documents",
        files={"file": ("freight_contract.pdf", pdf_bytes, "application/pdf")},
    )
    assert upload.status_code == 201
    doc_id = upload.json()["id"]
    assert client.get(f"/api/v1/documents/{doc_id}/preview").content == pdf_bytes
    assert client.get(f"/api/v1/documents/{doc_id}/download").content == pdf_bytes
    assert (
        client.post(
            "/api/v1/matters/ED-KONKAN-001/editable-documents",
            json={"title": "Freight Draft", "change_summary": "Initial"},
        ).status_code
        == 201
    )

    # Editor CANNOT perform Partner-only actions or escalate via any route.
    assert (
        client.post(
            "/api/v1/matters/ED-KONKAN-001/invitations",
            json={"invited_email": "guest@example.com", "role": "invited_reviewer"},
        ).status_code
        == 403
    )
    assert (
        client.delete("/api/v1/matters/ED-KONKAN-001/members/A-PARTNER").status_code
        == 403
    )
    assert client.post("/api/v1/matters/ED-KONKAN-001/reviews/approve-check").status_code == 403
    assert client.post("/api/v1/matters/ED-KONKAN-001/branches/merge-check").status_code == 403

    # Firm Partner (Maya) HAS Partner access on the Editor-created matter and can invite.
    login_as(client, "maya@mehtarao.example")
    maya_detail = client.get("/api/v1/matters/ED-KONKAN-001")
    assert maya_detail.status_code == 200
    assert maya_detail.json()["role"] == "partner"
    invite = client.post(
        "/api/v1/matters/ED-KONKAN-001/invitations",
        json={"invited_email": "nisha@mehtarao.example", "role": "editor"},
    )
    assert invite.status_code == 201
    invite_token = invite.json()["token"]

    # Nisha accepts invitation and gains Editor access; FIRM-B gets 404.
    login_as(client, "nisha@mehtarao.example")
    assert (
        client.post("/api/v1/invitations/accept", json={"token": invite_token}).status_code
        == 200
    )
    assert client.get("/api/v1/matters/ED-KONKAN-001").status_code == 200

    login_as(client, "leena@iyermenon.example")
    assert client.get("/api/v1/matters/ED-KONKAN-001").status_code == 404


def test_editor_cannot_create_matter_when_firm_has_no_active_partner(
    client: TestClient,
    db_session: Session,
) -> None:
    db_session.add(Firm(id="FIRM-NO-PARTNER", name="Orphan Firm"))
    db_session.add(
        User(
            id="U-ORPHAN-ED",
            email="orphan.editor@example.com",
            full_name="Orphan Editor",
            password_hash=hash_password(get_settings().demo_password),
            is_active=True,
        )
    )
    db_session.flush()
    db_session.add(
        FirmMembership(
            firm_id="FIRM-NO-PARTNER",
            user_id="U-ORPHAN-ED",
            role="editor",
            status="active",
        )
    )
    db_session.commit()

    login_as(client, "orphan.editor@example.com")
    c_resp = client.post("/api/v1/clients", json={"name": "Orphan Client"})
    assert c_resp.status_code == 201

    m_resp = client.post(
        "/api/v1/matters",
        json={
            "name": "Ungoverned Matter",
            "reference": "ORPHAN-001",
            "client_id": c_resp.json()["id"],
        },
    )
    assert m_resp.status_code == 409
    assert m_resp.json()["error"]["code"] == "no_active_firm_partner"
    assert db_session.get(Matter, "ORPHAN-001") is None


def test_invited_reviewer_and_firmless_user_cannot_create_client_or_matter(
    client: TestClient,
) -> None:
    login_as(client, "kabir@reviewer.example")
    assert client.post("/api/v1/clients", json={"name": "Forbidden Client"}).status_code == 403
    assert (
        client.post(
            "/api/v1/matters",
            json={"name": "Forbidden Matter", "client_id": "CLIENT-SAHYADRI"},
        ).status_code
        == 403
    )

    # Newly registered user without a firm workspace gets 403.
    reg = client.post(
        "/api/v1/auth/register",
        json={
            "full_name": "Solo Counsel",
            "email": "solo.counsel@example.com",
            "password": "StrongPassword123",
            "password_confirm": "StrongPassword123",
        },
    )
    assert reg.status_code == 201
    assert client.post("/api/v1/clients", json={"name": "No Firm Client"}).status_code == 403
    assert (
        client.post(
            "/api/v1/matters",
            json={"name": "No Firm Matter", "client_id": "CLIENT-SAHYADRI"},
        ).status_code
        == 403
    )


def test_matter_creation_non_leaking_collisions_and_cross_firm_client_rejection(
    client: TestClient,
    db_session: Session,
) -> None:
    login_as(client, "maya@mehtarao.example")

    # Cross-firm client association must be rejected.
    cross_client = client.post(
        "/api/v1/matters",
        json={
            "name": "Cross Firm Attempt",
            "reference": "A-CROSS-001",
            "client_id": "CLIENT-MALABAR",
        },
    )
    assert cross_client.status_code == 404
    assert db_session.get(Matter, "A-CROSS-001") is None

    # Cross-firm firm_id spoofing must be rejected.
    cross_firm = client.post(
        "/api/v1/matters",
        json={
            "name": "Spoofed Firm Matter",
            "reference": "A-SPOOF-001",
            "client_id": "CLIENT-SAHYADRI",
            "firm_id": "FIRM-B",
        },
    )
    assert cross_firm.status_code == 404
    assert db_session.get(Matter, "A-SPOOF-001") is None

    # Valid matter creation with explicit reference.
    created = client.post(
        "/api/v1/matters",
        json={
            "name": "  Litigation   Hold Matter  ",
            "reference": "lit-2026-001",
            "client_id": "CLIENT-SAHYADRI",
            "description": "Initial preservation scope.",
            "status": "open",
        },
    )
    assert created.status_code == 201, created.text
    detail = created.json()
    assert detail["id"] == "LIT-2026-001"
    assert detail["name"] == "Litigation Hold Matter"
    assert detail["client_name"] == "Sahyadri Components Private Limited"
    assert detail["status"] == "open"
    assert detail["role"] == "partner"
    assert "matter.merge" in detail["permissions"]

    # Same-firm and cross-firm duplicate reference both return identical generic non-leaking 409.
    same_firm_dup = client.post(
        "/api/v1/matters",
        json={
            "name": "Duplicate Ref Matter",
            "reference": "LIT-2026-001",
            "client_id": "CLIENT-SAHYADRI",
        },
    )
    cross_firm_dup = client.post(
        "/api/v1/matters",
        json={
            "name": "Cross Firm Ref Probe",
            "reference": "B-MATTER-001",
            "client_id": "CLIENT-SAHYADRI",
        },
    )
    assert same_firm_dup.status_code == cross_firm_dup.status_code == 409
    assert same_firm_dup.json() == cross_firm_dup.json()
    assert (
        same_firm_dup.json()["error"]["message"]
        == "This matter reference is unavailable. Choose another reference."
    )

    # Auto-generated reference when omitted.
    auto_ref = client.post(
        "/api/v1/matters",
        json={
            "name": "Auto Referenced Matter",
            "client_id": "CLIENT-ARAVALI",
        },
    )
    assert auto_ref.status_code == 201
    assert auto_ref.json()["id"].startswith("MTR-")
    assert auto_ref.json()["status"] == "active"

    # Automatic active Partner MatterMembership created.
    membership = db_session.scalar(
        select(MatterMembership).where(
            MatterMembership.matter_id == "LIT-2026-001",
            MatterMembership.user_id == "A-PARTNER",
        )
    )
    assert membership is not None
    assert membership.role == "partner"
    assert membership.status == "active"

    # Audit event recorded.
    audit = db_session.scalar(
        select(AuditEvent).where(
            AuditEvent.action == "matter.created",
            AuditEvent.matter_id == "LIT-2026-001",
        )
    )
    assert audit is not None
    assert audit.outcome == "succeeded"


def test_multifirm_selection_and_rate_limiting(
    client: TestClient,
    db_session: Session,
) -> None:
    # Add FIRM-B editor membership for Maya so she belongs to 2 eligible firms.
    db_session.add(
        FirmMembership(
            firm_id="FIRM-B",
            user_id="A-PARTNER",
            role="editor",
            status="active",
        )
    )
    db_session.commit()

    login_as(client, "maya@mehtarao.example")

    # Omitting firm_id with 2 eligible firms -> 422 firm_selection_required.
    ambiguous_client = client.post("/api/v1/clients", json={"name": "Ambiguous Client"})
    assert ambiguous_client.status_code == 422
    assert ambiguous_client.json()["error"]["code"] == "firm_selection_required"

    # Supplying authorized firm_id succeeds.
    firm_b_client = client.post(
        "/api/v1/clients",
        json={"name": "MultiFirm Client", "firm_id": "FIRM-B"},
    )
    assert firm_b_client.status_code == 201
    assert firm_b_client.json()["firm_id"] == "FIRM-B"

    # Spoofing an unknown/unauthorized firm -> 404.
    assert (
        client.post(
            "/api/v1/clients",
            json={"name": "Ghost Firm Client", "firm_id": "FIRM-UNKNOWN"},
        ).status_code
        == 404
    )

    # Rate-limiting for client and matter creation returns 429 + Retry-After.
    get_rate_limiter().clear()
    settings = get_settings().model_copy(
        update={
            "client_create_rate_limit_attempts": 2,
            "matter_create_rate_limit_attempts": 2,
        }
    )
    with patch("app.api.matters.get_settings", return_value=settings):
        for i in range(2):
            r = client.post(
                "/api/v1/clients",
                json={"name": f"Rate Limited Client {i}", "firm_id": "FIRM-A"},
            )
            assert r.status_code == 201
        blocked_c = client.post(
            "/api/v1/clients",
            json={"name": "Rate Limited Client 3", "firm_id": "FIRM-A"},
        )
        assert blocked_c.status_code == 429
        assert int(blocked_c.headers["Retry-After"]) >= 1

        for i in range(2):
            r = client.post(
                "/api/v1/matters",
                json={
                    "name": f"Rate Limited Matter {i}",
                    "client_id": "CLIENT-SAHYADRI",
                    "firm_id": "FIRM-A",
                },
            )
            assert r.status_code == 201
        blocked_m = client.post(
            "/api/v1/matters",
            json={
                "name": "Rate Limited Matter 3",
                "client_id": "CLIENT-SAHYADRI",
                "firm_id": "FIRM-A",
            },
        )
        assert blocked_m.status_code == 429
        assert int(blocked_m.headers["Retry-After"]) >= 1


def test_new_onboarded_partner_empty_state_create_matter_and_full_workspace_features(
    client: TestClient,
) -> None:
    # Fresh user registers and creates a workspace (0 initial matters).
    reg = client.post(
        "/api/v1/auth/register",
        json={
            "full_name": "Riya Kapoor",
            "email": "riya.kapoor@newfirm.example",
            "password": "StrongPassword123",
            "password_confirm": "StrongPassword123",
        },
    )
    assert reg.status_code == 201
    ws = client.post("/api/v1/workspaces", json={"name": "Kapoor Legal"})
    assert ws.status_code == 201

    assert client.get("/api/v1/matters").json() == []
    assert client.get("/api/v1/clients").json() == []

    new_client = client.post("/api/v1/clients", json={"name": "Vindhya Energy Ltd"})
    assert new_client.status_code == 201
    client_id = new_client.json()["id"]

    created_matter = client.post(
        "/api/v1/matters",
        json={
            "name": "Vindhya Power Purchase Agreement",
            "reference": "KPR-PPA-001",
            "client_id": client_id,
            "description": "PPA negotiation and redlines.",
            "status": "active",
        },
    )
    assert created_matter.status_code == 201
    matter_id = created_matter.json()["id"]

    # Overview & members list
    assert client.get(f"/api/v1/matters/{matter_id}").status_code == 200
    members = client.get(f"/api/v1/matters/{matter_id}/members")
    assert members.status_code == 200
    assert len(members.json()) == 1
    assert members.json()[0]["role"] == "partner"

    # Upload PDF, preview, and download
    pdf_bytes = _sample_pdf_bytes()
    upload = client.post(
        f"/api/v1/matters/{matter_id}/documents",
        files={"file": ("term_sheet.pdf", pdf_bytes, "application/pdf")},
    )
    assert upload.status_code == 201, upload.text
    doc_id = upload.json()["id"]

    preview = client.get(f"/api/v1/documents/{doc_id}/preview")
    assert preview.status_code == 200
    assert preview.content == pdf_bytes

    download = client.get(f"/api/v1/documents/{doc_id}/download")
    assert download.status_code == 200
    assert download.content == pdf_bytes

    # Create editable draft & save revision
    draft = client.post(
        f"/api/v1/matters/{matter_id}/editable-documents",
        json={"title": "PPA Draft v1", "change_summary": "Initial draft"},
    )
    assert draft.status_code == 201, draft.text

    # Cross-firm isolation: FIRM-B partner gets 404.
    login_as(client, "leena@iyermenon.example")
    assert client.get(f"/api/v1/matters/{matter_id}").status_code == 404
    assert client.get(f"/api/v1/documents/{doc_id}/preview").status_code == 404
