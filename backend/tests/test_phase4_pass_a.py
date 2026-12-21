"""Phase 4 Pass A tests: last-partner protection and concurrent removal safety."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import os

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session, sessionmaker

from app.config import get_settings
from app.db import get_db
from app.main import create_app
from app.models.matter import MatterMembership
from app.seed import seed_database
from tests.conftest import attach_csrf_propagation, login_as

PG_TEST_URL = os.environ.get("VAIDH_TEST_POSTGRES_URL")


def test_partner_cannot_remove_self_when_last_active_partner(client: TestClient) -> None:
    login_as(client, "maya@mehtarao.example")
    resp = client.delete("/api/v1/matters/A-ACQ-001/members/A-PARTNER")
    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "last_partner_protected"

    # Non-partner removal still works normally while Maya remains active partner.
    ok = client.delete("/api/v1/matters/A-ACQ-001/members/A-EDITOR-2")
    assert ok.status_code == 200
    assert ok.json()["status"] == "revoked"


def test_partner_can_remove_other_partner_when_multiple_exist_but_not_last(
    client: TestClient,
    db_session: Session,
) -> None:
    # Promote Arjun to a second partner on A-ACQ-001.
    arjun_mm = db_session.scalar(
        select(MatterMembership).where(
            MatterMembership.matter_id == "A-ACQ-001",
            MatterMembership.user_id == "A-EDITOR-1",
        )
    )
    assert arjun_mm is not None
    arjun_mm.role = "partner"
    db_session.commit()

    # Maya removes Arjun (2 -> 1 active partner): succeeds.
    login_as(client, "maya@mehtarao.example")
    first = client.delete("/api/v1/matters/A-ACQ-001/members/A-EDITOR-1")
    assert first.status_code == 200
    assert first.json()["status"] == "revoked"

    # Maya tries to remove herself now that she is the last active partner: 409.
    second = client.delete("/api/v1/matters/A-ACQ-001/members/A-PARTNER")
    assert second.status_code == 409
    assert second.json()["error"]["code"] == "last_partner_protected"


def test_non_partner_cannot_remove_members(client: TestClient) -> None:
    login_as(client, "arjun@mehtarao.example")
    assert client.delete("/api/v1/matters/A-ACQ-001/members/A-EDITOR-2").status_code == 403
    client.post("/api/v1/auth/logout")

    login_as(client, "kabir@reviewer.example")
    assert client.delete("/api/v1/matters/A-ACQ-001/members/A-EDITOR-2").status_code == 403


@pytest.mark.skipif(not PG_TEST_URL, reason="VAIDH_TEST_POSTGRES_URL not set")
def test_postgres_concurrent_mutual_partner_removal_keeps_one_active_partner() -> None:
    assert PG_TEST_URL is not None
    engine = create_engine(PG_TEST_URL, future=True)
    SessionCls = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)

    with SessionCls() as setup_db:
        seed_database(setup_db, demo_password=get_settings().demo_password)
        arjun_mm = setup_db.scalar(
            select(MatterMembership).where(
                MatterMembership.matter_id == "A-ACQ-001",
                MatterMembership.user_id == "A-EDITOR-1",
            )
        )
        assert arjun_mm is not None
        arjun_mm.role = "partner"
        arjun_mm.status = "active"
        maya_mm = setup_db.scalar(
            select(MatterMembership).where(
                MatterMembership.matter_id == "A-ACQ-001",
                MatterMembership.user_id == "A-PARTNER",
            )
        )
        assert maya_mm is not None
        maya_mm.role = "partner"
        maya_mm.status = "active"
        setup_db.commit()

    import threading

    barrier = threading.Barrier(2)

    def _remove_other(actor_email: str, target_user_id: str) -> int:
        app = create_app()

        def _override_db():
            with SessionCls() as s:
                yield s

        app.dependency_overrides[get_db] = _override_db
        with TestClient(app) as tc:
            attach_csrf_propagation(tc)
            login_as(tc, actor_email)
            barrier.wait(timeout=5)
            resp = tc.delete(f"/api/v1/matters/A-ACQ-001/members/{target_user_id}")
            return resp.status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(_remove_other, "maya@mehtarao.example", "A-EDITOR-1")
        f2 = pool.submit(_remove_other, "arjun@mehtarao.example", "A-PARTNER")
        statuses = sorted([f1.result(), f2.result()])

    # Depending on whether the losing request arrives before or after the winner commits,
    # PostgreSQL row locking produces either [200, 409] (last_partner_protected) or [200, 404]
    # (loser's own membership already revoked before require_matter_action ran).
    assert statuses in ([200, 409], [200, 404]), (
        f"Expected exactly one 200 and one 409/404, got {statuses}"
    )

    with SessionCls() as check_db:
        active_partners = check_db.scalar(
            select(func.count())
            .select_from(MatterMembership)
            .where(
                MatterMembership.matter_id == "A-ACQ-001",
                MatterMembership.role == "partner",
                MatterMembership.status == "active",
            )
        )
        assert active_partners == 1
    engine.dispose()
