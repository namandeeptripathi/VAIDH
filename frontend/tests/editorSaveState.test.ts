import assert from "node:assert/strict";
import test from "node:test";
import {
  evaluateSaveAttempt,
  isDirtySaveState,
  resolveEditSaveState,
  resolveSaveFailure,
  resolveSaveSuccess,
  shouldHandleSaveShortcut,
  type EditorSaveState,
} from "../src/lib/editorSaveState.ts";
import { serializeStructuredContentCanonical } from "../src/lib/tiptapAdapter.ts";
import type { EditorBlock } from "../src/lib/types.ts";

function makeBlocks(text: string): EditorBlock[] {
  return [{ block_id: "blk_001", kind: "paragraph", level: null, text }];
}

function createDeferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

test("1. two rapid save requests do not dispatch overlapping API calls", async () => {
  const savedBlocks = makeBlocks("Initial draft");
  const editedBlocks = makeBlocks("Updated draft");
  const deferred = createDeferred<{ revisionNumber: number; replayed: boolean }>();

  let isInFlight = false;
  let apiCalls = 0;
  let saveState: EditorSaveState = "unsaved";
  let lastSavedCanonical: string | null = serializeStructuredContentCanonical(savedBlocks);
  let latestBlocks = editedBlocks;

  async function runSave() {
    const attempt = evaluateSaveAttempt({
      canEdit: true,
      baseRevisionId: "rev_1",
      blocks: latestBlocks,
      revokedAccess: false,
      isInFlight,
      lastSavedCanonical,
      hasPendingBuffer: false,
    });
    if (!attempt.shouldProceed) return;

    isInFlight = true;
    saveState = "saving";
    apiCalls += 1;
    try {
      const res = await deferred.promise;
      const outcome = resolveSaveSuccess({
        stagedCanonical: attempt.canonical,
        latestCanonical: serializeStructuredContentCanonical(latestBlocks),
        revisionNumber: res.revisionNumber,
        replayed: res.replayed,
      });
      lastSavedCanonical = outcome.lastSavedCanonical;
      saveState = outcome.nextSaveState;
    } finally {
      isInFlight = false;
    }
  }

  const first = runSave();
  const second = runSave(); // Rapid second Cmd+S / double-click while first is in flight
  assert.equal(apiCalls, 1);
  assert.equal(saveState, "saving");

  deferred.resolve({ revisionNumber: 2, replayed: false });
  await Promise.all([first, second]);

  assert.equal(apiCalls, 1);
  assert.equal(saveState, "saved");
  assert.equal(isDirtySaveState(saveState), false);
});

test("2. editing while a save request is pending keeps newer draft marked unsaved", async () => {
  const v1 = makeBlocks("Version 1");
  const v2 = makeBlocks("Version 2 typed in-flight");
  const deferred = createDeferred<{ revisionNumber: number; replayed: boolean }>();

  let isInFlight = false;
  let saveState: EditorSaveState = "unsaved";
  let changeSummary = "Save v1";
  let lastSavedCanonical: string | null = serializeStructuredContentCanonical(makeBlocks("Base"));
  let latestBlocks = v1;

  const attempt = evaluateSaveAttempt({
    canEdit: true,
    baseRevisionId: "rev_1",
    blocks: latestBlocks,
    revokedAccess: false,
    isInFlight,
    lastSavedCanonical,
    hasPendingBuffer: false,
  });
  assert.equal(attempt.shouldProceed, true);
  if (!attempt.shouldProceed) return;

  isInFlight = true;
  saveState = "saving";

  // Simulate user typing v2 BEFORE the save request for v1 resolves.
  latestBlocks = v2;
  const editTransition = resolveEditSaveState({
    nextCanonical: serializeStructuredContentCanonical(v2),
    lastSavedCanonical,
    currentSaveState: saveState,
  });
  saveState = editTransition.nextSaveState;
  assert.equal(saveState, "unsaved");

  deferred.resolve({ revisionNumber: 2, replayed: false });
  const res = await deferred.promise;
  isInFlight = false;

  const outcome = resolveSaveSuccess({
    stagedCanonical: attempt.canonical,
    latestCanonical: serializeStructuredContentCanonical(latestBlocks),
    revisionNumber: res.revisionNumber,
    replayed: res.replayed,
  });
  lastSavedCanonical = outcome.lastSavedCanonical;
  if (outcome.clearChangeSummary) changeSummary = "";
  saveState = outcome.nextSaveState;

  assert.equal(outcome.stillClean, false);
  assert.equal(saveState, "unsaved");
  assert.equal(isDirtySaveState(saveState), true);
  assert.equal(changeSummary, "Save v1");
  assert.match(outcome.statusMessage, /newer unsaved edits/i);
});

