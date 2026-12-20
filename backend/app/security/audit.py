"""Safe append-only audit logging helper.

Never pass passwords, session tokens, invitation tokens, or confidential
document contents into metadata.
"""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy.orm import Session

from app.models.audit import AuditEvent


def record_audit_event(
    db: Session,
    *,
    action: str,
    outcome: str,
    actor_user_id: str | None = None,
    firm_id: str | None = None,
    matter_id: str | None = None,
    target_type: str | None = None,
    target_id: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> AuditEvent:
    event = AuditEvent(
        actor_user_id=actor_user_id,
        firm_id=firm_id,
        matter_id=matter_id,
        action=action,
        target_type=target_type,
        target_id=target_id,
        outcome=outcome,
        metadata_json=json.dumps(metadata or {}, sort_keys=True),
    )
    db.add(event)
    return event
