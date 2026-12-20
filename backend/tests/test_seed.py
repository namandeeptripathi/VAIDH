"""Seed repeatability, authoritative ID checks, and prompt-loader verification tests."""

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.ai.prompts.loader import load_prompt
from app.models.identity import Firm, FirmMembership, User
from app.models.matter import Client, Matter, MatterMembership
from app.seed import reset_database, seed_database


def test_seed_is_idempotent_and_reset_restores_cleanly(db_session: Session) -> None:
    seed_database(db_session)
    assert db_session.scalar(select(func.count()).select_from(Firm)) == 2
    assert db_session.scalar(select(func.count()).select_from(Client)) == 3
    assert db_session.scalar(select(func.count()).select_from(User)) == 5
    assert db_session.scalar(select(func.count()).select_from(Matter)) == 3
    assert db_session.scalar(select(func.count()).select_from(FirmMembership)) == 5
    assert db_session.scalar(select(func.count()).select_from(MatterMembership)) == 7

    # Verify authoritative names & IDs.
    assert db_session.get(Firm, "FIRM-A").name == "Mehta & Rao Legal"
    assert db_session.get(Firm, "FIRM-B").name == "Iyer & Menon Associates"
    assert db_session.get(Matter, "A-ACQ-001") is not None
    assert db_session.get(Matter, "A-RESTRICTED-002") is not None
    assert db_session.get(Matter, "B-MATTER-001") is not None

    kabir_mm = db_session.scalar(
        select(MatterMembership).where(
            MatterMembership.user_id == "A-REVIEWER",
            MatterMembership.matter_id == "A-ACQ-001",
        )
    )
    assert kabir_mm is not None and kabir_mm.role == "invited_reviewer"

    reset_database(db_session)
    assert db_session.scalar(select(func.count()).select_from(User)) == 0

    seed_database(db_session)
    assert db_session.scalar(select(func.count()).select_from(User)) == 5
    assert db_session.scalar(select(func.count()).select_from(MatterMembership)) == 7


def test_prompt_templates_load_with_versions() -> None:
    for name in (
        "system_prompt.md",
        "rewrite_prompt.md",
        "summarize_prompt.md",
        "compare_prompt.md",
        "issue_detection_prompt.md",
        "correction_prompt.md",
    ):
        tpl = load_prompt(name)
        assert tpl.version == "1.0.0"
        assert len(tpl.sha256) == 64
        assert tpl.content
