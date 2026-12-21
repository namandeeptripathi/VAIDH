"""Phase 2 tests: explicit demo mode, safe provisioning, sample docs, and isolation."""

from __future__ import annotations

import base64
from pathlib import Path
import secrets
from unittest.mock import patch

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import (
    DEFAULT_DEMO_PASSWORD,
    ProductionConfigurationError,
    Settings,
    validate_production_settings,
)
from app.import_sources import import_sources_to_workspace
from app.models.document import Document
from app.models.identity import Firm, FirmMembership, User
from app.models.matter import Matter, MatterMembership
from app.security.passwords import verify_password
from app.seed import reset_database, seed_database
from app.services.storage import EncryptedFileStorage

STRONG_PROD_DEMO_PW = "EvalDemo-Strong-Pass-2027"


def _prod_demo_settings(**overrides) -> Settings:
    defaults = {
        "env": "production",
        "database_url": "postgresql+psycopg://vaidh_app:placeholder@db.internal:5432/vaidh",
        "frontend_origin": "https://vaidh-kappa.vercel.app",
        "session_cookie_name": "vaidh_session",
        "session_ttl_hours": 24,
        "session_cookie_secure": True,
        "session_cookie_samesite": "none",
        "storage_backend": "database",
        "storage_key_b64": base64.b64encode(secrets.token_bytes(32)).decode("ascii"),
        "storage_key_id": "prod-demo-key-2027",
        "demo_mode_enabled": True,
        "demo_password": STRONG_PROD_DEMO_PW,
    }
    defaults.update(overrides)
    return Settings(**defaults)


def test_production_demo_mode_requires_explicit_strong_non_default_password() -> None:
    # Valid explicit demo config passes.
    validate_production_settings(_prod_demo_settings())

    # Rejects default local demo password.
    with pytest.raises(ProductionConfigurationError, match="insecure local default"):
        validate_production_settings(_prod_demo_settings(demo_password=DEFAULT_DEMO_PASSWORD))

    # Rejects weak password.
    with pytest.raises(ProductionConfigurationError, match="strength requirements"):
        validate_production_settings(_prod_demo_settings(demo_password="short1"))

    # Rejects missing demo password when demo mode is enabled.
    s_missing = Settings(
        env="production",
        database_url="postgresql+psycopg://vaidh_app:placeholder@db.internal:5432/vaidh",
        frontend_origin="https://vaidh-kappa.vercel.app",
        session_cookie_secure=True,
        storage_key_b64=base64.b64encode(secrets.token_bytes(32)).decode("ascii"),
        storage_key_id="prod-demo-key-2027",
        demo_mode_enabled=True,
    )
    with pytest.raises(ProductionConfigurationError, match="VAIDH_DEMO_PASSWORD must be explicitly configured"):
        validate_production_settings(s_missing)

    # Error never leaks the configured password value.
    weak_secret = "weakpass"
    with pytest.raises(ProductionConfigurationError) as exc_info:
        validate_production_settings(_prod_demo_settings(demo_password=weak_secret))
    assert weak_secret not in str(exc_info.value)


def test_production_demo_mode_still_blocks_database_reset(db_session: Session) -> None:
    prod_demo = _prod_demo_settings()
    with patch("app.seed.get_settings", return_value=prod_demo):
        with pytest.raises(ProductionConfigurationError, match="reset is disabled"):
            reset_database(db_session)


def test_demo_status_endpoint_respects_demo_mode_and_never_leaks_passwords(
    client: TestClient,
) -> None:
    # Disabled in production when demo_mode_enabled=False.
    disabled = _prod_demo_settings(demo_mode_enabled=False, demo_password=None)
    with patch("app.api.auth.get_settings", return_value=disabled):
        resp = client.get("/api/v1/auth/demo-status")
        assert resp.status_code == 200
        assert resp.json() == {"demo_mode_enabled": False, "accounts": []}

    # Enabled exposes names, emails, roles, firm names — never passwords.
    enabled = _prod_demo_settings()
    with patch("app.api.auth.get_settings", return_value=enabled):
        resp = client.get("/api/v1/auth/demo-status")
        assert resp.status_code == 200
        body = resp.json()
        assert body["demo_mode_enabled"] is True
        assert len(body["accounts"]) == 5
        assert STRONG_PROD_DEMO_PW not in resp.text
        assert DEFAULT_DEMO_PASSWORD not in resp.text
        emails = {a["email"] for a in body["accounts"]}
        assert emails == {
            "maya@mehtarao.example",
            "arjun@mehtarao.example",
            "nisha@mehtarao.example",
            "kabir@reviewer.example",
            "leena@iyermenon.example",
        }


