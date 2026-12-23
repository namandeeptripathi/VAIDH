"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { BACKEND_API_BASE } from "@/lib/api";
import {
  LOGOUT_EVENT_NAME,
  SyncEventTracker,
  buildDocumentWsUrl,
  computeReconnectDelayMs,
  isTerminalCloseCode,
  normalizePresenceState,
  type ConnectionState,
  type PresenceEntry,
  type PresenceState,
  type ServerEventEnvelope,
} from "@/lib/realtime";

const HEARTBEAT_INTERVAL_MS = 25_000;
const MAX_RECONNECT_ATTEMPTS = 12;

export interface UseDocumentRealtimeOptions {
  editableDocId: string;
  enabled: boolean;
  canEdit: boolean;
  onEvent?: (event: ServerEventEnvelope) => void;
  onSyncRequired?: (latestSeq: number) => void;
  onAccessRevoked?: (reason: string) => void;
  onReconnect?: () => void;
}

export interface UseDocumentRealtimeResult {
  connectionState: ConnectionState;
  participants: PresenceEntry[];
  lastSeq: number;
  revokedReason: string | null;
  updatePresence: (params: {
    branchId: string | null;
    focusedBlockId: string | null;
    state: PresenceState;
  }) => void;
  disconnect: () => void;
}

