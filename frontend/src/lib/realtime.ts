import type { EditorBlock } from "./types.ts";

export type ConnectionState =
  | "connecting"
  | "connected"
  | "reconnecting"
  | "offline"
  | "revoked";

export type PresenceState = "viewing" | "editing";

export interface PresenceEntry {
  connection_id: string;
  user_id: string;
  full_name: string;
  role: string;
  branch_id: string | null;
  focused_block_id: string | null;
  state: PresenceState;
  updated_at: string;
}

export type ServerEventType =
  | "revision_saved"
  | "branch_created"
  | "branch_merged"
  | "comment_updated"
  | "review_updated"
  | "reference_updated"
  | "presence_snapshot"
  | "presence_updated"
  | "sync_required"
  | "sync_ok"
  | "access_revoked"
  | "pong"
  | "error";

export interface ServerEventEnvelope {
  event_id: string;
  type: ServerEventType;
  editable_document_id: string;
  seq?: number;
  branch_id?: string | null;
  revision_id?: string | null;
  revision_number?: number | null;
  review_request_id?: string | null;
  actor_user_id?: string | null;
  actor_name?: string | null;
  reason?: string | null;
  code?: string | null;
  message?: string | null;
  participants?: PresenceEntry[];
  occurred_at: string;
}

export interface PendingSaveEntry {
  editableDocId: string;
  branchId: string | null;
  baseRevisionId: string;
  blocks: EditorBlock[];
  changeSummary: string;
  idempotencyKey: string;
  attempts: number;
  createdAt: string;
}

export const WS_CLOSE_UNAUTHORIZED = 4401;
export const WS_CLOSE_FORBIDDEN = 4403;
export const WS_CLOSE_NOT_FOUND = 4404;

export const TERMINAL_CLOSE_CODES: ReadonlySet<number> = new Set([
  WS_CLOSE_UNAUTHORIZED,
  WS_CLOSE_FORBIDDEN,
  WS_CLOSE_NOT_FOUND,
]);

export function isTerminalCloseCode(code: number): boolean {
  return TERMINAL_CLOSE_CODES.has(code);
}

/**
 * Derive the WebSocket endpoint URL from API_BASE without embedding tokens or
 * secrets in query parameters (browser sends HttpOnly session cookie automatically).
 */
export function buildDocumentWsUrl(apiBase: string, editableDocId: string): string {
  const trimmed = apiBase.replace(/\/+$/, "");
  let resolvedBase = trimmed;
  if (!resolvedBase || resolvedBase.startsWith("/")) {
    const fallbackOrigin =
      typeof globalThis !== "undefined" && "location" in globalThis && globalThis.location?.origin
        ? globalThis.location.origin
        : "http://localhost:8000";
    resolvedBase = fallbackOrigin.replace(/\/+$/, "");
  }
  const wsBase = resolvedBase.startsWith("https://")
    ? `wss://${resolvedBase.slice("https://".length)}`
    : resolvedBase.startsWith("http://")
      ? `ws://${resolvedBase.slice("http://".length)}`
      : resolvedBase;
  return `${wsBase}/api/v1/ws/editable-documents/${encodeURIComponent(editableDocId)}`;
}

/**
 * Bounded exponential backoff with optional deterministic jitter factor [0, 1].
 */
export function computeReconnectDelayMs(
  attempt: number,
  options: { baseMs?: number; maxMs?: number; jitterRatio?: number; randomValue?: number } = {},
): number {
  const baseMs = options.baseMs ?? 500;
  const maxMs = options.maxMs ?? 15000;
  const jitterRatio = options.jitterRatio ?? 0.25;
  const randomValue = options.randomValue ?? Math.random();

  const safeAttempt = Math.max(0, attempt);
  const expDelay = Math.min(maxMs, baseMs * 2 ** safeAttempt);
  const jitterSpan = expDelay * jitterRatio;
  const jitter = (randomValue * 2 - 1) * jitterSpan;
  return Math.max(100, Math.round(Math.min(maxMs, expDelay + jitter)));
}

/**
 * Deduplicates metadata-only events by `event_id` (bounded FIFO) and detects
 * sequence gaps via monotonic `sync_seq` tracking.
 */
export class SyncEventTracker {
  private readonly maxSeenIds: number;
  private readonly seenIds = new Set<string>();
  private readonly seenOrder: string[] = [];
  private lastSeq = 0;

  constructor(options: { initialSeq?: number; maxSeenIds?: number } = {}) {
    this.lastSeq = Math.max(0, options.initialSeq ?? 0);
    this.maxSeenIds = Math.max(10, options.maxSeenIds ?? 500);
  }

  getLastSeq(): number {
    return this.lastSeq;
  }

  reset(initialSeq = 0): void {
    this.seenIds.clear();
    this.seenOrder.length = 0;
    this.lastSeq = Math.max(0, initialSeq);
  }