def _https_client(db_session: Session, test_storage: EncryptedFileStorage) -> TestClient:
    from app.api.documents import get_storage
    from app.db import get_db
    from app.main import create_app
    from tests.conftest import attach_csrf_propagation

    app = create_app()
    app.dependency_overrides[get_db] = lambda: db_session
    app.dependency_overrides[get_storage] = lambda: test_storage
    return attach_csrf_propagation(TestClient(app, base_url="https://testserver"))


def test_demo_accounts_login_when_enabled_and_blocked_when_disabled(
    db_session: Session,
    test_storage: EncryptedFileStorage,
) -> None:
    prod_demo = _prod_demo_settings()
    with (
        patch("app.main.get_settings", return_value=prod_demo),
        patch("app.seed.get_settings", return_value=prod_demo),
        patch("app.api.auth.get_settings", return_value=prod_demo),
    ):
        with _https_client(db_session, test_storage) as client:
            # Idempotent production demo seed updates passwords only when explicitly requested.
            seed_database(db_session, sync_passwords=True)
            seed_database(db_session, sync_passwords=False)

            assert db_session.scalar(select(func.count()).select_from(Firm)) == 2
            assert db_session.scalar(select(func.count()).select_from(User)) == 5
            assert db_session.scalar(select(func.count()).select_from(Matter)) == 3
            assert db_session.scalar(select(func.count()).select_from(FirmMembership)) == 5
            assert db_session.scalar(select(func.count()).select_from(MatterMembership)) == 7

            # Every demo account password is Argon2id hashed and matches STRONG_PROD_DEMO_PW.
            for email, expected_matter_count in (
                ("maya@mehtarao.example", 2),
                ("arjun@mehtarao.example", 2),
                ("nisha@mehtarao.example", 1),
                ("kabir@reviewer.example", 1),
                ("leena@iyermenon.example", 1),
            ):
                user_row = db_session.scalar(select(User).where(User.email == email))
                assert user_row is not None
                assert user_row.password_hash.startswith("$argon2id$")
                assert verify_password(STRONG_PROD_DEMO_PW, user_row.password_hash)

                login = client.post(
                    "/api/v1/auth/login",
                    json={"email": email, "password": STRONG_PROD_DEMO_PW},
                )
                assert login.status_code == 200, login.text
                assert login.json()["user"]["needs_onboarding"] is False

                matters = client.get("/api/v1/matters")
                assert matters.status_code == 200
                assert len(matters.json()) == expected_matter_count

                assert client.post("/api/v1/auth/logout").status_code == 200

            # Public registration still CANNOT claim demo emails even when demo mode is enabled.
            spoof = client.post(
                "/api/v1/auth/register",
                json={
                    "full_name": "Fake Maya",
                    "email": "maya@mehtarao.example",
                    "password": "AnotherStrongPassword1",
                    "password_confirm": "AnotherStrongPassword1",
                },
            )
            assert spoof.status_code == 409

            # When demo mode is disabled, all demo logins are blocked again.
            prod_off = _prod_demo_settings(demo_mode_enabled=False, demo_password=None)
            with patch("app.api.auth.get_settings", return_value=prod_off):
                blocked = client.post(
                    "/api/v1/auth/login",
                    json={"email": "maya@mehtarao.example", "password": STRONG_PROD_DEMO_PW},
                )
                assert blocked.status_code == 401


