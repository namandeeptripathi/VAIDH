"""Single-process in-memory RealtimeHub behind an extensible broker protocol.

Design notes:
- Non-authoritative: only delivers metadata invalidation signals and ephemeral presence.
- Thread-safe: sync FastAPI route handlers can publish safely after DB commit.
- Extensible: callers depend on the `RealtimeBroker` protocol so Redis/Postgres
  pub/sub can replace the in-memory implementation later without changing routes.
- Never stores or forwards plaintext legal document content.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timezone
import logging
import threading
from typing import Any, Callable, Protocol
import uuid

from fastapi import WebSocket

from app.realtime.schemas import (
    PresenceEntry,
    PresenceState,
    ServerEventEnvelope,
    WS_CLOSE_FORBIDDEN,
    WS_CLOSE_UNAUTHORIZED,
)

logger = logging.getLogger(__name__)


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class RealtimeBroker(Protocol):
    """Extensible interface allowing a future external pub/sub broker."""

    def broadcast_after_commit(self, event: ServerEventEnvelope) -> int:
        """Publish a metadata-only event to subscribers of its document room."""
        ...

    def disconnect_user_from_matter(
        self,
        matter_id: str,
        user_id: str,
        *,
        reason: str = "access_revoked",
    ) -> int:
        """Disconnect all open sockets for a user in the given matter."""
        ...

    def disconnect_session(
        self,
        session_id: str,
        *,
        reason: str = "session_revoked",
    ) -> int:
        """Disconnect all open sockets authenticated by a revoked session."""
        ...


@dataclass
class ConnectionEntry:
    connection_id: str
    websocket: WebSocket
    loop: asyncio.AbstractEventLoop
    editable_document_id: str
    matter_id: str
    firm_id: str
    user_id: str
    full_name: str
    role: str
    session_id: str
    branch_id: str | None = None
    focused_block_id: str | None = None
    state: PresenceState = "viewing"
    updated_at: str = field(default_factory=_utcnow_iso)

    def to_presence(self) -> PresenceEntry:
        return PresenceEntry(
            connection_id=self.connection_id,
            user_id=self.user_id,
            full_name=self.full_name,
            role=self.role,
            branch_id=self.branch_id,
            focused_block_id=self.focused_block_id,
            state=self.state,
            updated_at=self.updated_at,
        )


AuthCheckFn = Callable[[ConnectionEntry], bool]


class RealtimeHub:
    """In-memory, room-scoped WebSocket connection and presence manager."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._rooms: dict[str, dict[str, ConnectionEntry]] = {}

    def register(
        self,
        *,
        websocket: WebSocket,
        loop: asyncio.AbstractEventLoop,
        editable_document_id: str,
        matter_id: str,
        firm_id: str,
        user_id: str,
        full_name: str,
        role: str,
        session_id: str,
        branch_id: str | None = None,
    ) -> ConnectionEntry:
        entry = ConnectionEntry(
            connection_id=str(uuid.uuid4()),
            websocket=websocket,
            loop=loop,
            editable_document_id=editable_document_id,
            matter_id=matter_id,
            firm_id=firm_id,
            user_id=user_id,
            full_name=full_name,
            role=role,
            session_id=session_id,
            branch_id=branch_id,
            state="viewing",
        )
        with self._lock:
            room = self._rooms.setdefault(editable_document_id, {})
            room[entry.connection_id] = entry
        return entry

    def unregister(self, entry: ConnectionEntry) -> None:
        with self._lock:
            room = self._rooms.get(entry.editable_document_id)
            if room is None:
                return
            room.pop(entry.connection_id, None)
            if not room:
                self._rooms.pop(entry.editable_document_id, None)

    def update_presence(
        self,
        entry: ConnectionEntry,
        *,
        branch_id: str | None,
        focused_block_id: str | None,
        state: PresenceState,
    ) -> list[PresenceEntry]:
        with self._lock:
            entry.branch_id = branch_id
            entry.focused_block_id = focused_block_id
            entry.state = state
            entry.updated_at = _utcnow_iso()
            return self.get_presence_snapshot(entry.editable_document_id)

    def get_presence_snapshot(self, editable_document_id: str) -> list[PresenceEntry]:
        with self._lock:
            room = self._rooms.get(editable_document_id)
            if not room:
                return []
            return [conn.to_presence() for conn in room.values()]

    def connection_count(self, editable_document_id: str | None = None) -> int:
        with self._lock:
            if editable_document_id is not None:
                return len(self._rooms.get(editable_document_id, {}))
            return sum(len(room) for room in self._rooms.values())

    def reset(self) -> None:
        """Clear all in-memory rooms (intended for test isolation)."""
        with self._lock:
            self._rooms.clear()

    async def send_to_entry(self, entry: ConnectionEntry, event: ServerEventEnvelope) -> bool:
        payload = event.model_dump(exclude_none=True)
        try:
            await entry.websocket.send_json(payload)
            return True
        except Exception:
            self.unregister(entry)
            return False

    async def broadcast_async(
        self,
        event: ServerEventEnvelope,
        *,
        exclude_connection_id: str | None = None,
        auth_check: AuthCheckFn | None = None,
    ) -> int:
        with self._lock:
            targets = list(self._rooms.get(event.editable_document_id, {}).values())

        delivered = 0
        payload = event.model_dump(exclude_none=True)
        for conn in targets:
            if exclude_connection_id and conn.connection_id == exclude_connection_id:
                continue
            if auth_check is not None and not auth_check(conn):
                await self._close_entry(
                    conn,
                    code=WS_CLOSE_FORBIDDEN,
                    reason="access_revoked",
                )
                continue
            try:
                await conn.websocket.send_json(payload)
                delivered += 1
            except Exception:
                self.unregister(conn)
        return delivered

    def _schedule_send(self, entry: ConnectionEntry, payload: dict[str, Any]) -> bool:
        try:
            running_loop = asyncio.get_running_loop()
        except RuntimeError:
            running_loop = None

        if running_loop is entry.loop:
            entry.loop.create_task(self._send_raw(entry, payload))
            return True
        if entry.loop.is_closed():
            self.unregister(entry)
            return False
        future = asyncio.run_coroutine_threadsafe(self._send_raw(entry, payload), entry.loop)
        try:
            return bool(future.result(timeout=2.0))
        except Exception:
            self.unregister(entry)
            return False

    async def _send_raw(self, entry: ConnectionEntry, payload: dict[str, Any]) -> bool:
        try:
            await entry.websocket.send_json(payload)
            return True
        except Exception:
            self.unregister(entry)
            return False

    async def _close_entry(
        self,
        entry: ConnectionEntry,
        *,
        code: int,
        reason: str,
    ) -> None:
        self.unregister(entry)
        try:
            revoked = ServerEventEnvelope(
                type="access_revoked",
                editable_document_id=entry.editable_document_id,
                reason=reason,
            )
            await entry.websocket.send_json(revoked.model_dump(exclude_none=True))
        except Exception:
            pass
        try:
            await entry.websocket.close(code=code)
        except Exception:
            pass

    def _schedule_close(self, entry: ConnectionEntry, *, code: int, reason: str) -> None:
        try:
            running_loop = asyncio.get_running_loop()
        except RuntimeError:
            running_loop = None

        if running_loop is entry.loop:
            entry.loop.create_task(self._close_entry(entry, code=code, reason=reason))
            return
        if entry.loop.is_closed():
            self.unregister(entry)
            return
        future = asyncio.run_coroutine_threadsafe(
            self._close_entry(entry, code=code, reason=reason),
            entry.loop,
        )
        try:
            future.result(timeout=2.0)
        except Exception:
            self.unregister(entry)

    def broadcast_after_commit(
        self,
        event: ServerEventEnvelope,
        *,
        exclude_connection_id: str | None = None,
        auth_check: AuthCheckFn | None = None,
    ) -> int:
        """Schedule delivery of a metadata-only event from sync code after DB commit."""
        with self._lock:
            targets = list(self._rooms.get(event.editable_document_id, {}).values())

        if not targets:
            return 0

        payload = event.model_dump(exclude_none=True)
        delivered = 0
        for conn in targets:
            if exclude_connection_id and conn.connection_id == exclude_connection_id:
                continue
            if auth_check is not None and not auth_check(conn):
                self._schedule_close(conn, code=WS_CLOSE_FORBIDDEN, reason="access_revoked")
                continue
            if self._schedule_send(conn, payload):
                delivered += 1
        return delivered

    def disconnect_user_from_matter(
        self,
        matter_id: str,
        user_id: str,
        *,
        reason: str = "access_revoked",
    ) -> int:
        with self._lock:
            targets = [
                conn
                for room in self._rooms.values()
                for conn in room.values()
                if conn.matter_id == matter_id and conn.user_id == user_id
            ]
        for conn in targets:
            self._schedule_close(conn, code=WS_CLOSE_FORBIDDEN, reason=reason)
        return len(targets)

    def disconnect_session(
        self,
        session_id: str,
        *,
        reason: str = "session_revoked",
    ) -> int:
        with self._lock:
            targets = [
                conn
                for room in self._rooms.values()
                for conn in room.values()
                if conn.session_id == session_id
            ]
        for conn in targets:
            self._schedule_close(conn, code=WS_CLOSE_UNAUTHORIZED, reason=reason)
        return len(targets)


_default_hub = RealtimeHub()


def get_realtime_hub() -> RealtimeHub:
    """Return the process-wide RealtimeHub instance."""
    return _default_hub
