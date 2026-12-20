"""Test Alembic migration 0008_ai_intelligence upgrade and downgrade integrity."""

from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect

BACKEND_DIR = Path(__file__).resolve().parent.parent


def test_migration_0008_upgrade_and_downgrade(tmp_path: Path, monkeypatch) -> None:
    db_file = tmp_path / "mig0008.db"
    db_url = f"sqlite:///{db_file}"
    monkeypatch.setenv("VAIDH_DATABASE_URL", db_url)
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)

    command.upgrade(cfg, "head")
    eng = create_engine(f"sqlite:///{db_file}")
    tables = set(inspect(eng).get_table_names())
    assert {
        "ai_case_instructions",
        "ai_requests",
        "ai_attempts",
        "ai_suggestions",
        "ai_feedback",
    }.issubset(tables)

    command.downgrade(cfg, "0007_realtime_sync_seq")
    tables_after_down = set(inspect(eng).get_table_names())
    assert "ai_requests" not in tables_after_down
    assert "ai_suggestions" not in tables_after_down
    assert "editable_documents" in tables_after_down

    command.upgrade(cfg, "0008_ai_intelligence")
    tables_reup = set(inspect(eng).get_table_names())
    assert "ai_requests" in tables_reup
    eng.dispose()