test("3. failed save preserves dirty state and never displays Saved", () => {
  const serverErr = resolveSaveFailure({
    isApiError: true,
    status: 500,
    code: "internal_error",
    isOnline: true,
  });
  assert.equal(serverErr.nextSaveState, "error");
  assert.equal(isDirtySaveState(serverErr.nextSaveState), true);
  assert.equal(serverErr.shouldClearBuffer, false);

  const offlineErr = resolveSaveFailure({
    isApiError: false,
    isOnline: false,
  });
  assert.equal(offlineErr.nextSaveState, "offline");
  assert.equal(isDirtySaveState(offlineErr.nextSaveState), true);
  assert.equal(offlineErr.shouldClearBuffer, false);

  const conflictErr = resolveSaveFailure({
    isApiError: true,
    status: 409,
    code: "revision_conflict",
    isOnline: true,
  });
  assert.equal(conflictErr.nextSaveState, "conflict");
  assert.equal(isDirtySaveState(conflictErr.nextSaveState), true);
  assert.equal(conflictErr.shouldClearBuffer, true);
  assert.equal(conflictErr.shouldRevokeAccess, false);
});

test("4. reverting content to last saved canonical content clears dirty state", () => {
  const savedCanonical = serializeStructuredContentCanonical(makeBlocks("Original clause"));
  const editedCanonical = serializeStructuredContentCanonical(makeBlocks("Original clause edited"));

  const dirty = resolveEditSaveState({
    nextCanonical: editedCanonical,
    lastSavedCanonical: savedCanonical,
    currentSaveState: "saved",
  });
  assert.equal(dirty.nextSaveState, "unsaved");
  assert.equal(isDirtySaveState(dirty.nextSaveState), true);

  const reverted = resolveEditSaveState({
    nextCanonical: savedCanonical,
    lastSavedCanonical: savedCanonical,
    currentSaveState: dirty.nextSaveState,
  });
  assert.equal(reverted.nextSaveState, "saved");
  assert.equal(isDirtySaveState(reverted.nextSaveState), false);
});

test("5. saving unchanged canonical content does not dispatch a new revision request", () => {
  const blocks = makeBlocks("Already persisted text");
  const canonical = serializeStructuredContentCanonical(blocks);

  const attempt = evaluateSaveAttempt({
    canEdit: true,
    baseRevisionId: "rev_2",
    blocks,
    revokedAccess: false,
    isInFlight: false,
    lastSavedCanonical: canonical,
    hasPendingBuffer: false,
  });
  assert.equal(attempt.shouldProceed, false);
  assert.equal(attempt.nextSaveState, "saved");
});

test("6. after a successful save, subsequent edits transition cleanly back to dirty", () => {
  const v1 = makeBlocks("Saved version");
  const v2 = makeBlocks("Saved version + new sentence");
  const v1Canonical = serializeStructuredContentCanonical(v1);
  const v2Canonical = serializeStructuredContentCanonical(v2);

  const savedOutcome = resolveSaveSuccess({
    stagedCanonical: v1Canonical,
    latestCanonical: v1Canonical,
    revisionNumber: 3,
    replayed: false,
  });
  assert.equal(savedOutcome.nextSaveState, "saved");
  assert.equal(savedOutcome.lastSavedCanonical, v1Canonical);

  const nextEdit = resolveEditSaveState({
    nextCanonical: v2Canonical,
    lastSavedCanonical: savedOutcome.lastSavedCanonical,
    currentSaveState: savedOutcome.nextSaveState,
  });
  assert.equal(nextEdit.nextSaveState, "unsaved");
  assert.equal(isDirtySaveState(nextEdit.nextSaveState), true);
});