def test_sample_documents_import_idempotently_and_preserve_isolation(
    db_session: Session,
    test_storage: EncryptedFileStorage,
) -> None:
    first = import_sources_to_workspace(db_session, test_storage)
    assert first["imported_active"] == 8
    assert first["imported_staged"] == 1
    assert first["skipped"] == 0

    second = import_sources_to_workspace(db_session, test_storage)
    assert second["imported_active"] == 0
    assert second["imported_staged"] == 0
    assert second["skipped"] == 9
    assert db_session.scalar(select(func.count()).select_from(Document)) == 9

    # Maya (FIRM-A partner) can access Aravali restricted doc, NOT Malabar (FIRM-B).
    prod_demo = _prod_demo_settings()
    with (
        patch("app.main.get_settings", return_value=prod_demo),
        patch("app.seed.get_settings", return_value=prod_demo),
        patch("app.api.auth.get_settings", return_value=prod_demo),
    ):
        with _https_client(db_session, test_storage) as client:
            seed_database(db_session, sync_passwords=True)
            aravali_doc = db_session.scalar(
                select(Document).where(Document.source_id == "SRC-ARAVALI-BRIEF")
            )
            malabar_doc = db_session.scalar(
                select(Document).where(Document.source_id == "SRC-MALABAR-AGREEMENT")
            )
            assert aravali_doc is not None and malabar_doc is not None

            client.post("/api/v1/auth/login", json={"email": "maya@mehtarao.example", "password": STRONG_PROD_DEMO_PW})
            assert client.get(f"/api/v1/documents/{aravali_doc.id}/preview").status_code == 200
            assert client.get(f"/api/v1/documents/{malabar_doc.id}/preview").status_code == 404
            client.post("/api/v1/auth/logout")

            # Nisha (FIRM-A editor without Aravali access) is denied Aravali & Malabar.
            client.post("/api/v1/auth/login", json={"email": "nisha@mehtarao.example", "password": STRONG_PROD_DEMO_PW})
            assert client.get(f"/api/v1/documents/{aravali_doc.id}/preview").status_code == 404
            assert client.get(f"/api/v1/documents/{malabar_doc.id}/preview").status_code == 404
            client.post("/api/v1/auth/logout")

            # Leena (FIRM-B partner) can access Malabar, NOT Aravali.
            client.post("/api/v1/auth/login", json={"email": "leena@iyermenon.example", "password": STRONG_PROD_DEMO_PW})
            assert client.get(f"/api/v1/documents/{malabar_doc.id}/preview").status_code == 200
            assert client.get(f"/api/v1/documents/{aravali_doc.id}/preview").status_code == 404
            client.post("/api/v1/auth/logout")

            # Newly registered user with their own workspace cannot see demo firms or documents.
            reg = client.post(
                "/api/v1/auth/register",
                json={
                    "full_name": "Independent Counsel",
                    "email": "indie@newpractice.example",
                    "password": "StrongPassword123",
                    "password_confirm": "StrongPassword123",
                },
            )
            assert reg.status_code == 201
            ws = client.post("/api/v1/workspaces", json={"name": "Independent Practice"})
            assert ws.status_code == 201
            assert client.get("/api/v1/matters").json() == []
            assert client.get(f"/api/v1/documents/{aravali_doc.id}/preview").status_code == 404
            assert client.get(f"/api/v1/documents/{malabar_doc.id}/preview").status_code == 404


def test_seed_database_rolls_back_on_partial_failure(db_session: Session) -> None:
    initial_firms = db_session.scalar(select(func.count()).select_from(Firm))
    with patch("app.seed.load_seed_payload", return_value={
        "firms": [{"id": "FIRM-FAIL", "name": "Temp Fail Firm"}],
        "clients": [{"id": "C-FAIL", "firm_id": "NON_EXISTENT_FIRM", "name": "Broken FK"}],
        "users": [],
        "matters": [],
        "matter_memberships": [],
    }):
        with pytest.raises(Exception):
            seed_database(db_session)
    assert db_session.scalar(select(func.count()).select_from(Firm)) == initial_firms


