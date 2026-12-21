"""Workspace (firm) creation and onboarding routes."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.auth import build_user_summary
from app.config import get_settings
from app.db import get_db
from app.models.identity import Firm, FirmMembership, User
from app.schemas.auth import FirmSummary, WorkspaceCreateRequest, WorkspaceCreateResponse
from app.security.audit import record_audit_event
from app.security.auth import get_current_user
from app.security.rate_limit import get_rate_limiter

router = APIRouter(prefix="/workspaces", tags=["workspaces"])


def _normalize_workspace_name(raw_name: str) -> str:
    return " ".join(raw_name.strip().split())


@router.post("", response_model=WorkspaceCreateResponse, status_code=status.HTTP_201_CREATED)
def create_workspace(
    payload: WorkspaceCreateRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> WorkspaceCreateResponse:
    """Create a new workspace (firm) and grant the authenticated creator the `partner` role.

    Security invariants:
    - Never grants access to an existing firm (firm ID is always server-generated).
    - Role is always assigned server-side as `partner` (the highest role in FirmMembership).
    - Creation of Firm, FirmMembership, and audit event is strictly atomic.
    """
    settings = get_settings()
    allowed, retry_after = get_rate_limiter().consume(
        f"workspaces.create:{user.id}",
        max_attempts=settings.workspace_create_rate_limit_attempts,
        window_seconds=settings.workspace_create_rate_limit_window_seconds,
    )
    if not allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many workspace creation attempts. Please try again later.",
            headers={"Retry-After": str(retry_after)},
        )

    workspace_name = _normalize_workspace_name(payload.name)
    if len(workspace_name) < 2:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={
                "code": "invalid_workspace_name",
                "message": "Workspace name must be at least 2 characters.",
            },
        )

    # Prevent accidental duplicate workspaces with the same name for the same user.
    duplicate = db.scalar(
        select(Firm.id)
        .join(FirmMembership, FirmMembership.firm_id == Firm.id)
        .where(
            FirmMembership.user_id == user.id,
            FirmMembership.status == "active",
            func.lower(Firm.name) == workspace_name.lower(),
        )
    )
    if duplicate is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "workspace_already_exists",
                "message": "You already belong to a workspace with this name.",
            },
        )

    firm_id = f"firm-{uuid.uuid4().hex[:16]}"
    firm = Firm(id=firm_id, name=workspace_name)
    membership = FirmMembership(
        firm_id=firm_id,
        user_id=user.id,
        role="partner",
        status="active",
    )

    try:
        db.add(firm)
        db.flush()
        db.add(membership)
        record_audit_event(
            db,
            actor_user_id=user.id,
            firm_id=firm.id,
            action="workspace.created",
            outcome="succeeded",
            target_type="firm",
            target_id=firm.id,
            metadata={"role": "partner"},
        )
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "workspace_conflict",
                "message": "Unable to create workspace due to a conflict. Please try again.",
            },
        )
    except Exception:
        db.rollback()
        raise

    return WorkspaceCreateResponse(
        firm=FirmSummary(id=firm.id, name=firm.name, role="partner"),
        user=build_user_summary(db, user),
    )
