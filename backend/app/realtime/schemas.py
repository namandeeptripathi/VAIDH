"""Strict Pydantic schemas for metadata-only WebSocket messages (Milestone 5).

All schemas use `extra="forbid"` so unexpected fields (including document text,
comment bodies, or write payloads) are rejected immediately.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal
import uuid

from pydantic import BaseModel, ConfigDict, Field

EventType = Literal[
    "revision_saved",
    "branch_created",
    "branch_merged",
    "comment_updated",
    "review_updated",
    "reference_updated",
    "presence_snapshot",
    "presence_updated",
    "sync_required",
    "sync_ok",
    "access_revoked",
    "pong",
    "error",
]

PresenceState = Literal["viewing", "editing"]

# Custom application WebSocket close codes (4000-4999 reserved for apps).
WS_CLOSE_UNAUTHORIZED = 4401
WS_CLOSE_FORBIDDEN = 4403
WS_CLOSE_NOT_FOUND = 4404


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# --- Client -> Server Messages ---


class ClientPingMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: Literal["ping"]


class ClientSyncMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: Literal["sync"]
    last_seq: int = Field(ge=0)


class ClientPresenceUpdateMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: Literal["presence_update"]
    branch_id: str | None = Field(default=None, max_length=64)
    focused_block_id: str | None = Field(default=None, max_length=64)
    state: PresenceState = "viewing"


# --- Server -> Client Metadata-Only Envelopes ---


class PresenceEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    connection_id: str
    user_id: str
    full_name: str
    role: str
    branch_id: str | None = None
    focused_block_id: str | None = None
    state: PresenceState = "viewing"
    updated_at: str = Field(default_factory=_utcnow_iso)


class ServerEventEnvelope(BaseModel):
    """Non-sensitive invalidation and presence event sent over WebSocket."""

    model_config = ConfigDict(extra="forbid")

    event_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    type: EventType
    editable_document_id: str
    seq: int | None = None
    branch_id: str | None = None
    revision_id: str | None = None
    revision_number: int | None = None
    review_request_id: str | None = None
    actor_user_id: str | None = None
    actor_name: str | None = None
    reason: str | None = None
    code: str | None = None
    message: str | None = None
    participants: list[PresenceEntry] | None = None
    occurred_at: str = Field(default_factory=_utcnow_iso)
