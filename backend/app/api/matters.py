"""Matter, membership, invitation, and permission-guard routes."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import re
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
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
from app.schemas.matter import (
    ClientCreateRequest,
    ClientSummary,
    MatterCreateRequest,
    MatterDetail,
    MatterMemberItem,
    MatterSummary,
)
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


_MATTER_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{1,63}$")
_CREATE_ALLOWED_FIRM_ROLES = frozenset({"partner", "editor"})
_INVITATION_ALLOWED_ROLES = frozenset({"editor", "invited_reviewer"})
_MATTER_REF_UNAVAILABLE_MSG = "This matter reference is unavailable. Choose another reference."


def _as_utc(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def _normalize_display_text(raw: str) -> str:
    return " ".join(raw.strip().split())


def _client_ip(request: Request) -> str:
    return request.client.host if request.client and request.client.host else "unknown"


def _resolve_active_firm(
    db: Session,
    user: User,
    requested_firm_id: str | None,
    *,
    allowed_roles: frozenset[str] | None,
    audit_action: str,
) -> tuple[Firm, FirmMembership]:
    """Resolve and authorize the target firm from active DB firm memberships only."""
    rows = db.execute(
        select(Firm, FirmMembership)
        .join(FirmMembership, FirmMembership.firm_id == Firm.id)
        .where(FirmMembership.user_id == user.id, FirmMembership.status == "active")
        .order_by(Firm.id)
    ).all()

    if not rows:
        record_audit_event(
            db,
            actor_user_id=user.id,
            action=audit_action,
            outcome="denied",
            metadata={"reason": "no_active_firm_membership"},
        )
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Active firm membership is required.",
        )

    cleaned_firm_id = requested_firm_id.strip() if requested_firm_id else None
    if cleaned_firm_id:
        match = next(((f, m) for f, m in rows if f.id == cleaned_firm_id), None)
        if match is None:
            record_audit_event(
                db,
                actor_user_id=user.id,
                firm_id=cleaned_firm_id,
                action=audit_action,
                outcome="denied",
                metadata={"reason": "cross_firm_or_inactive_firm_membership"},
            )
            db.commit()
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Resource not found.",
            )
        firm, membership = match
    else:
        if allowed_roles is not None:
            eligible_rows = [(f, m) for f, m in rows if m.role in allowed_roles]
            if len(eligible_rows) == 1:
                firm, membership = eligible_rows[0]
            elif len(eligible_rows) > 1:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail={
                        "code": "firm_selection_required",
                        "message": "Select the firm workspace for this action.",
                    },
                )
            else:
                firm, membership = rows[0]
        elif len(rows) == 1:
            firm, membership = rows[0]
        else:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail={
                    "code": "firm_selection_required",
                    "message": "Select the firm workspace for this action.",
                },
            )

    if allowed_roles is not None and membership.role not in allowed_roles:
        record_audit_event(
            db,
            actor_user_id=user.id,
            firm_id=firm.id,
            action=audit_action,
            outcome="denied",
            metadata={"reason": "insufficient_firm_role", "role": membership.role},
        )
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only firm partners or editors can perform this action.",
        )

    return firm, membership


@router.get("/clients", response_model=list[ClientSummary])
def list_authorized_clients(
    firm_id: str | None = Query(default=None, max_length=64),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[ClientSummary]:
    """Return clients belonging to active firms where the caller holds a Partner or Editor role."""
    cleaned_firm_id = firm_id.strip() if firm_id else None
    if cleaned_firm_id:
        _resolve_active_firm(
            db,
            user,
            cleaned_firm_id,
            allowed_roles=_CREATE_ALLOWED_FIRM_ROLES,
            audit_action="client.list",
        )
    else:
        active_memberships = list(
            db.scalars(
                select(FirmMembership).where(
                    FirmMembership.user_id == user.id,
                    FirmMembership.status == "active",
                )
            ).all()
        )
        if not active_memberships:
            record_audit_event(
                db,
                actor_user_id=user.id,
                action="client.list",
                outcome="denied",
                metadata={"reason": "no_active_firm_membership"},
            )
            db.commit()
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Active firm membership is required.",
            )
        if not any(m.role in _CREATE_ALLOWED_FIRM_ROLES for m in active_memberships):
            record_audit_event(
                db,
                actor_user_id=user.id,
                firm_id=active_memberships[0].firm_id,
                action="client.list",
                outcome="denied",
                metadata={"reason": "insufficient_firm_role", "role": active_memberships[0].role},
            )
            db.commit()
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Only firm partners or editors can perform this action.",
            )

    stmt = (
        select(Client, Firm.name)
        .join(Firm, Firm.id == Client.firm_id)
        .join(
            FirmMembership,
            (FirmMembership.firm_id == Client.firm_id)
            & (FirmMembership.user_id == user.id)
            & (FirmMembership.status == "active")
            & (FirmMembership.role.in_(_CREATE_ALLOWED_FIRM_ROLES)),
        )
        .order_by(Firm.id, Client.name)
    )
    if cleaned_firm_id:
        stmt = stmt.where(Client.firm_id == cleaned_firm_id)

    rows = db.execute(stmt).all()
    return [
        ClientSummary(
            id=client.id,
            firm_id=client.firm_id,
            firm_name=firm_name,
            name=client.name,
            created_at=client.created_at,
        )
        for client, firm_name in rows
    ]


@router.post("/clients", response_model=ClientSummary, status_code=status.HTTP_201_CREATED)
def create_client(
    payload: ClientCreateRequest,
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ClientSummary:
    """Create a client within an authorized Partner or Editor's active firm."""
    settings = get_settings()
    ip = _client_ip(request)
    allowed, retry_after = get_rate_limiter().consume(
        f"clients.create:{ip}:{user.id}",
        max_attempts=settings.client_create_rate_limit_attempts,
        window_seconds=settings.client_create_rate_limit_window_seconds,
    )
    if not allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many client creation attempts. Please try again later.",
            headers={"Retry-After": str(retry_after)},
        )

    firm, _membership = _resolve_active_firm(
        db,
        user,
        payload.firm_id,
        allowed_roles=_CREATE_ALLOWED_FIRM_ROLES,
        audit_action="client.created",
    )

    client_name = _normalize_display_text(payload.name)
    if len(client_name) < 2:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={
                "code": "invalid_client_name",
                "message": "Client name must be at least 2 characters.",
            },
        )

    duplicate = db.scalar(
        select(Client.id).where(
            Client.firm_id == firm.id,
            func.lower(Client.name) == client_name.lower(),
        )
    )
    if duplicate is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "client_already_exists",
                "message": "A client with this name already exists in this firm.",
            },
        )

    client_id = f"CLIENT-{uuid.uuid4().hex[:12].upper()}"
    client = Client(
        id=client_id,
        firm_id=firm.id,
        name=client_name,
    )
    try:
        db.add(client)
        db.flush()
        record_audit_event(
            db,
            actor_user_id=user.id,
            firm_id=firm.id,
            action="client.created",
            target_type="client",
            target_id=client.id,
            outcome="succeeded",
        )
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "client_conflict",
                "message": "Unable to create client due to a conflict.",
            },
        )
    except Exception:
        db.rollback()
        raise

    return ClientSummary(
        id=client.id,
        firm_id=client.firm_id,
        firm_name=firm.name,
        name=client.name,
        created_at=client.created_at,
    )


