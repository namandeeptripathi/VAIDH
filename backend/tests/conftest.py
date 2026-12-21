"""Pytest fixtures providing an isolated SQLite DB, AES-256-GCM storage, and TestClient."""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path
import secrets

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from app.api.documents import get_storage
from app.config import get_settings
from app.db import Base, get_db
from app.main import create_app
import app.models  # noqa: F401
from app.security.rate_limit import get_rate_limiter
from app.seed import seed_database
from app.services.storage import EncryptedFileStorage


@pytest.fixture(autouse=True)
def _reset_rate_limiter() -> Generator[None, None, None]:
    get_rate_limiter().clear()
    yield
    get_rate_limiter().clear()


@pytest.fixture()
def db_session(tmp_path: Path) -> Generator[Session, None, None]:
    db_file = tmp_path / "test_vaidh.db"
    engine = create_engine(
        f"sqlite:///{db_file}",
        connect_args={"check_same_thread": False},
        future=True,
    )

    @event.listens_for(engine, "connect")
    def _set_fk(dbapi_conn, _record) -> None:
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA foreign_keys = ON;")
        cursor.close()

    Base.metadata.create_all(bind=engine)
    TestingSession = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)

    with TestingSession() as session:
        seed_database(session, demo_password=get_settings().demo_password)
        yield session

    engine.dispose()


@pytest.fixture()
def test_storage(tmp_path: Path) -> EncryptedFileStorage:
    return EncryptedFileStorage(
        root_dir=tmp_path / "encrypted_storage",
        key=secrets.token_bytes(32),
        key_id="pytest-key-1",
    )


def attach_csrf_propagation(test_client: TestClient) -> TestClient:
    """Propagate the session-bound X-CSRF-Token header across test-client requests."""
    csrf_state: dict[str, str | None] = {"token": None}
    orig_request = TestClient.request

    def _csrf_request(self, method: str, url, *args, **kwargs):
        headers = dict(kwargs.pop("headers", None) or {})
        has_explicit_csrf = any(k.lower() == "x-csrf-token" for k in headers)
        if (
            method.upper() not in {"GET", "HEAD", "OPTIONS"}
            and not has_explicit_csrf
            and csrf_state["token"]
        ):
            headers["X-CSRF-Token"] = csrf_state["token"]
        if headers:
            kwargs["headers"] = headers
        resp = orig_request(self, method, url, *args, **kwargs)
        resp_token = resp.headers.get("X-CSRF-Token")
        if resp_token:
            csrf_state["token"] = resp_token
        if str(url).endswith("/auth/logout") and resp.status_code == 200:
            csrf_state["token"] = None
        return resp

    test_client.request = _csrf_request.__get__(test_client, TestClient)
    return test_client


@pytest.fixture()
def client(
    db_session: Session,
    test_storage: EncryptedFileStorage,
) -> Generator[TestClient, None, None]:
    app = create_app()

    def _override_get_db() -> Generator[Session, None, None]:
        yield db_session

    def _override_get_storage() -> EncryptedFileStorage:
        return test_storage

    app.dependency_overrides[get_db] = _override_get_db
    app.dependency_overrides[get_storage] = _override_get_storage

    with TestClient(app) as test_client:
        attach_csrf_propagation(test_client)
        yield test_client
    app.dependency_overrides.clear()


def login_as(client: TestClient, email: str) -> dict:
    resp = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": get_settings().demo_password},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()
