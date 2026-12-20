import { serializeStructuredContentCanonical } from "./tiptapAdapter.ts";
import type { EditorBlock } from "./types.ts";

export type EditorSaveState =
  | "loading"
  | "saved"
  | "unsaved"
  | "saving"
  | "offline"
  | "conflict"
  | "error";

export function isDirtySaveState(saveState: EditorSaveState): boolean {
  return (
    saveState === "unsaved" ||
    saveState === "conflict" ||
    saveState === "error" ||
    saveState === "offline"
  );
}

/**
 * Pure decision helper for whether a manual/shortcut save request should dispatch.
 * Guards against overlapping in-flight saves and redundant saves of unchanged content.
 */
export function evaluateSaveAttempt(params: {
  canEdit: boolean;
  baseRevisionId: string | null;
  blocks: EditorBlock[];
  revokedAccess: boolean;
  isInFlight: boolean;
  lastSavedCanonical: string | null;
  hasPendingBuffer: boolean;
}):
  | { shouldProceed: true; canonical: string }
  | { shouldProceed: false; canonical: string | null; nextSaveState?: "saved" } {
  if (!params.canEdit || !params.baseRevisionId || params.blocks.length === 0 || params.revokedAccess) {
    return { shouldProceed: false, canonical: null };
  }
  if (params.isInFlight) {
    return { shouldProceed: false, canonical: null };
  }

  const canonical = serializeStructuredContentCanonical(params.blocks);
  if (
    params.lastSavedCanonical !== null &&
    canonical === params.lastSavedCanonical &&
    !params.hasPendingBuffer
  ) {
    return { shouldProceed: false, canonical, nextSaveState: "saved" };
  }

  return { shouldProceed: true, canonical };
}

/**
 * Pure transition helper for local content edits (including undo/revert back to last saved).
 */
export function resolveEditSaveState(params: {
  nextCanonical: string;
  lastSavedCanonical: string | null;
  currentSaveState: EditorSaveState;
}): {
  nextSaveState: EditorSaveState;
  clearPendingBuffer: boolean;
  clearStatusMessage: boolean;
} {
  if (
    params.lastSavedCanonical !== null &&
    params.nextCanonical === params.lastSavedCanonical
  ) {
    return {
      nextSaveState: params.currentSaveState === "conflict" ? "conflict" : "saved",
      clearPendingBuffer: true,
      clearStatusMessage: true,
    };
  }
  return {
    nextSaveState: params.currentSaveState === "conflict" ? "conflict" : "unsaved",
    clearPendingBuffer: true,
    clearStatusMessage: true,
  };
}

/**
 * Pure transition helper executed when a revision save API request succeeds.
 * Never marks newer in-flight edits as "saved".
 */
export function resolveSaveSuccess(params: {
  stagedCanonical: string;
  latestCanonical: string;
  revisionNumber: number;
  replayed: boolean;
}): {
  lastSavedCanonical: string;
  stillClean: boolean;
  nextSaveState: "saved" | "unsaved";
  clearChangeSummary: boolean;
  statusMessage: string;
} {
  const stillClean = params.latestCanonical === params.stagedCanonical;
  if (stillClean) {
    return {
      lastSavedCanonical: params.stagedCanonical,
      stillClean: true,
      nextSaveState: "saved",
      clearChangeSummary: true,
      statusMessage: params.replayed
        ? `Retry matched already-saved Revision ${params.revisionNumber} (no duplicate created).`
        : `Saved as immutable Revision ${params.revisionNumber}.`,
    };
  }
  return {
    lastSavedCanonical: params.stagedCanonical,
    stillClean: false,
    nextSaveState: "unsaved",
    clearChangeSummary: false,
    statusMessage: `Saved Revision ${params.revisionNumber}. You have newer unsaved edits.`,
  };
}

/**
 * Pure transition helper executed when a revision save API request fails.
 * Guarantees a failed save NEVER returns "saved".
 */
export function resolveSaveFailure(params: {
  isApiError: boolean;
  status?: number;
  code?: string;
  isOnline: boolean;
}): {
  nextSaveState: "error" | "conflict" | "offline";
  shouldRevokeAccess: boolean;
  shouldClearBuffer: boolean;
} {
  if (
    params.isApiError &&
    (params.status === 401 || params.status === 403 || params.status === 404)
  ) {
    return {
      nextSaveState: "error",
      shouldRevokeAccess: true,
      shouldClearBuffer: true,
    };
  }
  if (
    params.isApiError &&
    params.status === 409 &&
    params.code === "revision_conflict"
  ) {
    return {
      nextSaveState: "conflict",
      shouldRevokeAccess: false,
      shouldClearBuffer: true,
    };
  }
  if (!params.isApiError || !params.isOnline) {
    return {
      nextSaveState: "offline",
      shouldRevokeAccess: false,
      shouldClearBuffer: false,
    };
  }
  return {
    nextSaveState: "error",
    shouldRevokeAccess: false,
    shouldClearBuffer: false,
  };
}

/**
 * Pure decision helper for Cmd/Ctrl+S save shortcuts.
 * Prevents browser Save Page when applicable and skips unrelated form controls
 * or IME composition events.
 */
export function shouldHandleSaveShortcut(params: {
  key: string;
  code?: string;
  metaKey: boolean;
  ctrlKey: boolean;
  altKey?: boolean;
  isComposing?: boolean;
  defaultPrevented?: boolean;
  targetTagName?: string | null;
  targetIsContentEditable?: boolean;
  targetInsideEditorCanvas?: boolean;
  canEdit: boolean;
  inspectingRevision: boolean;
  isDirty: boolean;
  isInFlight: boolean;
}): { preventDefault: boolean; shouldSave: boolean } {
  if (params.isComposing || params.defaultPrevented) {
    return { preventDefault: false, shouldSave: false };
  }
  const hasPrimaryModifier = params.metaKey || params.ctrlKey;
  if (!hasPrimaryModifier || params.altKey) {
    return { preventDefault: false, shouldSave: false };
  }
  const keyLower = params.key.toLowerCase();
  if (keyLower !== "s" && params.code !== "KeyS") {
    return { preventDefault: false, shouldSave: false };
  }

  const tag = (params.targetTagName ?? "").toUpperCase();
  const isUnrelatedFormControl =
    tag === "INPUT" ||
    tag === "TEXTAREA" ||
    tag === "SELECT" ||
    (Boolean(params.targetIsContentEditable) && !params.targetInsideEditorCanvas);
  if (isUnrelatedFormControl) {
    return { preventDefault: false, shouldSave: false };
  }

  const canSaveNow =
    params.canEdit &&
    !params.inspectingRevision &&
    params.isDirty &&
    !params.isInFlight;

  return { preventDefault: true, shouldSave: canSaveNow };
}
