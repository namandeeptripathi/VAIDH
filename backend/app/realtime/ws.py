"""Authenticated, authorization-checked WebSocket endpoint for editable documents.

Guarantees:
- Origin check prevents Cross-Site WebSocket Hijacking (CSWSH).
- HttpOnly session cookie verified against hashed DB session before accept.
- Live firm + matter membership + READ permission verified before accept.
- Cross-firm, unassigned, or missing documents close with non-leaking 4404.
- Re-verifies session & membership on ping and sync messages.
- Never accepts write mutations or transmits plaintext legal content.
"""

from __future__ import annotations

import asyncio
import json
import logging

from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import SessionLocal
from app.models.branching import DocumentBranch
from app.models.editor import EditableDocument
from app.realtime.hub import ConnectionEntry, get_realtime_hub
from app.realtime.sync import build_delivery_auth_check
from app.realtime.schemas import (
    ClientPingMessage,
    ClientPresenceUpdateMessage,
    ClientSyncMessage,
    ServerEventEnvelope,
    WS_CLOSE_FORBIDDEN,
    WS_CLOSE_NOT_FOUND,
    WS_CLOSE_UNAUTHORIZED,
)
from app.security.auth import get_session_by_token
from app.security.authorization import AuthorizationService, MatterAction
from app.security.csrf import origin_matches

logger = logging.getLogger(__name__)
router = APIRouter(tags=["realtime"])

MAX_WS_MESSAGE_BYTES = 8192


def _origin_allowed(websocket: WebSocket, expected_origin: str) -> bool:
    origin = websocket.headers.get("origin")
    if not origin:
        return False
    return origin_matches(origin, expected_origin)


def _open_session_for_ws(websocket: WebSocket) -> Session:
    """Use FastAPI dependency override for `get_db` when present (tests), else SessionLocal."""
    from app.db import get_db

    override = websocket.app.dependency_overrides.get(get_db)
    if override is not None:
        gen = override()
        return next(gen)
    return SessionLocal()


def _verify_ws_auth(
    db: Session,
    *,
    raw_token: str | None,
    editable_document_id: str,
) -> tuple[str, str, str, str, str, str, int] | tuple[int, str]:
    """Validate session + document READ access.

    Returns (user_id, full_name, session_id, matter_id, firm_id, role, sync_seq)
    or (close_code, non_leaking_reason).
    """
    session_pair = get_session_by_token(raw_token, db)
    if session_pair is None:
        return WS_CLOSE_UNAUTHORIZED, "unauthorized"

    session_obj, user = session_pair
    editable_doc = db.get(EditableDocument, editable_document_id)
    if editable_doc is None:
        return WS_CLOSE_NOT_FOUND, "not_found"

    try:
        ctx = AuthorizationService(db).require_matter_action(
            user, editable_doc.matter_id, MatterAction.READ
        )
    except HTTPException as exc:
        if exc.status_code == 403:
            return WS_CLOSE_FORBIDDEN, "forbidden"
        return WS_CLOSE_NOT_FOUND, "not_found"

    return (
        user.id,
        user.full_name,
        session_obj.id,
        editable_doc.matter_id,
        editable_doc.firm_id,
        ctx.matter_membership.role,
        int(editable_doc.sync_seq or 0),
    )


def _check_entry_still_authorized(websocket: WebSocket, raw_token: str | None, entry: ConnectionEntry) -> int | None:
    """Return None if still authorized, else a close code (4401/4403/4404)."""
    db = _open_session_for_ws(websocket)
    try:
        result = _verify_ws_auth(
            db,
            raw_token=raw_token,
            editable_document_id=entry.editable_document_id,
        )
        if len(result) == 2:
            return result[0]
        return None
    finally:
        # Avoid closing a shared test session injected via dependency override.
        from app.db import get_db

        if get_db not in websocket.app.dependency_overrides:
            db.close()


async def _send_presence_authorized(
    websocket: WebSocket,
    hub,
    event: ServerEventEnvelope,
    *,
    exclude_connection_id: str | None = None,
) -> int:
    db = _open_session_for_ws(websocket)
    try:
        auth_check = build_delivery_auth_check(db)
        return await hub.broadcast_async(
            event,
            exclude_connection_id=exclude_connection_id,
            auth_check=auth_check,
        )
    finally:
        from app.db import get_db

        if get_db not in websocket.app.dependency_overrides:
            db.close()


