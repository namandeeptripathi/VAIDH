"""Matter, membership, invitation, and permission-guard routes."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.models.identity import Firm, FirmMembership, Invitation, User
from app.models.matter import Client, Matter, MatterMembership
from app.schemas.invitation import (
    InvitationAcceptRequest,
    InvitationAcceptResponse,
    InvitationCreateRequest,
    InvitationCreateResponse,
)
from app.schemas.matter import MatterDetail, MatterMemberItem, MatterSummary
from app.security.audit import record_audit_event
from app.security.auth import get_current_user
from app.security.authorization import (
    ROLE_PERMISSIONS,
    AuthorizationService,
    MatterAction,
)
from app.security.rate_limit import get_rate_limiter
from app.security.tokens import generate_token, hash_token
from app.realtime.hub import get_realtime_hub

router = APIRouter(tags=["matters"])


def _as_utc(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


@router.get("/matters", response_model=list[MatterSummary])
def list_authorized_matters(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[MatterSummary]:
    """Return only matters where the caller holds both active firm and matter membership."""
    stmt = (
        select(Matter, Firm.name, MatterMembership.role)
        .join(Firm, Firm.id == Matter.firm_id)
        .join(
            FirmMembership,
            (FirmMembership.firm_id == Matter.firm_id)
            & (FirmMembership.user_id == user.id)
            & (FirmMembership.status == "active"),
        )
        .join(
            MatterMembership,
            (MatterMembership.matter_id == Matter.id)
            & (MatterMembership.user_id == user.id)
            & (MatterMembership.status == "active"),
        )
        .order_by(Firm.id, Matter.name)
    )
    rows = db.execute(stmt).all()
    return [
        MatterSummary(
            id=matter.id,
            name=matter.name,
            firm_id=matter.firm_id,
            firm_name=firm_name,
            status=matter.status,
            role=role,
        )
        for matter, firm_name, role in rows
    ]


@router.get("/matters/{matter_id}", response_model=MatterDetail)
def get_matter_detail(
    matter_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> MatterDetail:
    authz = AuthorizationService(db)
    ctx = authz.require_matter_action(user, matter_id, MatterAction.READ)
    firm = db.get(Firm, ctx.matter.firm_id)
    client = db.get(Client, ctx.matter.client_id) if ctx.matter.client_id else None
    permissions = sorted(str(p) for p in ROLE_PERMISSIONS.get(ctx.matter_membership.role, frozenset()))
    return MatterDetail(
        id=ctx.matter.id,
        name=ctx.matter.name,
        description=ctx.matter.description,
        firm_id=ctx.matter.firm_id,
        firm_name=firm.name if firm else ctx.matter.firm_id,
        client_name=client.name if client else None,
        status=ctx.matter.status,
        role=ctx.matter_membership.role,
        permissions=permissions,
    )


@router.get("/matters/{matter_id}/members", response_model=list[MatterMemberItem])
def list_matter_members(
    matter_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[MatterMemberItem]:
    authz = AuthorizationService(db)
    authz.require_matter_action(user, matter_id, MatterAction.READ)
    stmt = (
        select(User.id, User.full_name, User.email, MatterMembership.role, MatterMembership.status)
        .join(MatterMembership, MatterMembership.user_id == User.id)
        .where(MatterMembership.matter_id == matter_id, MatterMembership.status == "active")
        .order_by(User.full_name)
    )
    return [
        MatterMemberItem(user_id=uid, full_name=name, email=email, role=role, status=mstatus)
        for uid, name, email, role, mstatus in db.execute(stmt).all()
    ]


@router.delete("/matters/{matter_id}/members/{target_user_id}", status_code=status.HTTP_200_OK)
def remove_matter_member(
    matter_id: str,
    target_user_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, str]:
    authz = AuthorizationService(db)
    ctx = authz.require_matter_action(user, matter_id, MatterAction.MANAGE_MEMBERS)

    # Serialize concurrent membership changes on this matter (row lock on PostgreSQL).
    db.execute(
        select(Matter.id).where(Matter.id == ctx.matter.id).with_for_update()
    ).first()

    membership = db.scalar(
        select(MatterMembership).where(
            MatterMembership.matter_id == ctx.matter.id,
            MatterMembership.user_id == target_user_id,
            MatterMembership.status == "active",
        )
    )
    if not membership:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Active matter membership not found.",
        )

    if membership.role == "partner":
        active_partner_count = db.scalar(
            select(func.count())
            .select_from(MatterMembership)
            .where(
                MatterMembership.matter_id == ctx.matter.id,
                MatterMembership.role == "partner",
                MatterMembership.status == "active",
            )
        ) or 0
        if active_partner_count <= 1:
            record_audit_event(
                db,
                actor_user_id=user.id,
                firm_id=ctx.matter.firm_id,
                matter_id=ctx.matter.id,
                action="matter.member.removed",
                target_type="user",
                target_id=target_user_id,
                outcome="denied",
                metadata={"reason": "last_active_partner"},
            )
            db.commit()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "code": "last_partner_protected",
                    "message": "Cannot remove the last active partner from this matter.",
                },
            )

    membership.status = "revoked"
    record_audit_event(
        db,
        actor_user_id=user.id,
        firm_id=ctx.matter.firm_id,
        matter_id=ctx.matter.id,
        action="matter.member.removed",
        target_type="user",
        target_id=target_user_id,
        outcome="succeeded",
    )
    db.commit()
    get_realtime_hub().disconnect_user_from_matter(
        ctx.matter.id, target_user_id, reason="access_revoked"
    )
    return {"status": "revoked", "matter_id": ctx.matter.id, "user_id": target_user_id}


@router.post(
    "/matters/{matter_id}/invitations",
    response_model=InvitationCreateResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_invitation(
    matter_id: str,
    payload: InvitationCreateRequest,
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> InvitationCreateResponse:
    settings = get_settings()
    ip = request.client.host if request.client and request.client.host else "unknown"
    allowed, retry_after = get_rate_limiter().consume(
        f"invitation.create:{ip}:{user.id}",
        max_attempts=settings.invitation_create_rate_limit_attempts,
        window_seconds=settings.invitation_create_rate_limit_window_seconds,
    )
    if not allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many invitation requests. Please try again later.",
            headers={"Retry-After": str(retry_after)},
        )
    authz = AuthorizationService(db)
    ctx = authz.require_matter_action(user, matter_id, MatterAction.MANAGE_MEMBERS)

    ttl_hours = payload.expires_in_hours or settings.invitation_ttl_hours
    raw_token = generate_token(32)
    expires_at = datetime.now(timezone.utc) + timedelta(hours=ttl_hours)

    invitation = Invitation(
        id=str(uuid.uuid4()),
        firm_id=ctx.matter.firm_id,
        matter_id=ctx.matter.id,
        invited_email=payload.invited_email.strip().lower(),
        role=payload.role,
        token_hash=hash_token(raw_token),
        created_by=user.id,
        expires_at=expires_at,
    )
    db.add(invitation)
    record_audit_event(
        db,
        actor_user_id=user.id,
        firm_id=ctx.matter.firm_id,
        matter_id=ctx.matter.id,
        action="invitation.created",
        target_type="invitation",
        target_id=invitation.id,
        outcome="succeeded",
        metadata={"role": payload.role},
    )
    db.commit()
    return InvitationCreateResponse(
        id=invitation.id,
        firm_id=invitation.firm_id,
        matter_id=invitation.matter_id,
        invited_email=invitation.invited_email,
        role=invitation.role,
        expires_at=invitation.expires_at,
        token=raw_token,
    )


@router.post("/invitations/accept", response_model=InvitationAcceptResponse)
def accept_invitation(
    payload: InvitationAcceptRequest,
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> InvitationAcceptResponse:
    settings = get_settings()
    ip = request.client.host if request.client and request.client.host else "unknown"
    allowed, retry_after = get_rate_limiter().consume(
        f"invitation.accept:{ip}:{user.id}",
        max_attempts=settings.invitation_accept_rate_limit_attempts,
        window_seconds=settings.invitation_accept_rate_limit_window_seconds,
    )
    if not allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many invitation acceptance attempts. Please try again later.",
            headers={"Retry-After": str(retry_after)},
        )
    token_hash = hash_token(payload.token)
    invitation = db.scalar(select(Invitation).where(Invitation.token_hash == token_hash))
    if not invitation:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Invitation not found.",
        )

    now = datetime.now(timezone.utc)
    if invitation.used_at is not None:
        record_audit_event(
            db,
            actor_user_id=user.id,
            firm_id=invitation.firm_id,
            matter_id=invitation.matter_id,
            action="invitation.accept",
            target_type="invitation",
            target_id=invitation.id,
            outcome="denied",
            metadata={"reason": "already_used"},
        )
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Invitation has already been used.",
        )

    if _as_utc(invitation.expires_at) <= now:
        record_audit_event(
            db,
            actor_user_id=user.id,
            firm_id=invitation.firm_id,
            matter_id=invitation.matter_id,
            action="invitation.accept",
            target_type="invitation",
            target_id=invitation.id,
            outcome="denied",
            metadata={"reason": "expired"},
        )
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_410_GONE,
            detail="Invitation has expired.",
        )

    if user.email.lower() != invitation.invited_email.lower():
        record_audit_event(
            db,
            actor_user_id=user.id,
            firm_id=invitation.firm_id,
            matter_id=invitation.matter_id,
            action="invitation.accept",
            target_type="invitation",
            target_id=invitation.id,
            outcome="denied",
            metadata={"reason": "email_mismatch"},
        )
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invitation does not belong to this account.",
        )

    authz = AuthorizationService(db)
    firm_membership = authz.get_active_firm_membership(user.id, invitation.firm_id)
    if not firm_membership:
        record_audit_event(
            db,
            actor_user_id=user.id,
            firm_id=invitation.firm_id,
            matter_id=invitation.matter_id,
            action="invitation.accept",
            target_type="invitation",
            target_id=invitation.id,
            outcome="denied",
            metadata={"reason": "cross_firm_invitation_blocked"},
        )
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invitation cannot grant access across firms.",
        )

    # Serialize concurrent membership changes on this matter (row lock on PostgreSQL),
    # matching remove_matter_member() to prevent role-overwrite / last-partner races.
    db.execute(
        select(Matter.id).where(Matter.id == invitation.matter_id).with_for_update()
    ).first()

    existing = db.scalar(
        select(MatterMembership).where(
            MatterMembership.matter_id == invitation.matter_id,
            MatterMembership.user_id == user.id,
        )
    )
    if existing and existing.status == "active":
        record_audit_event(
            db,
            actor_user_id=user.id,
            firm_id=invitation.firm_id,
            matter_id=invitation.matter_id,
            action="invitation.accept",
            target_type="invitation",
            target_id=invitation.id,
            outcome="denied",
            metadata={"reason": "already_active_member"},
        )
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "already_matter_member",
                "message": "User is already an active member of this matter.",
            },
        )

    claim_result = db.execute(
        update(Invitation)
        .where(
            Invitation.id == invitation.id,
            Invitation.used_at.is_(None),
            Invitation.expires_at > now,
        )
        .values(used_at=now, used_by=user.id)
        .execution_options(synchronize_session=False)
    )
    if claim_result.rowcount != 1:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Invitation has already been used.",
        )

    if existing:
        existing.role = invitation.role
        existing.status = "active"
        existing.granted_by = invitation.created_by
    else:
        db.add(
            MatterMembership(
                matter_id=invitation.matter_id,
                user_id=user.id,
                role=invitation.role,
                status="active",
                granted_by=invitation.created_by,
            )
        )

    record_audit_event(
        db,
        actor_user_id=user.id,
        firm_id=invitation.firm_id,
        matter_id=invitation.matter_id,
        action="invitation.accept",
        target_type="invitation",
        target_id=invitation.id,
        outcome="succeeded",
        metadata={"role": invitation.role},
    )
    db.commit()
    return InvitationAcceptResponse(
        status="accepted",
        firm_id=invitation.firm_id,
        matter_id=invitation.matter_id,
        role=invitation.role,
    )


# --- Milestone 1 authorization-guard routes for deferred Milestone 2 actions ---
# These enforce backend RBAC immediately (403 for unauthorized callers) and
# honestly return 501 Not Implemented for authorized callers until Milestone 2.


@router.post("/matters/{matter_id}/documents/edit-check")
def check_edit_permission(
    matter_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> None:
    AuthorizationService(db).require_matter_action(user, matter_id, MatterAction.EDIT)
    raise HTTPException(
        status_code=status.HTTP_501_NOT_IMPLEMENTED,
        detail="Document editing is scheduled for Milestone 2.",
    )


@router.post("/matters/{matter_id}/reviews/approve-check")
def check_approve_permission(
    matter_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> None:
    AuthorizationService(db).require_matter_action(user, matter_id, MatterAction.APPROVE)
    raise HTTPException(
        status_code=status.HTTP_501_NOT_IMPLEMENTED,
        detail="Review approvals are scheduled for Milestone 2.",
    )


@router.post("/matters/{matter_id}/branches/merge-check")
def check_merge_permission(
    matter_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> None:
    AuthorizationService(db).require_matter_action(user, matter_id, MatterAction.MERGE)
    raise HTTPException(
        status_code=status.HTTP_501_NOT_IMPLEMENTED,
        detail="Branch merging is scheduled for Milestone 2.",
    )