test("7. Cmd+S and Ctrl+S trigger save when editor is editable, dirty, and idle", () => {
  const cmdS = shouldHandleSaveShortcut({
    key: "s",
    code: "KeyS",
    metaKey: true,
    ctrlKey: false,
    targetTagName: "DIV",
    targetIsContentEditable: true,
    targetInsideEditorCanvas: true,
    canEdit: true,
    inspectingRevision: false,
    isDirty: true,
    isInFlight: false,
  });
  assert.deepEqual(cmdS, { preventDefault: true, shouldSave: true });

  const ctrlS = shouldHandleSaveShortcut({
    key: "S",
    code: "KeyS",
    metaKey: false,
    ctrlKey: true,
    targetTagName: "DIV",
    targetIsContentEditable: true,
    targetInsideEditorCanvas: true,
    canEdit: true,
    inspectingRevision: false,
    isDirty: true,
    isInFlight: false,
  });
  assert.deepEqual(ctrlS, { preventDefault: true, shouldSave: true });
});

test("8. Cmd/Ctrl+S ignores unrelated inputs, textareas, selects, IME, and normal typing", () => {
  for (const tag of ["INPUT", "TEXTAREA", "SELECT"]) {
    assert.deepEqual(
      shouldHandleSaveShortcut({
        key: "s",
        code: "KeyS",
        metaKey: true,
        ctrlKey: false,
        targetTagName: tag,
        canEdit: true,
        inspectingRevision: false,
        isDirty: true,
        isInFlight: false,
      }),
      { preventDefault: false, shouldSave: false },
    );
  }

  // Non-editor contentEditable element
  assert.deepEqual(
    shouldHandleSaveShortcut({
      key: "s",
      code: "KeyS",
      ctrlKey: true,
      metaKey: false,
      targetTagName: "DIV",
      targetIsContentEditable: true,
      targetInsideEditorCanvas: false,
      canEdit: true,
      inspectingRevision: false,
      isDirty: true,
      isInFlight: false,
    }),
    { preventDefault: false, shouldSave: false },
  );

  // Normal typing without modifier
  assert.deepEqual(
    shouldHandleSaveShortcut({
      key: "s",
      code: "KeyS",
      metaKey: false,
      ctrlKey: false,
      canEdit: true,
      inspectingRevision: false,
      isDirty: true,
      isInFlight: false,
    }),
    { preventDefault: false, shouldSave: false },
  );

  // Alt modifier or IME composition or already prevented
  assert.deepEqual(
    shouldHandleSaveShortcut({
      key: "s",
      metaKey: true,
      ctrlKey: false,
      altKey: true,
      canEdit: true,
      inspectingRevision: false,
      isDirty: true,
      isInFlight: false,
    }),
    { preventDefault: false, shouldSave: false },
  );
  assert.deepEqual(
    shouldHandleSaveShortcut({
      key: "s",
      metaKey: true,
      ctrlKey: false,
      isComposing: true,
      canEdit: true,
      inspectingRevision: false,
      isDirty: true,
      isInFlight: false,
    }),
    { preventDefault: false, shouldSave: false },
  );
  assert.deepEqual(
    shouldHandleSaveShortcut({
      key: "s",
      metaKey: true,
      ctrlKey: false,
      defaultPrevented: true,
      canEdit: true,
      inspectingRevision: false,
      isDirty: true,
      isInFlight: false,
    }),
    { preventDefault: false, shouldSave: false },
  );
});

test("9. Cmd/Ctrl+S suppresses duplicate saves while in-flight and preserves failed dirty state", () => {
  const whileInFlight = shouldHandleSaveShortcut({
    key: "s",
    metaKey: true,
    ctrlKey: false,
    canEdit: true,
    inspectingRevision: false,
    isDirty: true,
    isInFlight: true,
  });
  assert.deepEqual(whileInFlight, { preventDefault: true, shouldSave: false });

  const afterFailure = resolveSaveFailure({
    isApiError: true,
    status: 500,
    code: "internal_error",
    isOnline: true,
  });
  assert.equal(afterFailure.nextSaveState, "error");
  assert.equal(isDirtySaveState(afterFailure.nextSaveState), true);
  assert.equal(afterFailure.shouldClearBuffer, false);

  const retryShortcut = shouldHandleSaveShortcut({
    key: "s",
    ctrlKey: true,
    metaKey: false,
    canEdit: true,
    inspectingRevision: false,
    isDirty: isDirtySaveState(afterFailure.nextSaveState),
    isInFlight: false,
  });
  assert.deepEqual(retryShortcut, { preventDefault: true, shouldSave: true });
});