@router.websocket("/ws/editable-documents/{editable_document_id}")
async def editable_document_ws(
    websocket: WebSocket,
    editable_document_id: str,
) -> None:
    settings = get_settings()

    # 1. CSWSH protection: require exact Origin match before accepting socket.
    if not _origin_allowed(websocket, settings.frontend_origin):
        await websocket.close(code=WS_CLOSE_UNAUTHORIZED)
        return

    raw_token = websocket.cookies.get(settings.session_cookie_name)

    # 2. Authenticate session and authorize READ access BEFORE accept().
    db = _open_session_for_ws(websocket)
    try:
        auth_result = _verify_ws_auth(
            db,
            raw_token=raw_token,
            editable_document_id=editable_document_id,
        )
    finally:
        from app.db import get_db

        if get_db not in websocket.app.dependency_overrides:
            db.close()

    if len(auth_result) == 2:
        close_code, _reason = auth_result
        await websocket.close(code=close_code)
        return

    user_id, full_name, session_id, matter_id, firm_id, role, current_sync_seq = auth_result

    # 3. Accept and register in room-scoped RealtimeHub.
    await websocket.accept()
    hub = get_realtime_hub()
    loop = asyncio.get_running_loop()
    entry = hub.register(
        websocket=websocket,
        loop=loop,
        editable_document_id=editable_document_id,
        matter_id=matter_id,
        firm_id=firm_id,
        user_id=user_id,
        full_name=full_name,
        role=role,
        session_id=session_id,
    )

    try:
        # Send initial presence snapshot + authoritative current sync_seq.
        snapshot = hub.get_presence_snapshot(editable_document_id)
        await hub.send_to_entry(
            entry,
            ServerEventEnvelope(
                type="presence_snapshot",
                editable_document_id=editable_document_id,
                seq=current_sync_seq,
                participants=snapshot,
            ),
        )
        # Notify other authorized subscribers of the new participant.
        await _send_presence_authorized(
            websocket,
            hub,
            ServerEventEnvelope(
                type="presence_updated",
                editable_document_id=editable_document_id,
                actor_user_id=user_id,
                actor_name=full_name,
                participants=snapshot,
            ),
            exclude_connection_id=entry.connection_id,
        )

        # 4. Message loop (metadata-only; no document mutations permitted).
        while True:
            raw_text = await websocket.receive_text()
            if len(raw_text.encode("utf-8")) > MAX_WS_MESSAGE_BYTES:
                await hub.send_to_entry(
                    entry,
                    ServerEventEnvelope(
                        type="error",
                        editable_document_id=editable_document_id,
                        code="message_too_large",
                        message="WebSocket message exceeds maximum allowed size.",
                    ),
                )
                continue

            try:
                data = json.loads(raw_text)
            except json.JSONDecodeError:
                await hub.send_to_entry(
                    entry,
                    ServerEventEnvelope(
                        type="error",
                        editable_document_id=editable_document_id,
                        code="invalid_json",
                        message="Malformed JSON payload.",
                    ),
                )
                continue

            if not isinstance(data, dict) or "type" not in data:
                await hub.send_to_entry(
                    entry,
                    ServerEventEnvelope(
                        type="error",
                        editable_document_id=editable_document_id,
                        code="invalid_message",
                        message="Message must be a JSON object with a 'type' field.",
                    ),
                )
                continue

            msg_type = data.get("type")

            if msg_type == "ping":
                try:
                    ClientPingMessage.model_validate(data)
                except ValidationError:
                    await hub.send_to_entry(
                        entry,
                        ServerEventEnvelope(
                            type="error",
                            editable_document_id=editable_document_id,
                            code="invalid_message",
                            message="Invalid ping payload.",
                        ),
                    )
                    continue

                revoke_code = _check_entry_still_authorized(websocket, raw_token, entry)
                if revoke_code is not None:
                    await hub.send_to_entry(
                        entry,
                        ServerEventEnvelope(
                            type="access_revoked",
                            editable_document_id=editable_document_id,
                            reason="access_revoked",
                        ),
                    )
                    await websocket.close(code=revoke_code)
                    return

                await hub.send_to_entry(
                    entry,
                    ServerEventEnvelope(
                        type="pong",
                        editable_document_id=editable_document_id,
                    ),
                )

            elif msg_type == "sync":
                try:
                    sync_msg = ClientSyncMessage.model_validate(data)
                except ValidationError:
                    await hub.send_to_entry(
                        entry,
                        ServerEventEnvelope(
                            type="error",
                            editable_document_id=editable_document_id,
                            code="invalid_message",
                            message="Invalid sync payload.",
                        ),
                    )
                    continue

                db = _open_session_for_ws(websocket)
                try:
                    recheck = _verify_ws_auth(
                        db,
                        raw_token=raw_token,
                        editable_document_id=editable_document_id,
                    )
                finally:
                    from app.db import get_db

                    if get_db not in websocket.app.dependency_overrides:
                        db.close()

                if len(recheck) == 2:
                    await hub.send_to_entry(
                        entry,
                        ServerEventEnvelope(
                            type="access_revoked",
                            editable_document_id=editable_document_id,
                            reason="access_revoked",
                        ),
                    )
                    await websocket.close(code=recheck[0])
                    return

                latest_seq = recheck[6]
                response_type = "sync_required" if latest_seq != sync_msg.last_seq else "sync_ok"
                await hub.send_to_entry(
                    entry,
                    ServerEventEnvelope(
                        type=response_type,
                        editable_document_id=editable_document_id,
                        seq=latest_seq,
                    ),
                )

            elif msg_type == "presence_update":
                revoke_code = _check_entry_still_authorized(websocket, raw_token, entry)
                if revoke_code is not None:
                    await hub.send_to_entry(
                        entry,
                        ServerEventEnvelope(
                            type="access_revoked",
                            editable_document_id=editable_document_id,
                            reason="access_revoked",
                        ),
                    )
                    await websocket.close(code=revoke_code)
                    return

                try:
                    pres_msg = ClientPresenceUpdateMessage.model_validate(data)
                except ValidationError:
                    await hub.send_to_entry(
                        entry,
                        ServerEventEnvelope(
                            type="error",
                            editable_document_id=editable_document_id,
                            code="invalid_message",
                            message="Invalid presence_update payload.",
                        ),
                    )
                    continue

                # Validate branch belongs to this editable document if specified.
                validated_branch_id: str | None = None
                if pres_msg.branch_id is not None:
                    db = _open_session_for_ws(websocket)
                    try:
                        branch = db.get(DocumentBranch, pres_msg.branch_id)
                        if branch is not None and branch.editable_document_id == editable_document_id:
                            validated_branch_id = branch.id
                    finally:
                        from app.db import get_db

                        if get_db not in websocket.app.dependency_overrides:
                            db.close()
                    if validated_branch_id is None:
                        await hub.send_to_entry(
                            entry,
                            ServerEventEnvelope(
                                type="error",
                                editable_document_id=editable_document_id,
                                code="invalid_branch",
                                message="Branch does not belong to this document.",
                            ),
                        )
                        continue

                # Optional ephemeral state guard: invited_reviewer cannot advertise editing state.
                effective_state = (
                    "viewing" if role == "invited_reviewer" else pres_msg.state
                )
                updated_snapshot = hub.update_presence(
                    entry,
                    branch_id=validated_branch_id,
                    focused_block_id=pres_msg.focused_block_id,
                    state=effective_state,
                )
                await _send_presence_authorized(
                    websocket,
                    hub,
                    ServerEventEnvelope(
                        type="presence_updated",
                        editable_document_id=editable_document_id,
                        actor_user_id=user_id,
                        actor_name=full_name,
                        branch_id=validated_branch_id,
                        participants=updated_snapshot,
                    ),
                )

            else:
                await hub.send_to_entry(
                    entry,
                    ServerEventEnvelope(
                        type="error",
                        editable_document_id=editable_document_id,
                        code="unsupported_message_type",
                        message="Unsupported WebSocket message type. Document mutations must use REST.",
                    ),
                )

    except WebSocketDisconnect:
        pass
    finally:
        hub.unregister(entry)
        remaining = hub.get_presence_snapshot(editable_document_id)
        if remaining:
            await _send_presence_authorized(
                websocket,
                hub,
                ServerEventEnvelope(
                    type="presence_updated",
                    editable_document_id=editable_document_id,
                    actor_user_id=user_id,
                    actor_name=full_name,
                    participants=remaining,
                ),
            )