def test_seed_preserves_existing_modifications_and_repairs_missing_relationships(
    db_session: Session,
) -> None:
    from app.models.matter import Client
    from app.security.passwords import hash_password

    # Modify existing demo firm, client, user, matter, and memberships.
    firm_a = db_session.get(Firm, "FIRM-A")
    client_s = db_session.get(Client, "CLIENT-SAHYADRI")
    maya = db_session.get(User, "A-PARTNER")
    matter = db_session.get(Matter, "A-ACQ-001")
    arjun_fm = db_session.scalar(
        select(FirmMembership).where(
            FirmMembership.firm_id == "FIRM-A", FirmMembership.user_id == "A-EDITOR-1"
        )
    )
    nisha_mm = db_session.scalar(
        select(MatterMembership).where(
            MatterMembership.matter_id == "A-ACQ-001", MatterMembership.user_id == "A-EDITOR-2"
        )
    )
    assert all(x is not None for x in (firm_a, client_s, maya, matter, arjun_fm, nisha_mm))

    firm_a.name = "Mehta & Rao Legal (Renamed)"
    client_s.name = "Sahyadri Components Ltd (Edited)"
    maya.full_name = "Maya Sen-Kapoor"
    maya.password_hash = hash_password("CustomMayaPass99")
    matter.name = "Sahyadri Acquisition (Amended)"
    matter.description = "Custom operator description"
    matter.status = "closed"
    arjun_fm.role = "partner"
    arjun_fm.status = "revoked"
    nisha_mm.role = "invited_reviewer"
    nisha_mm.status = "revoked"

    # Delete one required demo membership to confirm repair of missing relationships.
    kabir_mm = db_session.scalar(
        select(MatterMembership).where(
            MatterMembership.matter_id == "A-ACQ-001", MatterMembership.user_id == "A-REVIEWER"
        )
    )
    assert kabir_mm is not None
    db_session.delete(kabir_mm)
    db_session.commit()

    # Re-run provisioning WITHOUT sync_passwords -> modifications survive & missing membership repaired.
    seed_database(db_session, demo_password="NewDemoPassword123", sync_passwords=False)

    db_session.expire_all()
    assert db_session.get(Firm, "FIRM-A").name == "Mehta & Rao Legal (Renamed)"
    assert db_session.get(Client, "CLIENT-SAHYADRI").name == "Sahyadri Components Ltd (Edited)"
    maya_after = db_session.get(User, "A-PARTNER")
    assert maya_after.full_name == "Maya Sen-Kapoor"
    assert verify_password("CustomMayaPass99", maya_after.password_hash)

    matter_after = db_session.get(Matter, "A-ACQ-001")
    assert matter_after.name == "Sahyadri Acquisition (Amended)"
    assert matter_after.description == "Custom operator description"
    assert matter_after.status == "closed"

    arjun_fm_after = db_session.scalar(
        select(FirmMembership).where(
            FirmMembership.firm_id == "FIRM-A", FirmMembership.user_id == "A-EDITOR-1"
        )
    )
    assert arjun_fm_after.role == "partner"
    assert arjun_fm_after.status == "revoked"

    nisha_mm_after = db_session.scalar(
        select(MatterMembership).where(
            MatterMembership.matter_id == "A-ACQ-001", MatterMembership.user_id == "A-EDITOR-2"
        )
    )
    assert nisha_mm_after.role == "invited_reviewer"
    assert nisha_mm_after.status == "revoked"

    repaired_kabir_mm = db_session.scalar(
        select(MatterMembership).where(
            MatterMembership.matter_id == "A-ACQ-001", MatterMembership.user_id == "A-REVIEWER"
        )
    )
    assert repaired_kabir_mm is not None
    assert repaired_kabir_mm.role == "invited_reviewer"
    assert repaired_kabir_mm.status == "active"

    # Explicit sync_passwords=True updates ONLY password_hash, still preserves other modifications.
    seed_database(db_session, demo_password="SyncedDemoPassword456", sync_passwords=True)
    db_session.expire_all()
    maya_synced = db_session.get(User, "A-PARTNER")
    assert maya_synced.full_name == "Maya Sen-Kapoor"
    assert verify_password("SyncedDemoPassword456", maya_synced.password_hash)
    assert db_session.get(Firm, "FIRM-A").name == "Mehta & Rao Legal (Renamed)"
