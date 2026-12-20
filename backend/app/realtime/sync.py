"""Helpers for transactional sync_seq increments and pre-delivery authorization checks."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.models.editor import EditableDocument
from app.models.identity import FirmMembership, User, UserSession
from app.models.matter import MatterMembership
from app.realtime.hub import AuthCheckFn, ConnectionEntry, get_realtime_hub
from app.realtime.schemas import ServerEventEnvelope
from app.security.authorization import ROLE_PERMISSIONS, MatterAction


def _as_utc(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def bump_sync_seq(db: Session, editable_document_id: str) -> int:
    """Atomically increment `editable_documents.sync_seq` inside the caller's DB transaction.

    Must be called before `db.commit()` so failed or rolled-back transactions
    never advance the committed synchronization sequence.
    """
    db.execute(
        update(EditableDocument)
        .where(EditableDocument.id == editable_document_id)
        .values(sync_seq=EditableDocument.sync_seq + 1)
    )
    new_seq = db.execute(
        select(EditableDocument.sync_seq).where(EditableDocument.id == editable_document_id)
    ).scalar_one()
    return int(new_seq)


def build_delivery_auth_check(db: Session) -> AuthCheckFn:
    """Return a live DB authorization check executed before each event delivery.

    Queries scalar columns directly so SQLAlchemy's ORM identity map cannot
    serve stale `revoked_at` or membership `status` values.
    """

    def _is_authorized(conn: ConnectionEntry) -> bool:
        now = datetime.now(timezone.utc)
        sess_row = db.execute(
            select(
                UserSession.revoked_at,
                UserSession.expires_at,
                User.is_active,
            )
            .join(User, User.id == UserSession.user_id)
            .where(
                UserSession.id == conn.session_id,
                UserSession.user_id == conn.user_id,
            )
        ).first()
        if not sess_row:
            return False
        revoked_at, expires_at, is_active = sess_row
        if revoked_at is not None or not is_active:
            return False
        if _as_utc(expires_at) <= now:
            return False

        firm_status = db.execute(
            select(FirmMembership.status).where(
                FirmMembership.user_id == conn.user_id,
                FirmMembership.firm_id == conn.firm_id,
            )
        ).scalar_one_or_none()
        if firm_status != "active":
            return False

        matter_row = db.execute(
            select(MatterMembership.status, MatterMembership.role).where(
                MatterMembership.user_id == conn.user_id,
                MatterMembership.matter_id == conn.matter_id,
            )
        ).first()
        if not matter_row:
            return False
        matter_status, matter_role = matter_row
        if matter_status != "active":
            return False
        return MatterAction.READ in ROLE_PERMISSIONS.get(matter_role, frozenset())

    return _is_authorized


def publish_document_event(
    db: Session,
    event: ServerEventEnvelope,
) -> int:
    """Broadcast a metadata-only event strictly after commit with live auth re-checks."""
    return get_realtime_hub().broadcast_after_commit(
        event,
        auth_check=build_delivery_auth_check(db),
    )
