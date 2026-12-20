"""Centralized, deny-by-default authorization service.

Every protected endpoint must authenticate the user and verify:
1. Active firm membership matching the target matter's firm.
2. Active matter membership for the target matter.
3. Explicit action permission for the user's matter role.

Non-leakage policy:
- Callers without active firm + matter membership receive `404 Not Found`
  ("Resource not found.") so matter existence/names are never leaked across
  firms or to unassigned users.
- Active matter members lacking role permission for an action receive
  `403 Forbidden`.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.identity import FirmMembership, User
from app.models.matter import Matter, MatterMembership
from app.security.audit import record_audit_event


class MatterAction(StrEnum):
    READ = "matter.read"
    COMMENT = "matter.comment"
    DOWNLOAD = "matter.download"
    SEARCH = "matter.search"
    UPLOAD = "matter.upload"
    EDIT = "matter.edit"
    BRANCH_CREATE = "matter.branch.create"
    REVIEW_REQUEST = "matter.review.request"
    APPROVE = "matter.approve"
    MERGE = "matter.merge"
    MANAGE_MEMBERS = "matter.members.manage"


ROLE_PERMISSIONS: dict[str, frozenset[MatterAction]] = {
    "partner": frozenset(
        {
            MatterAction.READ,
            MatterAction.COMMENT,
            MatterAction.DOWNLOAD,
            MatterAction.SEARCH,
            MatterAction.UPLOAD,
            MatterAction.EDIT,
            MatterAction.BRANCH_CREATE,
            MatterAction.REVIEW_REQUEST,
            MatterAction.APPROVE,
            MatterAction.MERGE,
            MatterAction.MANAGE_MEMBERS,
        }
    ),
    "editor": frozenset(
        {
            MatterAction.READ,
            MatterAction.COMMENT,
            MatterAction.DOWNLOAD,
            MatterAction.SEARCH,
            MatterAction.UPLOAD,
            MatterAction.EDIT,
            MatterAction.BRANCH_CREATE,
            MatterAction.REVIEW_REQUEST,
        }
    ),
    "invited_reviewer": frozenset(
        {
            MatterAction.READ,
            MatterAction.COMMENT,
            MatterAction.DOWNLOAD,
            MatterAction.SEARCH,
        }
    ),
}


@dataclass(frozen=True)
class AuthorizedMatterContext:
    user: User
    matter: Matter
    firm_membership: FirmMembership
    matter_membership: MatterMembership


class AuthorizationService:
    """Authoritative backend permission evaluator (never cached in cookies)."""

    def __init__(self, db: Session) -> None:
        self.db = db

    def get_active_firm_membership(self, user_id: str, firm_id: str) -> FirmMembership | None:
        stmt = select(FirmMembership).where(
            FirmMembership.user_id == user_id,
            FirmMembership.firm_id == firm_id,
            FirmMembership.status == "active",
        )
        return self.db.scalar(stmt)

    def get_active_matter_membership(self, user_id: str, matter_id: str) -> MatterMembership | None:
        stmt = select(MatterMembership).where(
            MatterMembership.user_id == user_id,
            MatterMembership.matter_id == matter_id,
            MatterMembership.status == "active",
        )
        return self.db.scalar(stmt)

    def require_matter_action(
        self,
        user: User,
        matter_id: str,
        action: MatterAction,
    ) -> AuthorizedMatterContext:
        matter = self.db.get(Matter, matter_id)
        if not matter:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Resource not found.",
            )

        firm_membership = self.get_active_firm_membership(user.id, matter.firm_id)
        if not firm_membership:
            record_audit_event(
                self.db,
                actor_user_id=user.id,
                firm_id=matter.firm_id,
                matter_id=matter.id,
                action=str(action),
                target_type="matter",
                target_id=matter.id,
                outcome="denied",
                metadata={"reason": "cross_firm_or_inactive_firm_membership"},
            )
            self.db.commit()
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Resource not found.",
            )

        matter_membership = self.get_active_matter_membership(user.id, matter.id)
        if not matter_membership:
            record_audit_event(
                self.db,
                actor_user_id=user.id,
                firm_id=matter.firm_id,
                matter_id=matter.id,
                action=str(action),
                target_type="matter",
                target_id=matter.id,
                outcome="denied",
                metadata={"reason": "no_active_matter_membership"},
            )
            self.db.commit()
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Resource not found.",
            )

        allowed_actions = ROLE_PERMISSIONS.get(matter_membership.role, frozenset())
        if action not in allowed_actions:
            record_audit_event(
                self.db,
                actor_user_id=user.id,
                firm_id=matter.firm_id,
                matter_id=matter.id,
                action=str(action),
                target_type="matter",
                target_id=matter.id,
                outcome="denied",
                metadata={"reason": "insufficient_role", "role": matter_membership.role},
            )
            self.db.commit()
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Insufficient permissions for this action.",
            )

        return AuthorizedMatterContext(
            user=user,
            matter=matter,
            firm_membership=firm_membership,
            matter_membership=matter_membership,
        )