@router.post("/matters", response_model=MatterDetail, status_code=status.HTTP_201_CREATED)
def create_matter(
    payload: MatterCreateRequest,
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> MatterDetail:
    """Create a legal matter for an authorized Partner or Editor with Partner governance."""
    settings = get_settings()
    ip = _client_ip(request)
    allowed, retry_after = get_rate_limiter().consume(
        f"matters.create:{ip}:{user.id}",
        max_attempts=settings.matter_create_rate_limit_attempts,
        window_seconds=settings.matter_create_rate_limit_window_seconds,
    )
    if not allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many matter creation attempts. Please try again later.",
            headers={"Retry-After": str(retry_after)},
        )

    firm, membership = _resolve_active_firm(
        db,
        user,
        payload.firm_id,
        allowed_roles=_CREATE_ALLOWED_FIRM_ROLES,
        audit_action="matter.created",
    )

    matter_name = _normalize_display_text(payload.name)
    if len(matter_name) < 2:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={
                "code": "invalid_matter_name",
                "message": "Matter name must be at least 2 characters.",
            },
        )

    raw_ref = (payload.reference or "").strip()
    if raw_ref:
        if not _MATTER_REF_RE.fullmatch(raw_ref):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail={
                    "code": "invalid_matter_reference",
                    "message": (
                        "Matter reference must be 2–64 characters using letters, numbers, "
                        "hyphens, or underscores."
                    ),
                },
            )
        matter_ref = raw_ref.upper()
    else:
        matter_ref = f"MTR-{uuid.uuid4().hex[:8].upper()}"

    existing_ref = db.scalar(
        select(Matter.id).where(func.lower(Matter.id) == matter_ref.lower())
    )
    if existing_ref is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "matter_reference_exists",
                "message": _MATTER_REF_UNAVAILABLE_MSG,
            },
        )

    client_id = payload.client_id.strip()
    client = db.scalar(
        select(Client).where(Client.id == client_id, Client.firm_id == firm.id)
    )
    if client is None:
        record_audit_event(
            db,
            actor_user_id=user.id,
            firm_id=firm.id,
            action="matter.created",
            target_type="client",
            target_id=client_id,
            outcome="denied",
            metadata={"reason": "invalid_or_cross_firm_client"},
        )
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Client not found.",
        )

    # Preserve firm RBAC: Editors receive Editor matter role (never self-escalating
    # to Partner), and active firm Partners receive Partner governance membership.
    creator_role = "partner" if membership.role == "partner" else "editor"
    partner_user_ids: list[str] = []
    if creator_role != "partner":
        partner_user_ids = list(
            db.scalars(
                select(FirmMembership.user_id)
                .where(
                    FirmMembership.firm_id == firm.id,
                    FirmMembership.role == "partner",
                    FirmMembership.status == "active",
                )
                .order_by(FirmMembership.user_id)
            ).all()
        )
        if not partner_user_ids:
            record_audit_event(
                db,
                actor_user_id=user.id,
                firm_id=firm.id,
                action="matter.created",
                outcome="denied",
                metadata={"reason": "no_active_firm_partner"},
            )
            db.commit()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "code": "no_active_firm_partner",
                    "message": (
                        "Cannot create a matter without an active firm partner for governance."
                    ),
                },
            )

    description = payload.description.strip()
    matter = Matter(
        id=matter_ref,
        firm_id=firm.id,
        client_id=client.id,
        name=matter_name,
        description=description,
        status=payload.status,
    )
    creator_membership = MatterMembership(
        matter_id=matter.id,
        user_id=user.id,
        role=creator_role,
        status="active",
        granted_by=user.id,
    )

    try:
        db.add(matter)
        db.flush()
        db.add(creator_membership)
        for partner_uid in partner_user_ids:
            if partner_uid == user.id:
                continue
            db.add(
                MatterMembership(
                    matter_id=matter.id,
                    user_id=partner_uid,
                    role="partner",
                    status="active",
                    granted_by=user.id,
                )
            )
        record_audit_event(
            db,
            actor_user_id=user.id,
            firm_id=firm.id,
            matter_id=matter.id,
            action="matter.created",
            target_type="matter",
            target_id=matter.id,
            outcome="succeeded",
            metadata={
                "client_id": client.id,
                "status": matter.status,
                "creator_role": creator_role,
            },
        )
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "matter_reference_exists",
                "message": _MATTER_REF_UNAVAILABLE_MSG,
            },
        )
    except Exception:
        db.rollback()
        raise

    permissions = sorted(str(p) for p in ROLE_PERMISSIONS[creator_role])
    return MatterDetail(
        id=matter.id,
        name=matter.name,
        description=matter.description,
        firm_id=matter.firm_id,
        firm_name=firm.name,
        client_name=client.name,
        status=matter.status,
        role=creator_role,
        permissions=permissions,
    )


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
            detail="This invitation cannot be accepted with the signed-in account.",
        )

    if invitation.role not in _INVITATION_ALLOWED_ROLES:
        record_audit_event(
            db,
            actor_user_id=user.id,
            firm_id=invitation.firm_id,
            matter_id=invitation.matter_id,
            action="invitation.accept",
            target_type="invitation",
            target_id=invitation.id,
            outcome="denied",
            metadata={"reason": "invalid_invitation_role"},
        )
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You do not have permission to accept this invitation.",
        )

    # Serialize concurrent membership / onboarding changes for this user and matter.
    db.execute(select(User.id).where(User.id == user.id).with_for_update()).first()
    db.execute(
        select(Matter.id).where(Matter.id == invitation.matter_id).with_for_update()
    ).first()

    matter = db.get(Matter, invitation.matter_id)
    firm = db.get(Firm, invitation.firm_id)
    if matter is None or matter.firm_id != invitation.firm_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Invitation not found.",
        )

    all_firm_memberships = db.scalars(
        select(FirmMembership).where(FirmMembership.user_id == user.id)
    ).all()
    target_firm_membership = next(
        (fm for fm in all_firm_memberships if fm.firm_id == invitation.firm_id),
        None,
    )

    needs_firm_onboarding = False
    if target_firm_membership is not None:
        if target_firm_membership.status != "active":
            record_audit_event(
                db,
                actor_user_id=user.id,
                firm_id=invitation.firm_id,
                matter_id=invitation.matter_id,
                action="invitation.accept",
                target_type="invitation",
                target_id=invitation.id,
                outcome="denied",
                metadata={"reason": "firm_membership_inactive"},
            )
            db.commit()
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You do not have permission to accept this invitation.",
            )
    elif len(all_firm_memberships) > 0:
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
    else:
        needs_firm_onboarding = True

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

    if needs_firm_onboarding:
        db.add(
            FirmMembership(
                firm_id=invitation.firm_id,
                user_id=user.id,
                role=invitation.role,
                status="active",
            )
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
        metadata={"role": invitation.role, "firm_onboarded": needs_firm_onboarding},
    )
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Invitation could not be applied due to a concurrent update. Please try again.",
        )
    return InvitationAcceptResponse(
        status="accepted",
        firm_id=invitation.firm_id,
        firm_name=firm.name if firm else None,
        matter_id=invitation.matter_id,
        matter_name=matter.name,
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
