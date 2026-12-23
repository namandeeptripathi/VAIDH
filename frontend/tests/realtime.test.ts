import assert from "node:assert/strict";
import { describe, it } from "node:test";
import {
  InMemorySaveBuffer,
  SyncEventTracker,
  WS_CLOSE_FORBIDDEN,
  WS_CLOSE_NOT_FOUND,
  WS_CLOSE_UNAUTHORIZED,
  buildDocumentWsUrl,
  buildRecoveryBranchName,
  computeReconnectDelayMs,
  isBaseRevisionStaleFromEvent,
  isTerminalCloseCode,
  normalizePresenceState,
  type ServerEventEnvelope,
} from "../src/lib/realtime.ts";

function makeEvent(overrides: Partial<ServerEventEnvelope> = {}): ServerEventEnvelope {
  return {
    event_id: overrides.event_id ?? `ev-${Math.random().toString(16).slice(2)}`,
    type: overrides.type ?? "revision_saved",
    editable_document_id: overrides.editable_document_id ?? "doc-1",
    seq: overrides.seq,
    branch_id: overrides.branch_id ?? "br-main",
    revision_id: overrides.revision_id ?? "rev-2",
    revision_number: overrides.revision_number ?? 2,
    actor_user_id: overrides.actor_user_id ?? "u-1",
    actor_name: overrides.actor_name ?? "Arjun",
    occurred_at: overrides.occurred_at ?? "2026-12-20T00:00:00Z",
  };
}

describe("realtime URL & close code guards", () => {
  it("derives ws/wss URLs with no tokens in query parameters", () => {
    assert.equal(
      buildDocumentWsUrl("http://localhost:8000", "doc/123"),
      "ws://localhost:8000/api/v1/ws/editable-documents/doc%2F123",
    );
    assert.equal(
      buildDocumentWsUrl("https://vaidh.example.com/", "doc-456"),
      "wss://vaidh.example.com/api/v1/ws/editable-documents/doc-456",
    );
    const url = buildDocumentWsUrl("http://localhost:8000", "doc-1");
    assert.equal(url.includes("?"), false);
    assert.equal(url.includes("token"), false);
    assert.equal(
      buildDocumentWsUrl("", "doc-1"),
      "ws://localhost:8000/api/v1/ws/editable-documents/doc-1",
    );
  });

  it("treats 4401, 4403, and 4404 as terminal close codes", () => {
    assert.equal(isTerminalCloseCode(WS_CLOSE_UNAUTHORIZED), true);
    assert.equal(isTerminalCloseCode(WS_CLOSE_FORBIDDEN), true);
    assert.equal(isTerminalCloseCode(WS_CLOSE_NOT_FOUND), true);
    assert.equal(isTerminalCloseCode(1006), false);
    assert.equal(isTerminalCloseCode(1011), false);
  });
});

describe("reconnect backoff", () => {
  it("scales exponentially, respects max cap, and applies jitter bounds", () => {
    const a0 = computeReconnectDelayMs(0, { baseMs: 500, maxMs: 15000, jitterRatio: 0, randomValue: 0.5 });
    const a1 = computeReconnectDelayMs(1, { baseMs: 500, maxMs: 15000, jitterRatio: 0, randomValue: 0.5 });
    const a2 = computeReconnectDelayMs(2, { baseMs: 500, maxMs: 15000, jitterRatio: 0, randomValue: 0.5 });
    const a10 = computeReconnectDelayMs(10, { baseMs: 500, maxMs: 15000, jitterRatio: 0, randomValue: 0.5 });

    assert.equal(a0, 500);
    assert.equal(a1, 1000);
    assert.equal(a2, 2000);
    assert.equal(a10, 15000);

    const lowJitter = computeReconnectDelayMs(1, { baseMs: 500, maxMs: 15000, jitterRatio: 0.25, randomValue: 0 });
    const highJitter = computeReconnectDelayMs(1, { baseMs: 500, maxMs: 15000, jitterRatio: 0.25, randomValue: 1 });
    assert.equal(lowJitter, 750);
    assert.equal(highJitter, 1250);
  });
});

