"""Milestone 5 Phase 1 tests: WebSocket auth, CSWSH, authz, presence, sync_seq, and migration 0007."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, inspect, select
from sqlalchemy.orm import Session
from starlette.websockets import WebSocketDisconnect

from app.config import get_settings
from app.models.editor import EditableDocument
from app.models.identity import UserSession
from app.models.matter import MatterMembership
from app.realtime.hub import get_realtime_hub
from app.realtime.schemas import (
    WS_CLOSE_NOT_FOUND,
    WS_CLOSE_UNAUTHORIZED,
)
from tests.conftest import login_as

# Seeded IDs and accounts from sample_data/seed_data.json
SAHYADRI_MATTER_ID = "A-ACQ-001"
MAYA = "maya@mehtarao.example"  # partner on Sahyadri & Aravali
ARJUN = "arjun@mehtarao.example"  # editor on Sahyadri & Aravali
NISHA = "nisha@mehtarao.example"  # editor on Sahyadri ONLY
KABIR = "kabir@reviewer.example"  # invited_reviewer on Sahyadri ONLY
LEENA = "leena@iyermenon.example"  # partner on Malabar (FIRM-B)

VALID_ORIGIN = "http://localhost:3000"


@pytest.fixture(autouse=True)
def _reset_hub() -> None:
    hub = get_realtime_hub()
    hub.reset()
    yield
    hub.reset()


def _create_editable_doc(client: TestClient, matter_id: str = SAHYADRI_MATTER_ID) -> dict:
    resp = client.post(
        f"/api/v1/matters/{matter_id}/editable-documents",
        json={"title": "M5 Realtime Test Draft", "change_summary": "Initial"},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def test_ws_rejects_unauthenticated_before_accept(client: TestClient) -> None:
    login_as(client, MAYA)
    doc = _create_editable_doc(client)
    client.post("/api/v1/auth/logout")

    with pytest.raises(WebSocketDisconnect) as exc_info:
        with client.websocket_connect(
            f"/api/v1/ws/editable-documents/{doc['id']}",
            headers={"Origin": VALID_ORIGIN},
        ):
            pass
    assert exc_info.value.code == WS_CLOSE_UNAUTHORIZED


def test_ws_rejects_missing_or_mismatched_origin_cswsh(client: TestClient) -> None:
    login_as(client, MAYA)
    doc = _create_editable_doc(client)

    # Missing Origin header
    with pytest.raises(WebSocketDisconnect) as exc_info:
        with client.websocket_connect(f"/api/v1/ws/editable-documents/{doc['id']}"):
            pass
    assert exc_info.value.code == WS_CLOSE_UNAUTHORIZED

    # Mismatched Origin header
    with pytest.raises(WebSocketDisconnect) as exc_info:
        with client.websocket_connect(
            f"/api/v1/ws/editable-documents/{doc['id']}",
            headers={"Origin": "https://evil.example"},
        ):
            pass
    assert exc_info.value.code == WS_CLOSE_UNAUTHORIZED


def test_ws_rejects_revoked_and_expired_sessions(
    client: TestClient,
    db_session: Session,
) -> None:
    login_as(client, MAYA)
    doc = _create_editable_doc(client)

    session_obj = db_session.scalar(select(UserSession).order_by(UserSession.created_at.desc()))
    assert session_obj is not None

    # Expire session directly in DB
    session_obj.expires_at = datetime.now(timezone.utc) - timedelta(minutes=5)
    db_session.commit()

    with pytest.raises(WebSocketDisconnect) as exc_info:
        with client.websocket_connect(
            f"/api/v1/ws/editable-documents/{doc['id']}",
            headers={"Origin": VALID_ORIGIN},
        ):
            pass
    assert exc_info.value.code == WS_CLOSE_UNAUTHORIZED

    # Restore expiry, revoke session instead
    session_obj.expires_at = datetime.now(timezone.utc) + timedelta(hours=1)
    session_obj.revoked_at = datetime.now(timezone.utc)
    db_session.commit()

    with pytest.raises(WebSocketDisconnect) as exc_info:
        with client.websocket_connect(
            f"/api/v1/ws/editable-documents/{doc['id']}",
            headers={"Origin": VALID_ORIGIN},
        ):
            pass
    assert exc_info.value.code == WS_CLOSE_UNAUTHORIZED


def test_ws_rejects_cross_firm_and_missing_doc_with_non_leaking_4404(client: TestClient) -> None:
    # Partner creates doc on Sahyadri matter
    login_as(client, MAYA)
    doc = _create_editable_doc(client)
    client.post("/api/v1/auth/logout")

    # Cross-firm user (Malabar) cannot subscribe and gets 4404
    login_as(client, LEENA)
    with pytest.raises(WebSocketDisconnect) as exc_cross:
        with client.websocket_connect(
            f"/api/v1/ws/editable-documents/{doc['id']}",
            headers={"Origin": VALID_ORIGIN},
        ):
            pass
    assert exc_cross.value.code == WS_CLOSE_NOT_FOUND

    # Non-existent document ID returns identical 4404
    with pytest.raises(WebSocketDisconnect) as exc_missing:
        with client.websocket_connect(
            "/api/v1/ws/editable-documents/nonexistent-doc-id",
            headers={"Origin": VALID_ORIGIN},
        ):
            pass
    assert exc_missing.value.code == WS_CLOSE_NOT_FOUND


def test_ws_ping_pong_sync_and_presence_update(
    client: TestClient,
    db_session: Session,
) -> None:
    login_as(client, ARJUN)
    doc = _create_editable_doc(client)
    branches_resp = client.get(f"/api/v1/editable-documents/{doc['id']}/branches")
    assert branches_resp.status_code == 200
    main_branch_id = branches_resp.json()[0]["id"]

    with client.websocket_connect(
        f"/api/v1/ws/editable-documents/{doc['id']}",
        headers={"Origin": VALID_ORIGIN},
    ) as ws:
        # 1. Initial presence snapshot with sync_seq = 0
        snapshot = ws.receive_json()
        assert snapshot["type"] == "presence_snapshot"
        assert snapshot["editable_document_id"] == doc["id"]
        assert snapshot["seq"] == 0
        assert len(snapshot["participants"]) == 1
        assert snapshot["participants"][0]["state"] == "viewing"

        # 2. Ping/pong heartbeat
        ws.send_json({"type": "ping"})
        pong = ws.receive_json()
        assert pong["type"] == "pong"

        # 3. Sync ok when client matches DB sync_seq
        ws.send_json({"type": "sync", "last_seq": 0})
        sync_ok = ws.receive_json()
        assert sync_ok["type"] == "sync_ok"
        assert sync_ok["seq"] == 0

        # 4. Simulate persisted sync_seq advance -> sync_required
        editable_doc = db_session.get(EditableDocument, doc["id"])
        assert editable_doc is not None
        editable_doc.sync_seq = 3
        db_session.commit()

        ws.send_json({"type": "sync", "last_seq": 0})
        sync_req = ws.receive_json()
        assert sync_req["type"] == "sync_required"
        assert sync_req["seq"] == 3

        # 5. Presence update with valid branch and focused_block_id
        ws.send_json(
            {
                "type": "presence_update",
                "branch_id": main_branch_id,
                "focused_block_id": "blk_001",
                "state": "editing",
            }
        )
        pres = ws.receive_json()
        assert pres["type"] == "presence_updated"
        assert pres["branch_id"] == main_branch_id
        assert pres["participants"][0]["focused_block_id"] == "blk_001"
        assert pres["participants"][0]["state"] == "editing"

        # 6. Reject unknown/write-like payloads without mutating document
        ws.send_json({"type": "save_revision", "content": {"blocks": []}})
        err = ws.receive_json()
        assert err["type"] == "error"
        assert err["code"] == "unsupported_message_type"

        # 7. Reject unexpected extra fields on valid message types (no plaintext smuggling)
        ws.send_json({"type": "ping", "text": "confidential clause"})
        err_extra = ws.receive_json()
        assert err_extra["type"] == "error"
        assert err_extra["code"] == "invalid_message"


def test_ws_invited_reviewer_forced_to_viewing_presence(client: TestClient) -> None:
    login_as(client, MAYA)
    doc = _create_editable_doc(client)
    client.post("/api/v1/auth/logout")

    login_as(client, KABIR)
    with client.websocket_connect(
        f"/api/v1/ws/editable-documents/{doc['id']}",
        headers={"Origin": VALID_ORIGIN},
    ) as ws:
        snapshot = ws.receive_json()
        assert snapshot["type"] == "presence_snapshot"
        assert snapshot["participants"][0]["role"] == "invited_reviewer"

        ws.send_json({"type": "presence_update", "state": "editing"})
        pres = ws.receive_json()
        assert pres["type"] == "presence_updated"
        assert pres["participants"][0]["state"] == "viewing"


def test_ws_revoked_membership_disconnects_on_ping(
    client: TestClient,
    db_session: Session,
) -> None:
    login_as(client, ARJUN)
    doc = _create_editable_doc(client)

    with client.websocket_connect(
        f"/api/v1/ws/editable-documents/{doc['id']}",
        headers={"Origin": VALID_ORIGIN},
    ) as ws:
        snapshot = ws.receive_json()
        assert snapshot["type"] == "presence_snapshot"

        # Revoke editor's matter membership directly in DB
        membership = db_session.scalar(
            select(MatterMembership).where(
                MatterMembership.matter_id == SAHYADRI_MATTER_ID,
                MatterMembership.user_id == snapshot["participants"][0]["user_id"],
            )
        )
        assert membership is not None
        membership.status = "revoked"
        db_session.commit()

        # Next ping re-checks authorization, emits access_revoked, and closes with 4404
        ws.send_json({"type": "ping"})
        revoked = ws.receive_json()
        assert revoked["type"] == "access_revoked"
        with pytest.raises(WebSocketDisconnect) as exc_info:
            ws.receive_json()
        assert exc_info.value.code == WS_CLOSE_NOT_FOUND


def test_migration_0007_adds_and_drops_sync_seq(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend_dir = Path(__file__).resolve().parent.parent
    db_file = tmp_path / "mig_0007.db"
    monkeypatch.setenv("VAIDH_DATABASE_URL", f"sqlite:///{db_file}")

    alembic_cfg = Config(str(backend_dir / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(backend_dir / "alembic"))

    # Upgrade to head (0007_realtime_sync_seq)
    command.upgrade(alembic_cfg, "head")
    eng = create_engine(f"sqlite:///{db_file}", future=True)
    cols_head = {c["name"] for c in inspect(eng).get_columns("editable_documents")}
    assert "sync_seq" in cols_head
    eng.dispose()

    # Downgrade one step and verify column removed cleanly
    command.downgrade(alembic_cfg, "0006_m4_corrective_integrity")
    eng2 = create_engine(f"sqlite:///{db_file}", future=True)
    cols_prev = {c["name"] for c in inspect(eng2).get_columns("editable_documents")}
    assert "sync_seq" not in cols_prev
    eng2.dispose()

    # Upgrade back to head cleanly
    command.upgrade(alembic_cfg, "head")
    eng3 = create_engine(f"sqlite:///{db_file}", future=True)
    cols_reup = {c["name"] for c in inspect(eng3).get_columns("editable_documents")}
    assert "sync_seq" in cols_reup
    eng3.dispose()


def test_ws_origin_allowed_normalization_and_strict_rejections(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace
    from app.realtime.ws import _origin_allowed

    expected = "https://vaidh-kappa.vercel.app"
    # Exact match, case normalization, and trailing slash handling.
    assert _origin_allowed(SimpleNamespace(headers={"origin": "https://vaidh-kappa.vercel.app"}), expected) is True
    assert _origin_allowed(SimpleNamespace(headers={"origin": "HTTPS://VAIDH-KAPPA.VERCEL.APP"}), expected) is True
    assert _origin_allowed(SimpleNamespace(headers={"origin": "https://vaidh-kappa.vercel.app/"}), expected) is True
    assert _origin_allowed(SimpleNamespace(headers={"origin": "https://vaidh-kappa.vercel.app"}), expected + "/") is True

    # Reject different host, different scheme, missing Origin, and null Origin.
    assert _origin_allowed(SimpleNamespace(headers={"origin": "https://evil.example"}), expected) is False
    assert _origin_allowed(SimpleNamespace(headers={"origin": "http://vaidh-kappa.vercel.app"}), expected) is False
    assert _origin_allowed(SimpleNamespace(headers={}), expected) is False
    assert _origin_allowed(SimpleNamespace(headers={"origin": "null"}), expected) is False

    # End-to-end WebSocket handshake with normalized Origin and strict rejections.
    monkeypatch.setenv("VAIDH_FRONTEND_ORIGIN", "https://vaidh-kappa.vercel.app/")
    login_as(client, MAYA)
    doc = _create_editable_doc(client)

    with client.websocket_connect(
        f"/api/v1/ws/editable-documents/{doc['id']}",
        headers={"Origin": "HTTPS://VAIDH-KAPPA.VERCEL.APP"},
    ) as ws:
        snapshot = ws.receive_json()
        assert snapshot["type"] == "presence_snapshot"

    with pytest.raises(WebSocketDisconnect) as exc_scheme:
        with client.websocket_connect(
            f"/api/v1/ws/editable-documents/{doc['id']}",
            headers={"Origin": "http://vaidh-kappa.vercel.app"},
        ):
            pass
    assert exc_scheme.value.code == WS_CLOSE_UNAUTHORIZED

    with pytest.raises(WebSocketDisconnect) as exc_host:
        with client.websocket_connect(
            f"/api/v1/ws/editable-documents/{doc['id']}",
            headers={"Origin": "https://vaidh-kappa.vercel.app.evil.example"},
        ):
            pass
    assert exc_host.value.code == WS_CLOSE_UNAUTHORIZED
