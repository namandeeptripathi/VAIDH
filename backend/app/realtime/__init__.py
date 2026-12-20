"""Non-authoritative real-time collaboration layer (Milestone 5).

Strictly metadata-only invalidation signals and ephemeral presence.
Legal document plaintext is never transmitted over WebSockets.
"""

from app.realtime.hub import RealtimeBroker, RealtimeHub, get_realtime_hub

__all__ = ["RealtimeBroker", "RealtimeHub", "get_realtime_hub"]