describe("SyncEventTracker dedupe & gap detection", () => {
  it("accepts in-order events, drops duplicate event_ids and stale seqs, and detects gaps", () => {
    const tracker = new SyncEventTracker({ initialSeq: 0, maxSeenIds: 10 });

    assert.equal(tracker.ingest(makeEvent({ event_id: "e0", type: "presence_snapshot", seq: 0 })), "accepted");
    assert.equal(tracker.ingest(makeEvent({ event_id: "e1", type: "revision_saved", seq: 1 })), "accepted");
    assert.equal(tracker.getLastSeq(), 1);

    // Duplicate event_id rejected
    assert.equal(tracker.ingest(makeEvent({ event_id: "e1", type: "revision_saved", seq: 2 })), "duplicate");
    assert.equal(tracker.getLastSeq(), 1);

    // Stale seq <= lastSeq rejected even with new event_id
    assert.equal(tracker.ingest(makeEvent({ event_id: "e-stale", type: "revision_saved", seq: 1 })), "duplicate");

    // Missed events (seq jumps 1 -> 4) detected as gap
    assert.equal(tracker.ingest(makeEvent({ event_id: "e4", type: "revision_saved", seq: 4 })), "gap");
    assert.equal(tracker.getLastSeq(), 4);

    // sync_required always triggers gap
    assert.equal(tracker.ingest(makeEvent({ event_id: "e-sync", type: "sync_required", seq: 5 })), "gap");
    assert.equal(tracker.getLastSeq(), 5);

    // Reset clears seen IDs and sequence
    tracker.reset(0);
    assert.equal(tracker.getLastSeq(), 0);
    assert.equal(tracker.ingest(makeEvent({ event_id: "e1", type: "revision_saved", seq: 1 })), "accepted");
  });

  it("tracks comment_updated, reference_updated, and review_updated as sequenced events (M-1)", () => {
    const tracker = new SyncEventTracker({ initialSeq: 0, maxSeenIds: 10 });
    assert.equal(tracker.ingest(makeEvent({ event_id: "c1", type: "comment_updated", seq: 1 })), "accepted");
    assert.equal(tracker.ingest(makeEvent({ event_id: "r2", type: "reference_updated", seq: 2 })), "accepted");
    assert.equal(tracker.ingest(makeEvent({ event_id: "v3", type: "review_updated", seq: 3 })), "accepted");
    assert.equal(tracker.getLastSeq(), 3);

    // Duplicate and stale rejected
    assert.equal(tracker.ingest(makeEvent({ event_id: "v3", type: "review_updated", seq: 4 })), "duplicate");
    assert.equal(tracker.ingest(makeEvent({ event_id: "c-stale", type: "comment_updated", seq: 2 })), "duplicate");

    // Sequence jump detected as gap
    assert.equal(tracker.ingest(makeEvent({ event_id: "v6", type: "review_updated", seq: 6 })), "gap");
    assert.equal(tracker.getLastSeq(), 6);
  });
});

describe("presence & stale revision rules", () => {
  it("forces invited reviewers to viewing presence", () => {
    assert.equal(normalizePresenceState(false, "editing"), "viewing");
    assert.equal(normalizePresenceState(false, "viewing"), "viewing");
    assert.equal(normalizePresenceState(true, "editing"), "editing");
    assert.equal(normalizePresenceState(true, "viewing"), "viewing");
  });

  it("flags stale base revision only for matching active branch when revision differs", () => {
    assert.equal(
      isBaseRevisionStaleFromEvent({
        event: makeEvent({ type: "revision_saved", branch_id: "br-main", revision_id: "rev-2" }),
        activeBranchId: "br-main",
        baseRevisionId: "rev-1",
      }),
      true,
    );

    // Same revision ID -> not stale (own save)
    assert.equal(
      isBaseRevisionStaleFromEvent({
        event: makeEvent({ type: "revision_saved", branch_id: "br-main", revision_id: "rev-1" }),
        activeBranchId: "br-main",
        baseRevisionId: "rev-1",
      }),
      false,
    );

    // Different branch -> not stale
    assert.equal(
      isBaseRevisionStaleFromEvent({
        event: makeEvent({ type: "revision_saved", branch_id: "br-other", revision_id: "rev-9" }),
        activeBranchId: "br-main",
        baseRevisionId: "rev-1",
      }),
      false,
    );

    // Branch merged onto active branch -> stale
    assert.equal(
      isBaseRevisionStaleFromEvent({
        event: makeEvent({ type: "branch_merged", branch_id: "br-main", revision_id: "rev-merge-5" }),
        activeBranchId: "br-main",
        baseRevisionId: "rev-1",
      }),
      true,
    );

    // Non-revision event -> not stale
    assert.equal(
      isBaseRevisionStaleFromEvent({
        event: makeEvent({ type: "branch_created", branch_id: "br-main", revision_id: "rev-9" }),
        activeBranchId: "br-main",
        baseRevisionId: "rev-1",
      }),
      false,
    );
  });
});

describe("InMemorySaveBuffer & recovery branch naming", () => {
  it("preserves exact idempotency key and isolates cloned blocks until cleared", () => {
    const buffer = new InMemorySaveBuffer();
    assert.equal(buffer.hasPending(), false);

    const blocks = [{ block_id: "b1", kind: "paragraph" as const, level: null, text: "Draft v1" }];
    const staged = buffer.stage({
      editableDocId: "doc-1",
      branchId: null,
      baseRevisionId: "rev-1",
      blocks,
      changeSummary: "Offline edit",
      idempotencyKey: "idem-fixed-123",
    });

    // Mutate caller's array after staging; buffer remains untouched.
    blocks[0].text = "Mutated externally";
    assert.equal(staged.idempotencyKey, "idem-fixed-123");
    assert.equal(buffer.get()?.blocks[0].text, "Draft v1");
    assert.equal(buffer.get()?.attempts, 1);

    // Retry preserves identical idempotency key and increments attempts.
    const retried = buffer.markRetried();
    assert.equal(retried?.idempotencyKey, "idem-fixed-123");
    assert.equal(retried?.attempts, 2);

    // Clear wipes buffered legal content from memory (e.g. logout/revocation/save success).
    buffer.clear();
    assert.equal(buffer.hasPending(), false);
    assert.equal(buffer.get(), null);
  });

  it("builds sanitized recovery branch names", () => {
    const name = buildRecoveryBranchName("My Main / Branch!");
    assert.match(name, /^my-main-branch-recovery-\d{6}$/);
  });
});