  /**
   * Process an incoming server event and classify it as:
   * - `duplicate`: event_id already seen or stale seq <= lastSeq
   * - `gap`: seq jumped by more than 1 (missed events; caller must REST-sync)
   * - `accepted`: normal in-order event
   */
  ingest(event: ServerEventEnvelope): "accepted" | "duplicate" | "gap" {
    if (event.event_id) {
      if (this.seenIds.has(event.event_id)) {
        return "duplicate";
      }
      this.seenIds.add(event.event_id);
      this.seenOrder.push(event.event_id);
      if (this.seenOrder.length > this.maxSeenIds) {
        const evicted = this.seenOrder.shift();
        if (evicted) this.seenIds.delete(evicted);
      }
    }

    const isSequenced =
      event.type === "revision_saved" ||
      event.type === "branch_created" ||
      event.type === "branch_merged" ||
      event.type === "comment_updated" ||
      event.type === "review_updated" ||
      event.type === "reference_updated";

    if (typeof event.seq === "number" && event.seq >= 0) {
      if (event.type === "presence_snapshot" || event.type === "sync_ok") {
        if (event.seq > this.lastSeq) {
          this.lastSeq = event.seq;
        }
        return "accepted";
      }

      if (event.type === "sync_required") {
        if (event.seq > this.lastSeq) {
          this.lastSeq = event.seq;
        }
        return "gap";
      }

      if (isSequenced) {
        if (event.seq <= this.lastSeq) {
          return "duplicate";
        }
        const hadGap = event.seq > this.lastSeq + 1;
        this.lastSeq = event.seq;
        return hadGap ? "gap" : "accepted";
      }
    }

    return "accepted";
  }
}

/**
 * Strictly enforce that invited reviewers can only advertise `viewing` presence.
 */
export function normalizePresenceState(
  canEdit: boolean,
  requestedState: PresenceState,
): PresenceState {
  if (!canEdit) return "viewing";
  return requestedState;
}

/**
 * Determine whether a sequenced live event makes the editor's open base revision stale.
 */
export function isBaseRevisionStaleFromEvent(params: {
  event: ServerEventEnvelope;
  activeBranchId: string | null;
  baseRevisionId: string | null;
}): boolean {
  const { event, activeBranchId, baseRevisionId } = params;
  if (event.type !== "revision_saved" && event.type !== "branch_merged") {
    return false;
  }
  if (!event.revision_id || !baseRevisionId) {
    return false;
  }
  if (event.branch_id && activeBranchId && event.branch_id !== activeBranchId) {
    return false;
  }
  return event.revision_id !== baseRevisionId;
}

/**
 * Strictly in-memory pending save buffer (zero localStorage/sessionStorage/IndexedDB).
 * Preserves the exact base revision ID and idempotency key for safe retries.
 */
export class InMemorySaveBuffer {
  private pending: PendingSaveEntry | null = null;

  get(): PendingSaveEntry | null {
    return this.pending ? { ...this.pending, blocks: cloneBlocks(this.pending.blocks) } : null;
  }

  hasPending(): boolean {
    return this.pending !== null;
  }

  stage(entry: Omit<PendingSaveEntry, "attempts" | "createdAt">): PendingSaveEntry {
    // Reuse existing idempotency key if staging identical doc/branch/base payload.
    const existing = this.pending;
    const sameTarget =
      existing &&
      existing.editableDocId === entry.editableDocId &&
      existing.branchId === entry.branchId &&
      existing.baseRevisionId === entry.baseRevisionId &&
      existing.idempotencyKey === entry.idempotencyKey;

    if (sameTarget && existing) {
      this.pending = {
        ...existing,
        attempts: existing.attempts + 1,
      };
      return this.get()!;
    }

    this.pending = {
      editableDocId: entry.editableDocId,
      branchId: entry.branchId,
      baseRevisionId: entry.baseRevisionId,
      blocks: cloneBlocks(entry.blocks),
      changeSummary: entry.changeSummary,
      idempotencyKey: entry.idempotencyKey,
      attempts: 1,
      createdAt: new Date().toISOString(),
    };
    return this.get()!;
  }

  markRetried(): PendingSaveEntry | null {
    if (!this.pending) return null;
    this.pending = {
      ...this.pending,
      attempts: this.pending.attempts + 1,
    };
    return this.get();
  }

  clear(): void {
    this.pending = null;
  }
}

export function cloneBlocks(blocks: EditorBlock[]): EditorBlock[] {
  return blocks.map((b) => ({
    ...b,
    runs: b.runs ? b.runs.map((r) => ({ ...r })) : undefined,
  }));
}

/**
 * Generate a safe, branch-name-compliant recovery branch name from the current timestamp.
 */
export function buildRecoveryBranchName(baseName?: string): string {
  const cleanBase = (baseName ?? "draft")
    .toLowerCase()
    .replace(/[^a-z0-9-]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 32) || "draft";
  const stamp = new Date().toISOString().slice(11, 19).replace(/:/g, "");
  return `${cleanBase}-recovery-${stamp}`;
}

export const LOGOUT_EVENT_NAME = "vaidh:logout";

export function dispatchVaidhLogoutEvent(): void {
  if (typeof window !== "undefined") {
    window.dispatchEvent(new CustomEvent(LOGOUT_EVENT_NAME));
  }
}