export function useDocumentRealtime({
  editableDocId,
  enabled,
  canEdit,
  onEvent,
  onSyncRequired,
  onAccessRevoked,
  onReconnect,
}: UseDocumentRealtimeOptions): UseDocumentRealtimeResult {
  const [connectionState, setConnectionState] = useState<ConnectionState>("connecting");
  const [participants, setParticipants] = useState<PresenceEntry[]>([]);
  const [lastSeq, setLastSeq] = useState(0);
  const [revokedReason, setRevokedReason] = useState<string | null>(null);

  const wsRef = useRef<WebSocket | null>(null);
  const trackerRef = useRef(new SyncEventTracker());
  const reconnectTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const heartbeatTimerRef = useRef<ReturnType<typeof setInterval> | null>(null);
  const reconnectAttemptRef = useRef(0);
  const hasConnectedOnceRef = useRef(false);
  const manualCloseRef = useRef(false);
  const revokedRef = useRef(false);

  // Keep latest callbacks in refs so WS socket never tears down on re-render.
  const onEventRef = useRef(onEvent);
  const onSyncRequiredRef = useRef(onSyncRequired);
  const onAccessRevokedRef = useRef(onAccessRevoked);
  const onReconnectRef = useRef(onReconnect);
  const canEditRef = useRef(canEdit);
  const lastPresenceRef = useRef<{
    branchId: string | null;
    focusedBlockId: string | null;
    state: PresenceState;
  }>({ branchId: null, focusedBlockId: null, state: "viewing" });

  useEffect(() => {
    onEventRef.current = onEvent;
    onSyncRequiredRef.current = onSyncRequired;
    onAccessRevokedRef.current = onAccessRevoked;
    onReconnectRef.current = onReconnect;
    canEditRef.current = canEdit;
  }, [onEvent, onSyncRequired, onAccessRevoked, onReconnect, canEdit]);

  const clearTimers = useCallback(() => {
    if (reconnectTimerRef.current !== null) {
      clearTimeout(reconnectTimerRef.current);
      reconnectTimerRef.current = null;
    }
    if (heartbeatTimerRef.current !== null) {
      clearInterval(heartbeatTimerRef.current);
      heartbeatTimerRef.current = null;
    }
  }, []);

  const closeSocket = useCallback(() => {
    const ws = wsRef.current;
    wsRef.current = null;
    if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) {
      try {
        ws.close(1000, "client_cleanup");
      } catch {
        // Ignore already-closed socket errors.
      }
    }
  }, []);

  const disconnect = useCallback(() => {
    manualCloseRef.current = true;
    clearTimers();
    closeSocket();
    setParticipants([]);
  }, [clearTimers, closeSocket]);

  const sendJsonSafe = useCallback((payload: Record<string, unknown>) => {
    const ws = wsRef.current;
    if (ws && ws.readyState === WebSocket.OPEN) {
      try {
        ws.send(JSON.stringify(payload));
        return true;
      } catch {
        return false;
      }
    }
    return false;
  }, []);

  const updatePresence = useCallback(
    (params: {
      branchId: string | null;
      focusedBlockId: string | null;
      state: PresenceState;
    }) => {
      const normalizedState = normalizePresenceState(canEditRef.current, params.state);
      lastPresenceRef.current = {
        branchId: params.branchId,
        focusedBlockId: params.focusedBlockId,
        state: normalizedState,
      };
      if (revokedRef.current) return;
      sendJsonSafe({
        type: "presence_update",
        branch_id: params.branchId,
        focused_block_id: params.focusedBlockId,
        state: normalizedState,
      });
    },
    [sendJsonSafe],
  );

  useEffect(() => {
    if (!enabled || !editableDocId) {
      return;
    }

    manualCloseRef.current = false;
    revokedRef.current = false;
    hasConnectedOnceRef.current = false;
    reconnectAttemptRef.current = 0;
    trackerRef.current.reset(0);
    setRevokedReason(null);
    setParticipants([]);
    setLastSeq(0);

    const handleRevoked = (reason: string) => {
      if (revokedRef.current) return;
      revokedRef.current = true;
      manualCloseRef.current = true;
      clearTimers();
      closeSocket();
      setParticipants([]);
      setRevokedReason(reason);
      setConnectionState("revoked");
      onAccessRevokedRef.current?.(reason);
    };

    const scheduleReconnect = () => {
      if (manualCloseRef.current || revokedRef.current) return;
      if (typeof navigator !== "undefined" && !navigator.onLine) {
        setConnectionState("offline");
        return;
      }
      if (reconnectAttemptRef.current >= MAX_RECONNECT_ATTEMPTS) {
        setConnectionState("offline");
        return;
      }
      setConnectionState("reconnecting");
      const delayMs = computeReconnectDelayMs(reconnectAttemptRef.current);
      reconnectAttemptRef.current += 1;
      clearTimers();
      reconnectTimerRef.current = setTimeout(() => {
        connect();
      }, delayMs);
    };

    const connect = () => {
      if (manualCloseRef.current || revokedRef.current) return;
      if (typeof navigator !== "undefined" && !navigator.onLine) {
        setConnectionState("offline");
        return;
      }

      closeSocket();
      clearTimers();
      setConnectionState(hasConnectedOnceRef.current ? "reconnecting" : "connecting");

      const wsUrl = buildDocumentWsUrl(BACKEND_API_BASE, editableDocId);
      let ws: WebSocket;
      try {
        ws = new WebSocket(wsUrl);
      } catch {
        scheduleReconnect();
        return;
      }
      wsRef.current = ws;

      ws.onopen = () => {
        if (manualCloseRef.current || revokedRef.current || wsRef.current !== ws) {
          try {
            ws.close(1000, "stale_socket");
          } catch {
            // noop
          }
          return;
        }
        const isReconnect = hasConnectedOnceRef.current;
        hasConnectedOnceRef.current = true;
        reconnectAttemptRef.current = 0;
        setConnectionState("connected");

        // Re-advertise current presence safely.
        const currentPres = lastPresenceRef.current;
        sendJsonSafe({
          type: "presence_update",
          branch_id: currentPres.branchId,
          focused_block_id: currentPres.focusedBlockId,
          state: normalizePresenceState(canEditRef.current, currentPres.state),
        });

        // Always perform a sequence sync check on reconnect.
        if (isReconnect) {
          sendJsonSafe({ type: "sync", last_seq: trackerRef.current.getLastSeq() });
          onReconnectRef.current?.();
        }

        heartbeatTimerRef.current = setInterval(() => {
          sendJsonSafe({ type: "ping" });
        }, HEARTBEAT_INTERVAL_MS);
      };

      ws.onmessage = (evt) => {
        if (wsRef.current !== ws) return;
        let parsed: ServerEventEnvelope;
        try {
          parsed = JSON.parse(String(evt.data)) as ServerEventEnvelope;
        } catch {
          return;
        }
        if (!parsed || typeof parsed.type !== "string") return;

        if (parsed.type === "access_revoked") {
          handleRevoked(parsed.reason ?? "access_revoked");
          return;
        }

        const verdict = trackerRef.current.ingest(parsed);
        if (verdict === "duplicate") {
          return;
        }
        const currentSeq = trackerRef.current.getLastSeq();
        setLastSeq(currentSeq);

        if (
          (parsed.type === "presence_snapshot" || parsed.type === "presence_updated") &&
          Array.isArray(parsed.participants)
        ) {
          setParticipants(parsed.participants);
        }

        if (verdict === "gap" || parsed.type === "sync_required") {
          onSyncRequiredRef.current?.(currentSeq);
          return;
        }

        if (
          parsed.type !== "pong" &&
          parsed.type !== "sync_ok" &&
          parsed.type !== "error"
        ) {
          onEventRef.current?.(parsed);
        }
      };

      ws.onclose = (closeEvent) => {
        if (wsRef.current !== ws) return;
        wsRef.current = null;
        clearTimers();
        if (manualCloseRef.current || revokedRef.current) {
          return;
        }
        if (isTerminalCloseCode(closeEvent.code)) {
          handleRevoked(closeEvent.code === 4401 ? "session_revoked" : "access_revoked");
          return;
        }
        scheduleReconnect();
      };

      ws.onerror = () => {
        // onclose always follows onerror in browsers and handles reconnection.
      };
    };

    const handleOnline = () => {
      if (manualCloseRef.current || revokedRef.current) return;
      reconnectAttemptRef.current = 0;
      connect();
    };

    const handleOffline = () => {
      if (manualCloseRef.current || revokedRef.current) return;
      clearTimers();
      closeSocket();
      setConnectionState("offline");
    };

    const handleLogout = () => {
      manualCloseRef.current = true;
      clearTimers();
      closeSocket();
      setParticipants([]);
      setConnectionState("revoked");
    };

    window.addEventListener("online", handleOnline);
    window.addEventListener("offline", handleOffline);
    window.addEventListener(LOGOUT_EVENT_NAME, handleLogout);

    connect();

    return () => {
      manualCloseRef.current = true;
      window.removeEventListener("online", handleOnline);
      window.removeEventListener("offline", handleOffline);
      window.removeEventListener(LOGOUT_EVENT_NAME, handleLogout);
      clearTimers();
      closeSocket();
    };
  }, [editableDocId, enabled, clearTimers, closeSocket, sendJsonSafe]);

  return {
    connectionState,
    participants,
    lastSeq,
    revokedReason,
    updatePresence,
    disconnect,
  };
}
