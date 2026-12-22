"use client";

import dynamic from "next/dynamic";
import Link from "next/link";
import { FormEvent, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ApiError, api } from "@/lib/api";
import {
  blockKindLabel,
  computeListSequenceNumbers,
  getBlockAnchorLabel,
  getBlockDisplayLabel,
  reconcileBlockRuns,
} from "@/lib/editorBlocks";
import {
  DEFAULT_DOCUMENT_LAYOUT,
  type DocumentFontFamily,
  type DocumentFontSizePt,
  type DocumentLayoutConfig,
  type PageSize,
} from "@/lib/documentLayout";
import {
  evaluateSaveAttempt,
  isDirtySaveState,
  resolveEditSaveState,
  resolveSaveFailure,
  resolveSaveSuccess,
  shouldHandleSaveShortcut,
  type EditorSaveState,
} from "@/lib/editorSaveState";
import { serializeStructuredContentCanonical } from "@/lib/tiptapAdapter";
import { useDocumentRealtime } from "@/hooks/useDocumentRealtime";
import {
  InMemorySaveBuffer,
  LOGOUT_EVENT_NAME,
  buildRecoveryBranchName,
  isBaseRevisionStaleFromEvent,
  type ServerEventEnvelope,
} from "@/lib/realtime";
import type {
  BranchSummary,
  CommentItem,
  DocumentItem,
  EditableDocumentDetail,
  EditorBlock,
  EditorBlockKind,
  ReferenceItem,
  RevisionConflictInfo,
  RevisionDetail,
  RevisionSummaryItem,
} from "@/lib/types";
import { DocumentEditorCanvas } from "./DocumentEditorCanvas";
import { DocumentPreviewModal } from "./DocumentPreviewModal";

const AIAssistantPanel = dynamic(
  () => import("./AIAssistantPanel").then((m) => m.AIAssistantPanel),
  { ssr: false },
);

const BranchReviewMergePanel = dynamic(
  () => import("./BranchReviewMergePanel").then((m) => m.BranchReviewMergePanel),
  { ssr: false },
);

/**
 * Temporary feature flag for Phase 3 Tiptap Rich-Text Canvas rollout.
 * - Enabled by default (`NEXT_PUBLIC_ENABLE_TIPTAP_EDITOR` unset or `"true"`).
 * - Set `NEXT_PUBLIC_ENABLE_TIPTAP_EDITOR=false` to fall back to the legacy
 *   textarea-based canvas. Only one editor instance is ever mounted.
 */
const USE_TIPTAP_EDITOR = process.env.NEXT_PUBLIC_ENABLE_TIPTAP_EDITOR !== "false";

type SaveState = EditorSaveState;

export interface EditorContextMeta {
  title: string;
  revisionCount: number;
  commentCount: number;
  referenceCount: number;
  isDirty: boolean;
}

interface StructuredDocumentEditorProps {
  matterId: string;
  editableDocId: string;
  firmName?: string;
  activeView?: "editor" | "history" | "comments" | "references";
  onViewChange?: (view: "editor" | "history" | "comments" | "references") => void;
  onContextChange?: (meta: EditorContextMeta) => void;
}

function generateClientId(prefix: string): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return `${prefix}_${crypto.randomUUID().slice(0, 12)}`;
  }
  return `${prefix}_${Date.now()}_${Math.random().toString(16).slice(2, 10)}`;
}

function generateIdempotencyKey(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }
  return `idem_${Date.now()}_${Math.random().toString(16).slice(2)}`;
}

function cloneBlocks(blocks: EditorBlock[]): EditorBlock[] {
  return blocks.map((b) => ({
    ...b,
    runs: b.runs ? b.runs.map((r) => ({ ...r })) : undefined,
  }));
}

export function StructuredDocumentEditor({
  matterId,
  editableDocId,
  firmName,
  activeView,
  onViewChange,
  onContextChange,
}: StructuredDocumentEditorProps) {
  const canvasSectionRef = useRef<HTMLDivElement>(null);
  const sidePanelRef = useRef<HTMLElement>(null);
  const [doc, setDoc] = useState<EditableDocumentDetail | null>(null);
  const [branches, setBranches] = useState<BranchSummary[]>([]);
  const [activeBranchId, setActiveBranchId] = useState<string | null>(null);
  const [revisions, setRevisions] = useState<RevisionSummaryItem[]>([]);
  const [comments, setComments] = useState<CommentItem[]>([]);
  const [references, setReferences] = useState<ReferenceItem[]>([]);
  const [matterSourceDocs, setMatterSourceDocs] = useState<DocumentItem[]>([]);

  const [blocks, setBlocks] = useState<EditorBlock[]>([]);
  const [baseRevisionId, setBaseRevisionId] = useState<string | null>(null);
  const [externalSyncNonce, setExternalSyncNonce] = useState(0);
  const [changeSummary, setChangeSummary] = useState("");

  const [saveState, setSaveState] = useState<SaveState>("loading");
  const [statusMessage, setStatusMessage] = useState<string | null>(null);
  const [conflictInfo, setConflictInfo] = useState<RevisionConflictInfo | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);

  // Read-only inspection of an earlier revision (never modifies it).
  const [inspectingRevision, setInspectingRevision] = useState<RevisionDetail | null>(null);
  const [loadingRevisionId, setLoadingRevisionId] = useState<string | null>(null);

  // Keep a single idempotency key and strictly in-memory pending save buffer for safe retries.
  const pendingIdempotencyKeyRef = useRef<string | null>(null);
  const saveBufferRef = useRef(new InMemorySaveBuffer());
  const autoRetryingRef = useRef(false);
  const saveInFlightRef = useRef(false);
  const lastSavedCanonicalRef = useRef<string | null>(null);
  const blocksRef = useRef<EditorBlock[]>([]);
  blocksRef.current = blocks;

  // Realtime collaboration & recovery state
  const [focusedBlockId, setFocusedBlockId] = useState<string | null>(null);
  const [revokedAccess, setRevokedAccess] = useState(false);
  const [revokedMessage, setRevokedMessage] = useState<string | null>(null);
  const [reviewRefreshTick, setReviewRefreshTick] = useState(0);
  const [staleNotice, setStaleNotice] = useState<{
    latestRevisionId: string | null;
    latestRevisionNumber: number | null;
    authorName: string | null;
  } | null>(null);
  const [savingAsBranch, setSavingAsBranch] = useState(false);

  // Side panel tab: derived directly from controlled activeView when an inspector view is selected.
  const [internalTab, setInternalTab] = useState<"history" | "comments" | "references">("history");
  const activeTab: "history" | "comments" | "references" =
    activeView && activeView !== "editor" ? activeView : internalTab;

  // Compact contextual drawer for Workflows (Branches / Reviews / Merge) and AI Assistant.
  const [openDrawer, setOpenDrawer] = useState<"workflows" | "ai" | null>(null);

  // Presentation-only document layout (strictly in-memory; never stored in EditorBlock[] or localStorage).
  const [layout, setLayout] = useState<DocumentLayoutConfig>(DEFAULT_DOCUMENT_LAYOUT);
  const [layoutOpen, setLayoutOpen] = useState(false);
  const layoutPopoverRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!openDrawer && !layoutOpen) return;
    function onKeyDown(e: KeyboardEvent) {
      if (e.key === "Escape") {
        setOpenDrawer(null);
        setLayoutOpen(false);
      }
    }
    function onMouseDown(e: MouseEvent) {
      if (
        layoutOpen &&
        layoutPopoverRef.current &&
        !layoutPopoverRef.current.contains(e.target as Node)
      ) {
        setLayoutOpen(false);
      }
    }
    window.addEventListener("keydown", onKeyDown);
    window.addEventListener("mousedown", onMouseDown);
    return () => {
      window.removeEventListener("keydown", onKeyDown);
      window.removeEventListener("mousedown", onMouseDown);
    };
  }, [openDrawer, layoutOpen]);

  // Comment form
  const [commentBody, setCommentBody] = useState("");
  const [commentBlockId, setCommentBlockId] = useState<string>("");
  const [commentBusy, setCommentBusy] = useState(false);

  // Reference form
  const [refSourceDocId, setRefSourceDocId] = useState<string>("");
  const [refBlockId, setRefBlockId] = useState<string>("");
  const [refLocation, setRefLocation] = useState("");
  const [refNote, setRefNote] = useState("");
  const [refBusy, setRefBusy] = useState(false);

  const [previewTarget, setPreviewTarget] = useState<{
    id: string;
    display_name: string;
    detected_file_type: string;
  } | null>(null);

  const isDirty = isDirtySaveState(saveState);
  const canEdit = Boolean(doc?.permissions.can_edit) && !revokedAccess;
  const canComment = Boolean(doc?.permissions.can_comment) && !revokedAccess;

  // Refs for reading current editor state inside realtime callbacks without tearing down WS.
  const isDirtyRef = useRef(isDirty);
  isDirtyRef.current = isDirty;

  // Report lightweight document metadata up to the contextual sidebar.
  const docTitle = doc?.title ?? "";
  const revisionCount = revisions.length;
  const commentCount = comments.length;
  const referenceCount = references.length;
  useEffect(() => {
    if (!onContextChange) return;
    onContextChange({
      title: docTitle,
      revisionCount,
      commentCount,
      referenceCount,
      isDirty,
    });
  }, [onContextChange, docTitle, revisionCount, commentCount, referenceCount, isDirty]);

  // Scroll the selected region into view on narrower single-column viewports.
  useEffect(() => {
    if (!activeView) return;
    if (activeView === "editor") {
      if (typeof window !== "undefined" && window.innerWidth <= 1024) {
        canvasSectionRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
      }
      return;
    }
    setInternalTab(activeView);
    if (typeof window !== "undefined" && window.innerWidth <= 1024) {
      sidePanelRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
    }
  }, [activeView]);

  function selectPanelTab(tab: "history" | "comments" | "references") {
    setInternalTab(tab);
    onViewChange?.(tab);
  }
  const activeBranchIdRef = useRef(activeBranchId);
  const baseRevisionIdRef = useRef(baseRevisionId);
  useEffect(() => {
    isDirtyRef.current = isDirty;
    activeBranchIdRef.current = activeBranchId;
    baseRevisionIdRef.current = baseRevisionId;
  }, [isDirty, activeBranchId, baseRevisionId]);

  const refreshAuthoritativeMetadata = useCallback(
    async (opts: { reloadBlocksIfClean?: boolean } = {}) => {
      if (revokedAccess) return;
      try {
        const [detail, branchList, commentList, refList] = await Promise.all([
          api.getEditableDocument(editableDocId),
          api.listBranches(editableDocId),
          api.listComments(editableDocId),
          api.listReferences(editableDocId),
        ]);
        const currentBranchId =
          activeBranchIdRef.current && branchList.some((b) => b.id === activeBranchIdRef.current)
            ? activeBranchIdRef.current
            : (branchList.find((b) => b.is_default)?.id ?? branchList[0]?.id ?? null);
        const currentBranch = branchList.find((b) => b.id === currentBranchId) ?? null;

        setDoc(detail);
        setBranches(branchList);
        setComments(commentList);
        setReferences(refList);

        if (currentBranch && !currentBranch.is_default) {
          const branchRevs = await api.listBranchRevisions(editableDocId, currentBranch.id);
          setRevisions(branchRevs);
        } else {
          const allRevs = await api.listRevisions(editableDocId);
          setRevisions(allRevs);
        }

        if (
          currentBranch &&
          baseRevisionIdRef.current &&
          currentBranch.head_revision_id !== baseRevisionIdRef.current
        ) {
          if (isDirtyRef.current) {
            setStaleNotice({
              latestRevisionId: currentBranch.head_revision_id,
              latestRevisionNumber: currentBranch.head_revision_number,
              authorName: null,
            });
          } else if (opts.reloadBlocksIfClean) {
            const branchDetail = await api.getBranch(editableDocId, currentBranch.id);
            const loadedBlocks = cloneBlocks(branchDetail.head_revision.content.blocks);
            setBlocks(loadedBlocks);
            lastSavedCanonicalRef.current = serializeStructuredContentCanonical(loadedBlocks);
            setBaseRevisionId(branchDetail.head_revision.id);
            setExternalSyncNonce((n) => n + 1);
            setStaleNotice(null);
            setSaveState("saved");
          }
        }
      } catch (err) {
        if (err instanceof ApiError && (err.status === 401 || err.status === 403 || err.status === 404)) {
          saveBufferRef.current.clear();
          setRevokedAccess(true);
          setRevokedMessage(
            err.status === 401
              ? "Your session has ended. Please sign in again. Document sync has been stopped."
              : "Your access to this document has been revoked. Document sync has been stopped.",
          );
        }
      }
    },
    [editableDocId, revokedAccess],
  );

  const handleRealtimeEvent = useCallback(
    (event: ServerEventEnvelope) => {
      if (
        event.type === "revision_saved" ||
        event.type === "branch_merged" ||
        event.type === "branch_created"
      ) {
        if (
          isBaseRevisionStaleFromEvent({
            event,
            activeBranchId: activeBranchIdRef.current,
            baseRevisionId: baseRevisionIdRef.current,
          })
        ) {
          if (isDirtyRef.current) {
            setStaleNotice({
              latestRevisionId: event.revision_id ?? null,
              latestRevisionNumber: event.revision_number ?? null,
              authorName: event.actor_name ?? null,
            });
            void refreshAuthoritativeMetadata({ reloadBlocksIfClean: false });
            return;
          }
        }
        void refreshAuthoritativeMetadata({ reloadBlocksIfClean: !isDirtyRef.current });
        if (event.type === "branch_merged") {
          setReviewRefreshTick((t) => t + 1);
        }
        return;
      }
      if (
        event.type === "comment_updated" ||
        event.type === "reference_updated" ||
        event.type === "review_updated"
      ) {
        void refreshAuthoritativeMetadata({ reloadBlocksIfClean: false });
        if (event.type === "review_updated") {
          setReviewRefreshTick((t) => t + 1);
        }
      }
    },
    [refreshAuthoritativeMetadata],
  );

  const handleRealtimeSyncRequired = useCallback(() => {
    void refreshAuthoritativeMetadata({ reloadBlocksIfClean: !isDirtyRef.current });
    setReviewRefreshTick((t) => t + 1);
  }, [refreshAuthoritativeMetadata]);

  const handleAccessRevoked = useCallback((reason: string) => {
    saveBufferRef.current.clear();
    pendingIdempotencyKeyRef.current = null;
    setRevokedAccess(true);
    setRevokedMessage(
      reason === "session_revoked"
        ? "Your session ended or was revoked. Further document synchronization is blocked."
        : "Your access to this document has been revoked. Unsaved edits shown on screen will not be retried.",
    );
  }, []);

  const realtime = useDocumentRealtime({
    editableDocId,
    enabled: Boolean(doc) && !revokedAccess,
    canEdit: Boolean(doc?.permissions.can_edit) && !revokedAccess,
    onEvent: handleRealtimeEvent,
    onSyncRequired: handleRealtimeSyncRequired,
    onAccessRevoked: handleAccessRevoked,
    onReconnect: () => {
      void refreshAuthoritativeMetadata({ reloadBlocksIfClean: !isDirtyRef.current });
    },
  });

  // Update ephemeral presence whenever branch, focus, or read/edit state changes.
  useEffect(() => {
    if (!doc || revokedAccess) return;
    realtime.updatePresence({
      branchId: activeBranchId,
      focusedBlockId: canEdit && !inspectingRevision ? focusedBlockId : null,
      state: canEdit && !inspectingRevision && focusedBlockId ? "editing" : "viewing",
    });
  }, [doc, revokedAccess, activeBranchId, focusedBlockId, canEdit, inspectingRevision, realtime.updatePresence]);

  // Clear in-memory pending save buffer immediately on logout event.
  useEffect(() => {
    function handleLogout() {
      saveBufferRef.current.clear();
      pendingIdempotencyKeyRef.current = null;
      setRevokedAccess(true);
      setRevokedMessage("You have signed out. Pending saves were cleared from memory.");
    }
    window.addEventListener(LOGOUT_EVENT_NAME, handleLogout);
    return () => window.removeEventListener(LOGOUT_EVENT_NAME, handleLogout);
  }, []);

  const loadAll = useCallback(async () => {
    setSaveState("loading");
    setLoadError(null);
    setConflictInfo(null);
    setStatusMessage(null);
    try {
      const [detail, revList, branchList, commentList, refList, workspace] = await Promise.all([
        api.getEditableDocument(editableDocId),
        api.listRevisions(editableDocId),
        api.listBranches(editableDocId),
        api.listComments(editableDocId),
        api.listReferences(editableDocId),
        api.listWorkspace(matterId, null),
      ]);
      setDoc(detail);
      setRevisions(revList);
      setBranches(branchList);
      setComments(commentList);
      setReferences(refList);
      setMatterSourceDocs(workspace.documents);
      const defaultBranch = branchList.find((b) => b.is_default) ?? branchList[0] ?? null;
      setActiveBranchId((prev) =>
        prev && branchList.some((b) => b.id === prev) ? prev : (defaultBranch?.id ?? null),
      );
      if (detail.current_revision) {
        const loadedBlocks = cloneBlocks(detail.current_revision.content.blocks);
        setBlocks(loadedBlocks);
        lastSavedCanonicalRef.current = serializeStructuredContentCanonical(loadedBlocks);
        setBaseRevisionId(detail.current_revision.id);
      } else {
        setBlocks([]);
        lastSavedCanonicalRef.current = null;
        setBaseRevisionId(null);
      }
      setExternalSyncNonce((n) => n + 1);
      setInspectingRevision(null);
      pendingIdempotencyKeyRef.current = null;
      setSaveState("saved");
    } catch (err) {
      setLoadError(err instanceof ApiError ? err.message : "Failed to load document editor.");
      setSaveState("error");
    }
  }, [editableDocId, matterId]);

  const branchSwitchSeqRef = useRef(0);

  const handleSelectBranch = useCallback(
    async (branchId: string, opts?: { skipConfirm?: boolean }) => {
      if (
        !opts?.skipConfirm &&
        isDirty &&
        !window.confirm("You have unsaved changes on the current branch. Switch branch anyway?")
      ) {
        // Refresh branch list only so any newly created branch remains selectable
        // without discarding unsaved editor content or save buffer.
        void api
          .listBranches(editableDocId)
          .then((latest) => setBranches(latest))
          .catch(() => {});
        return;
      }
      const reqSeq = ++branchSwitchSeqRef.current;
      setSaveState("loading");
      setStatusMessage(null);
      setStaleNotice(null);
      setConflictInfo(null);
      try {
        const [branchDetail, branchRevs, latestBranches, latestComments, latestRefs] =
          await Promise.all([
            api.getBranch(editableDocId, branchId),
            api.listBranchRevisions(editableDocId, branchId),
            api.listBranches(editableDocId),
            api.listComments(editableDocId),
            api.listReferences(editableDocId),
          ]);
        if (reqSeq !== branchSwitchSeqRef.current) {
          return;
        }
        setBranches(latestBranches);
        setActiveBranchId(branchDetail.id);
        setRevisions(branchRevs);
        setComments(latestComments);
        setReferences(latestRefs);
        if (branchDetail.is_default) {
          setDoc((prev) =>
            prev
              ? {
                  ...prev,
                  current_revision_id: branchDetail.head_revision.id,
                  current_revision_number: branchDetail.head_revision.revision_number,
                }
              : prev,
          );
        }
        const loadedBlocks = cloneBlocks(branchDetail.head_revision.content.blocks);
        setBlocks(loadedBlocks);
        lastSavedCanonicalRef.current = serializeStructuredContentCanonical(loadedBlocks);
        setBaseRevisionId(branchDetail.head_revision.id);
        setExternalSyncNonce((n) => n + 1);
        setInspectingRevision(null);
        pendingIdempotencyKeyRef.current = null;
        saveBufferRef.current.clear();
        setSaveState("saved");
      } catch (err) {
        if (reqSeq !== branchSwitchSeqRef.current) {
          return;
        }
        setStatusMessage(err instanceof ApiError ? err.message : "Failed to load branch.");
        setSaveState("error");
      }
    },
    [editableDocId, isDirty],
  );

  useEffect(() => {
    loadAll();
  }, [loadAll]);

  // Warn user before leaving tab/page with unsaved edits (no localStorage caching of legal text).
  useEffect(() => {
    function handleBeforeUnload(e: BeforeUnloadEvent) {
      if (isDirty) {
        e.preventDefault();
        e.returnValue = "";
      }
    }
    window.addEventListener("beforeunload", handleBeforeUnload);
    return () => window.removeEventListener("beforeunload", handleBeforeUnload);
  }, [isDirty]);

  const markDirty = useCallback(() => {
    pendingIdempotencyKeyRef.current = null;
    saveBufferRef.current.clear();
    setSaveState((prev) => (prev === "conflict" ? "conflict" : "unsaved"));
    setStatusMessage(null);
  }, []);

  const handleTiptapChange = useCallback((nextBlocks: EditorBlock[]) => {
    setBlocks(nextBlocks);
    blocksRef.current = nextBlocks;
    const nextCanonical = serializeStructuredContentCanonical(nextBlocks);
    setSaveState((prev) => {
      const transition = resolveEditSaveState({
        nextCanonical,
        lastSavedCanonical: lastSavedCanonicalRef.current,
        currentSaveState: prev,
      });
      if (transition.clearPendingBuffer) {
        pendingIdempotencyKeyRef.current = null;
        saveBufferRef.current.clear();
      }
      if (transition.clearStatusMessage) {
        setStatusMessage(null);
      }
      return transition.nextSaveState;
    });
  }, []);

  function updateBlockText(blockId: string, nextText: string) {
    setBlocks((prev) =>
      prev.map((b) =>
        b.block_id === blockId
          ? { ...b, text: nextText, runs: reconcileBlockRuns(b.text, nextText, b.runs) }
          : b,
      ),
    );
    markDirty();
  }

  function updateBlockKind(blockId: string, nextKind: EditorBlockKind) {
    setBlocks((prev) =>
      prev.map((b) =>
        b.block_id === blockId
          ? {
              ...b,
              kind: nextKind,
              level: nextKind === "heading" ? b.level ?? 2 : null,
            }
          : b,
      ),
    );
    markDirty();
  }

  function updateBlockLevel(blockId: string, nextLevel: number) {
    setBlocks((prev) =>
      prev.map((b) => (b.block_id === blockId ? { ...b, level: nextLevel } : b)),
    );
    markDirty();
  }

  function addBlockAfter(index: number, kind: EditorBlockKind = "paragraph") {
    const newBlock: EditorBlock = {
      block_id: generateClientId("blk"),
      kind,
      level: kind === "heading" ? 2 : null,
      text: "",
    };
    setBlocks((prev) => {
      const next = [...prev];
      next.splice(index + 1, 0, newBlock);
      return next;
    });
    markDirty();
  }

  function removeBlock(blockId: string) {
    if (blocks.length <= 1) return;
    setBlocks((prev) => prev.filter((b) => b.block_id !== blockId));
    markDirty();
  }

  function moveBlock(index: number, delta: -1 | 1) {
    const target = index + delta;
    if (target < 0 || target >= blocks.length) return;
    setBlocks((prev) => {
      const next = [...prev];
      const [moved] = next.splice(index, 1);
      next.splice(target, 0, moved);
      return next;
    });
    markDirty();
  }

  const handleSave = useCallback(async () => {
    const attempt = evaluateSaveAttempt({
      canEdit,
      baseRevisionId,
      blocks,
      revokedAccess,
      isInFlight: saveInFlightRef.current,
      lastSavedCanonical: lastSavedCanonicalRef.current,
      hasPendingBuffer: saveBufferRef.current.hasPending(),
    });
    if (!attempt.shouldProceed) {
      if (attempt.nextSaveState === "saved") {
        setSaveState((prev) => (prev === "conflict" ? "conflict" : "saved"));
      }
      return;
    }

    if (!pendingIdempotencyKeyRef.current) {
      pendingIdempotencyKeyRef.current = generateIdempotencyKey();
    }
    const idemKey = pendingIdempotencyKeyRef.current;
    const activeBranch = branches.find((b) => b.id === activeBranchId) ?? null;

    // Stage in strictly in-memory buffer for safe offline/lost-reply retry.
    const staged = saveBufferRef.current.stage({
      editableDocId,
      branchId: activeBranch && !activeBranch.is_default ? activeBranch.id : null,
      baseRevisionId: baseRevisionId!,
      blocks,
      changeSummary: changeSummary.trim() || (activeBranch && !activeBranch.is_default ? "Updated branch draft" : "Updated draft"),
      idempotencyKey: idemKey,
    });
    const stagedCanonical = serializeStructuredContentCanonical(staged.blocks);

    if (typeof navigator !== "undefined" && !navigator.onLine) {
      setSaveState("offline");
      setStatusMessage(
        "You are offline. Your unsaved edits are buffered safely in memory and will retry automatically when reconnected.",
      );
      return;
    }

    saveInFlightRef.current = true;
    setSaveState("saving");
    setStatusMessage(null);
    setConflictInfo(null);
    try {
      const result = staged.branchId
        ? await api.saveBranchRevision(editableDocId, staged.branchId, {
            base_revision_id: staged.baseRevisionId,
            content: { blocks: staged.blocks },
            change_summary: staged.changeSummary,
            idempotency_key: staged.idempotencyKey,
          })
        : await api.saveRevision(editableDocId, {
            base_revision_id: staged.baseRevisionId,
            content: { blocks: staged.blocks },
            change_summary: staged.changeSummary,
            idempotency_key: staged.idempotencyKey,
          });
      pendingIdempotencyKeyRef.current = null;
      saveBufferRef.current.clear();
      setStaleNotice(null);
      setBaseRevisionId(result.revision.id);
      setInspectingRevision(null);

      // Only clear dirty state if the user has NOT typed further edits while the save was in flight.
      const outcome = resolveSaveSuccess({
        stagedCanonical,
        latestCanonical: serializeStructuredContentCanonical(blocksRef.current),
        revisionNumber: result.revision.revision_number,
        replayed: result.replayed,
      });
      lastSavedCanonicalRef.current = outcome.lastSavedCanonical;
      if (outcome.clearChangeSummary) {
        setChangeSummary("");
      }
      setSaveState(outcome.nextSaveState);
      setStatusMessage(outcome.statusMessage);

      // Refresh document metadata, branches, revision list, and comments (for anchor status).
      const [detail, branchList, revList, commentList] = await Promise.all([
        api.getEditableDocument(editableDocId),
        api.listBranches(editableDocId),
        activeBranch && !activeBranch.is_default
          ? api.listBranchRevisions(editableDocId, activeBranch.id)
          : api.listRevisions(editableDocId),
        api.listComments(editableDocId),
      ]);
      setDoc(detail);
      setBranches(branchList);
      setRevisions(revList);
      setComments(commentList);
    } catch (err) {
      const failure = resolveSaveFailure({
        isApiError: err instanceof ApiError,
        status: err instanceof ApiError ? err.status : undefined,
        code: err instanceof ApiError ? err.code : undefined,
        isOnline: typeof navigator === "undefined" || navigator.onLine,
      });
      if (failure.shouldClearBuffer) {
        saveBufferRef.current.clear();
      }
      if (failure.shouldRevokeAccess) {
        pendingIdempotencyKeyRef.current = null;
        setRevokedAccess(true);
        setRevokedMessage(
          err instanceof ApiError && err.status === 401
            ? "Your session ended while saving. Your unsaved edits remain visible on screen only."
            : "Your access was revoked. Your offline edits could not be saved.",
        );
        setSaveState(failure.nextSaveState);
        return;
      }
      if (failure.nextSaveState === "conflict") {
        setSaveState("conflict");
        setConflictInfo(err instanceof ApiError ? (err.conflict ?? null) : null);
        setStatusMessage(
          "Conflict detected: another user saved a newer revision. Your unsaved edits remain preserved in memory below.",
        );
        return;
      }
      if (failure.nextSaveState === "offline") {
        setSaveState("offline");
        setStatusMessage(
          "Network unavailable while saving. Your edits remain buffered in memory with the same idempotency key and will retry safely when reconnected.",
        );
        return;
      }
      setSaveState("error");
      setStatusMessage(
        `${err instanceof Error ? err.message : "Save failed."} Your unsaved changes are still in the editor — you can safely retry.`,
      );
    } finally {
      saveInFlightRef.current = false;
    }
  }, [canEdit, baseRevisionId, blocks, revokedAccess, branches, activeBranchId, editableDocId, changeSummary]);

  // Automatically retry buffered save once when realtime connection returns.
  useEffect(() => {
    if (
      realtime.connectionState === "connected" &&
      !revokedAccess &&
      saveBufferRef.current.hasPending() &&
      !autoRetryingRef.current &&
      saveState === "offline"
    ) {
      autoRetryingRef.current = true;
      void handleSave().finally(() => {
        autoRetryingRef.current = false;
      });
    }
  }, [realtime.connectionState, revokedAccess, saveState, handleSave]);

  useEffect(() => {
    function onWindowKeyDown(event: KeyboardEvent) {
      const target = event.target instanceof Element ? event.target : null;
      const decision = shouldHandleSaveShortcut({
        key: event.key,
        code: event.code,
        metaKey: event.metaKey,
        ctrlKey: event.ctrlKey,
        altKey: event.altKey,
        isComposing: event.isComposing,
        defaultPrevented: event.defaultPrevented,
        targetTagName: target?.tagName ?? null,
        targetIsContentEditable: target instanceof HTMLElement ? target.isContentEditable : false,
        targetInsideEditorCanvas: Boolean(target?.closest(".vaidh-tiptap-content")),
        canEdit,
        inspectingRevision: Boolean(inspectingRevision),
        isDirty: isDirtyRef.current,
        isInFlight: saveInFlightRef.current,
      });
      if (!decision.preventDefault) return;
      event.preventDefault();
      if (decision.shouldSave) {
        void handleSave();
      }
    }
    window.addEventListener("keydown", onWindowKeyDown);
    return () => {
      window.removeEventListener("keydown", onWindowKeyDown);
    };
  }, [canEdit, inspectingRevision, handleSave]);

  async function handleSaveAsNewBranch() {
    if (!canEdit || !baseRevisionId || blocks.length === 0 || revokedAccess) return;
    const activeBranch = branches.find((b) => b.id === activeBranchId) ?? null;
    const suggested = buildRecoveryBranchName(activeBranch?.name ?? "draft");
    const chosen = window.prompt(
      "Enter a name for the new recovery branch (your unsaved edits will be saved there without overwriting anyone's work):",
      suggested,
    );
    if (!chosen || !chosen.trim()) return;

    setSavingAsBranch(true);
    setStatusMessage(null);
    try {
      const newBranch = await api.createBranch(editableDocId, {
        name: chosen.trim(),
        base_revision_id: baseRevisionId,
      });
      const saved = await api.saveBranchRevision(editableDocId, newBranch.id, {
        base_revision_id: newBranch.head_revision.id,
        content: { blocks },
        change_summary: changeSummary.trim() || `Saved recovery draft on ${newBranch.name}`,
        idempotency_key: generateIdempotencyKey(),
      });
      pendingIdempotencyKeyRef.current = null;
      saveBufferRef.current.clear();
      lastSavedCanonicalRef.current = serializeStructuredContentCanonical(blocks);
      setConflictInfo(null);
      setStaleNotice(null);
      setInspectingRevision(null);
      setActiveBranchId(newBranch.id);
      setBaseRevisionId(saved.revision.id);
      setChangeSummary("");
      setSaveState("saved");
      setStatusMessage(
        `Saved your edits to new branch "${newBranch.name}" as immutable Revision ${saved.revision.revision_number}.`,
      );
      const [detail, branchList, branchRevs] = await Promise.all([
        api.getEditableDocument(editableDocId),
        api.listBranches(editableDocId),
        api.listBranchRevisions(editableDocId, newBranch.id),
      ]);
      setDoc(detail);
      setBranches(branchList);
      setRevisions(branchRevs);
    } catch (err) {
      if (err instanceof ApiError && (err.status === 401 || err.status === 403 || err.status === 404)) {
        saveBufferRef.current.clear();
        setRevokedAccess(true);
        setRevokedMessage("Your access was revoked. Could not create a recovery branch.");
        return;
      }
      setStatusMessage(
        err instanceof ApiError
          ? `Could not save to new branch: ${err.message}`
          : "Network error while saving to new branch. Your edits are still in memory.",
      );
    } finally {
      setSavingAsBranch(false);
    }
  }

  async function handleInspectRevision(revisionId: string) {
    setLoadingRevisionId(revisionId);
    setStatusMessage(null);
    try {
      const detail = await api.getRevision(editableDocId, revisionId);
      setInspectingRevision(detail);
    } catch (err) {
      setStatusMessage(
        err instanceof ApiError ? err.message : "Unable to load selected revision.",
      );
    } finally {
      setLoadingRevisionId(null);
    }
  }

  async function handleReloadLatest() {
    if (
      isDirty &&
      !window.confirm(
        "Reloading the latest revision will replace the unsaved edits currently shown in the editor. Continue?",
      )
    ) {
      return;
    }
    await loadAll();
  }

  function resolveTargetRevisionId(): string | null {
    if (inspectingRevision) {
      return inspectingRevision.id;
    }
    if (baseRevisionId) {
      return baseRevisionId;
    }
    const activeBranch = branches.find((b) => b.id === activeBranchId) ?? null;
    if (activeBranch?.head_revision_id) {
      return activeBranch.head_revision_id;
    }
    if (!activeBranch || activeBranch.is_default) {
      return doc?.current_revision_id ?? null;
    }
    return null;
  }

  async function handleAddComment(e: FormEvent) {
    e.preventDefault();
    const targetRevId = resolveTargetRevisionId();
    if (!canComment || saveState === "loading" || !commentBody.trim() || !targetRevId) return;
    setCommentBusy(true);
    setStatusMessage(null);
    try {
      await api.createComment(editableDocId, {
        revision_id: targetRevId,
        block_id: commentBlockId || null,
        body: commentBody.trim(),
      });
      setCommentBody("");
      const updated = await api.listComments(editableDocId);
      setComments(updated);
    } catch (err) {
      setStatusMessage(err instanceof ApiError ? err.message : "Unable to add comment.");
    } finally {
      setCommentBusy(false);
    }
  }

  async function handleToggleComment(comment: CommentItem) {
    try {
      if (comment.status === "open") {
        await api.resolveComment(comment.id);
      } else {
        await api.reopenComment(comment.id);
      }
      const updated = await api.listComments(editableDocId);
      setComments(updated);
    } catch (err) {
      setStatusMessage(err instanceof ApiError ? err.message : "Unable to update comment.");
    }
  }

  async function handleAddReference(e: FormEvent) {
    e.preventDefault();
    const targetRevId = resolveTargetRevisionId();
    if (!canEdit || saveState === "loading" || !refSourceDocId || !targetRevId) return;
    setRefBusy(true);
    setStatusMessage(null);
    try {
      await api.createReference(editableDocId, {
        revision_id: targetRevId,
        block_id: refBlockId || null,
        source_document_id: refSourceDocId,
        source_location: refLocation.trim(),
        note: refNote.trim() || null,
      });
      setRefLocation("");
      setRefNote("");
      const updated = await api.listReferences(editableDocId);
      setReferences(updated);
    } catch (err) {
      setStatusMessage(err instanceof ApiError ? err.message : "Unable to link reference.");
    } finally {
      setRefBusy(false);
    }
  }

  async function handleDeleteReference(refId: string) {
    if (!window.confirm("Remove this source reference?")) return;
    try {
      await api.deleteReference(refId);
      const updated = await api.listReferences(editableDocId);
      setReferences(updated);
    } catch (err) {
      setStatusMessage(err instanceof ApiError ? err.message : "Unable to remove reference.");
    }
  }

  const stateBadge = useMemo(() => {
    switch (saveState) {
      case "loading":
        return { label: "Loading", cls: "badge" };
      case "saving":
        return { label: "Saving...", cls: "badge badge-staged" };
      case "saved":
        return { label: "Saved", cls: "badge badge-saved" };
      case "unsaved":
        return { label: "Unsaved changes", cls: "badge badge-staged" };
      case "offline":
        return { label: "Offline — buffered in memory", cls: "badge badge-staged" };
      case "conflict":
        return { label: "Conflict detected", cls: "badge badge-conflict" };
      case "error":
        return { label: "Save failed", cls: "badge badge-conflict" };
    }
  }, [saveState]);

  const connectionBadge = useMemo(() => {
    switch (realtime.connectionState) {
      case "connected":
        return { label: "Live: Connected", cls: "badge badge-saved" };
      case "connecting":
        return { label: "Live: Connecting...", cls: "badge" };
      case "reconnecting":
        return { label: "Live: Reconnecting...", cls: "badge badge-staged" };
      case "offline":
        return { label: "Live: Offline", cls: "badge badge-conflict" };
      case "revoked":
        return { label: "Live: Access revoked", cls: "badge badge-conflict" };
    }
  }, [realtime.connectionState]);

  if (saveState === "loading" && !doc) {
    return (
      <section className="panel">
        <p className="muted-sm">Loading structured document editor...</p>
      </section>
    );
  }

  if (loadError && !doc) {
    return (
      <section className="panel status-error">
        <h2 style={{ margin: "0 0 0.35rem" }}>Unable to open editor</h2>
        <p style={{ margin: 0 }}>{loadError}</p>
      </section>
    );
  }

  if (!doc) return null;

  const displayedBlocks = inspectingRevision ? inspectingRevision.content.blocks : blocks;
  const activeBranch = branches.find((b) => b.id === activeBranchId) ?? null;
  const listNumbers = computeListSequenceNumbers(displayedBlocks);
  const tiptapSyncKey = `${editableDocId}:${activeBranchId ?? "default"}:${
    inspectingRevision ? `inspect:${inspectingRevision.id}` : "draft"
  }:${externalSyncNonce}`;

  return (
    <div className="editor-shell ed-shell--docfirst">
      {/* Compact Document Header */}
      <header className="ed-compact-header" aria-label="Document header and controls">
        <div className="ed-compact-header-left">
          <div className="ed-compact-title-row">
            <h1 className="ed-compact-title" title={doc.title}>
              {doc.title}
            </h1>
            <button
              type="button"
              className="ed-branch-trigger"
              onClick={() => setOpenDrawer((prev) => (prev === "workflows" ? null : "workflows"))}
              title="Open branches, reviews, and merge workflows"
            >
              <svg width="12" height="12" viewBox="0 0 24 24" fill="none" aria-hidden="true">
                <circle cx="6" cy="6" r="2.5" stroke="currentColor" strokeWidth="1.8" />
                <circle cx="18" cy="6" r="2.5" stroke="currentColor" strokeWidth="1.8" />
                <circle cx="6" cy="18" r="2.5" stroke="currentColor" strokeWidth="1.8" />
                <path d="M6 8.5v7M18 8.5c0 4-6 3.5-12 7" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" />
              </svg>
              <span>{activeBranch ? activeBranch.name : "main"}</span>
              <span className="ed-branch-rev">
                r{activeBranch ? activeBranch.head_revision_number : doc.current_revision_number}
              </span>
            </button>
            {!canEdit && <span className="badge">Read-only</span>}
          </div>

          <div className="ed-compact-meta">
            <span
              className={`ed-live-indicator ed-live-${realtime.connectionState}`}
              role="status"
              aria-live="polite"
              aria-label={`Realtime connection status: ${connectionBadge.label}`}
            >
              <span className="ed-live-dot" aria-hidden="true" />
              <span>{connectionBadge.label.replace("Live: ", "")}</span>
            </span>
            <span className="ed-meta-sep" aria-hidden="true">&middot;</span>
            <span className={stateBadge.cls} role="status" aria-live="polite">
              {stateBadge.label}
            </span>
            {doc.source_display_name && (
              <>
                <span className="ed-meta-sep" aria-hidden="true">&middot;</span>
                <span className="ed-origin-text" title={`Source: ${doc.source_display_name}`}>
                  Origin: {doc.source_display_name}
                  {doc.source_revision != null ? ` v${doc.source_revision}` : ""}
                </span>
              </>
            )}
          </div>
        </div>

        <div className="ed-compact-header-right">
          {realtime.participants.length > 0 && !revokedAccess && (
            <div className="ed-presence-compact" aria-label="Active collaborators">
              {realtime.participants.slice(0, 4).map((p) => {
                const branchName = branches.find((b) => b.id === p.branch_id)?.name;
                const roleLabel = p.role.replace("_", " ");
                const focusLabel = getBlockAnchorLabel(p.focused_block_id, displayedBlocks, listNumbers);
                const initials = p.full_name
                  .split(/\s+/)
                  .filter(Boolean)
                  .slice(0, 2)
                  .map((s) => s[0]?.toUpperCase() ?? "")
                  .join("");
                return (
                  <span
                    key={p.connection_id}
                    className={`ed-presence-avatar ${p.state === "editing" ? "editing" : "viewing"}`}
                    title={`${p.full_name} (${roleLabel}) — ${p.state}${branchName ? ` on ${branchName}` : ""}${focusLabel ? ` · ${focusLabel}` : ""}`}
                  >
                    {initials || "U"}
                  </span>
                );
              })}
              {realtime.participants.length > 4 && (
                <span className="ed-presence-more">+{realtime.participants.length - 4}</span>
              )}
            </div>
          )}

          <button
            type="button"
            className={`ed-tool-btn${openDrawer === "workflows" ? " is-active" : ""}`}
            aria-expanded={openDrawer === "workflows"}
            onClick={() => setOpenDrawer((prev) => (prev === "workflows" ? null : "workflows"))}
          >
            Workflows
          </button>

          <button
            type="button"
            className={`ed-tool-btn${openDrawer === "ai" ? " is-active" : ""}`}
            aria-expanded={openDrawer === "ai"}
            onClick={() => setOpenDrawer((prev) => (prev === "ai" ? null : "ai"))}
          >
            AI Assistant
          </button>

          <div className="ed-layout-menu-wrap" ref={layoutPopoverRef}>
            <button
              type="button"
              className={`ed-tool-btn${layoutOpen ? " is-active" : ""}`}
              aria-expanded={layoutOpen}
              aria-haspopup="dialog"
              onClick={() => setLayoutOpen((v) => !v)}
            >
              Layout
            </button>
            {layoutOpen && (
              <div
                className="ed-layout-popover"
                role="dialog"
                aria-label="Document page layout settings"
              >
                <div className="ed-lp-row">
                  <label htmlFor="lp-page-size">Page size</label>
                  <select
                    id="lp-page-size"
                    value={layout.pageSize}
                    onChange={(e) =>
                      setLayout((prev) => ({ ...prev, pageSize: e.target.value as PageSize }))
                    }
                  >
                    <option value="A4">A4 (210 × 297 mm)</option>
                    <option value="Letter">Letter (8.5 × 11 in)</option>
                  </select>
                </div>
                <div className="ed-lp-row">
                  <label htmlFor="lp-font-family">Font</label>
                  <select
                    id="lp-font-family"
                    value={layout.fontFamily}
                    onChange={(e) =>
                      setLayout((prev) => ({
                        ...prev,
                        fontFamily: e.target.value as DocumentFontFamily,
                      }))
                    }
                  >
                    <option value="serif">Serif (Legal)</option>
                    <option value="sans">Sans-serif</option>
                  </select>
                </div>
                <div className="ed-lp-row">
                  <label htmlFor="lp-font-size">Size</label>
                  <select
                    id="lp-font-size"
                    value={layout.fontSizePt}
                    onChange={(e) =>
                      setLayout((prev) => ({
                        ...prev,
                        fontSizePt: Number(e.target.value) as DocumentFontSizePt,
                      }))
                    }
                  >
                    <option value={10}>10 pt</option>
                    <option value={11}>11 pt</option>
                    <option value={12}>12 pt</option>
                  </select>
                </div>
                <div className="ed-lp-row">
                  <label htmlFor="lp-line-height">Line spacing</label>
                  <select
                    id="lp-line-height"
                    value={layout.lineHeight}
                    onChange={(e) =>
                      setLayout((prev) => ({ ...prev, lineHeight: Number(e.target.value) }))
                    }
                  >
                    <option value={1.35}>1.35</option>
                    <option value={1.55}>1.55</option>
                    <option value={1.75}>1.75</option>
                    <option value={2}>2.0</option>
                  </select>
                </div>
                <div className="ed-lp-row">
                  <label htmlFor="lp-para-spacing">Paragraph gap</label>
                  <select
                    id="lp-para-spacing"
                    value={layout.paragraphSpacingEm}
                    onChange={(e) =>
                      setLayout((prev) => ({
                        ...prev,
                        paragraphSpacingEm: Number(e.target.value),
                      }))
                    }
                  >
                    <option value={0.45}>Compact</option>
                    <option value={0.72}>Standard</option>
                    <option value={1.0}>Relaxed</option>
                  </select>
                </div>
                <div className="ed-lp-divider" />
                <label className="ed-lp-check">
                  <input
                    type="checkbox"
                    checked={layout.header.enabled}
                    onChange={(e) =>
                      setLayout((prev) => ({
                        ...prev,
                        header: { ...prev.header, enabled: e.target.checked },
                      }))
                    }
                  />
                  <span>Print header (title &amp; matter)</span>
                </label>
                <label className="ed-lp-check">
                  <input
                    type="checkbox"
                    checked={layout.footer.showPageNumbers}
                    onChange={(e) =>
                      setLayout((prev) => ({
                        ...prev,
                        footer: { ...prev.footer, showPageNumbers: e.target.checked },
                      }))
                    }
                  />
                  <span>Page numbers in print footer</span>
                </label>
                <div className="ed-lp-row ed-lp-col">
                  <label htmlFor="lp-conf-label">Header label (optional)</label>
                  <input
                    id="lp-conf-label"
                    type="text"
                    maxLength={80}
                    placeholder="e.g. CONFIDENTIAL"
                    value={layout.header.confidentialityLabel}
                    onChange={(e) =>
                      setLayout((prev) => ({
                        ...prev,
                        header: { ...prev.header, confidentialityLabel: e.target.value },
                      }))
                    }
                  />
                </div>
                <button
                  type="button"
                  className="ed-lp-reset"
                  onClick={() => setLayout(DEFAULT_DOCUMENT_LAYOUT)}
                >
                  Reset to A4 defaults
                </button>
              </div>
            )}
          </div>

          <button
            type="button"
            className="ed-tool-btn"
            title="Print or save as PDF"
            onClick={() => window.print()}
          >
            Print / PDF
          </button>

          {inspectingRevision ? (
            <button
              type="button"
              className="btn btn-secondary btn-sm"
              onClick={() => setInspectingRevision(null)}
            >
              Return to draft
            </button>
          ) : canEdit ? (
            <div className="ed-compact-save-group">
              <input
                type="text"
                value={changeSummary}
                onChange={(e) => setChangeSummary(e.target.value)}
                placeholder="Revision note…"
                aria-label="Change summary"
                className="ed-compact-summary-input"
              />
              <button
                type="button"
                className="btn btn-primary btn-inline btn-sm"
                onClick={() => void handleSave()}
                disabled={saveState === "saving" || !isDirty}
              >
                {saveState === "saving" ? (
                  <>
                    <span className="spinner" aria-hidden="true" />
                    <span>Saving…</span>
                  </>
                ) : saveState === "error" || saveState === "offline" ? (
                  "Retry save"
                ) : (
                  "Save revision"
                )}
              </button>
            </div>
          ) : null}
        </div>
      </header>

      {revokedAccess && revokedMessage && (
        <div className="alert-error" role="alert">
          <strong>Access restricted:</strong> {revokedMessage}
        </div>
      )}

      {staleNotice && !revokedAccess && (
        <div className="alert-error" role="alert">
          <div>
            <strong>Newer revision available:</strong>{" "}
            {staleNotice.latestRevisionNumber != null
              ? `Revision ${staleNotice.latestRevisionNumber}`
              : "A newer revision"}
            {staleNotice.authorName ? ` was saved by ${staleNotice.authorName}` : " was saved"}.
            Your unsaved edits remain preserved in memory — nothing has been overwritten.
          </div>
          <div className="row-actions" style={{ marginTop: "0.5rem" }}>
            {staleNotice.latestRevisionId && (
              <button
                type="button"
                className="btn btn-secondary btn-sm"
                onClick={() => handleInspectRevision(staleNotice.latestRevisionId!)}
              >
                Inspect latest (read-only)
              </button>
            )}
            {canEdit && (
              <button
                type="button"
                className="btn btn-primary btn-sm"
                style={{ width: "auto" }}
                disabled={savingAsBranch}
                onClick={() => void handleSaveAsNewBranch()}
              >
                {savingAsBranch ? "Creating branch..." : "Save as new branch"}
              </button>
            )}
            <button
              type="button"
              className="btn btn-secondary btn-sm"
              onClick={handleReloadLatest}
            >
              Reload latest (discard my unsaved edits)
            </button>
          </div>
        </div>
      )}

      {statusMessage && (
        <div
          className={
            saveState === "conflict" || saveState === "error" ? "alert-error" : "alert-success"
          }
          role={saveState === "conflict" || saveState === "error" ? "alert" : "status"}
        >
          <div>{statusMessage}</div>
          {saveState === "conflict" && conflictInfo && (
            <div className="conflict-detail">
              <span>
                Latest revision is <strong>Rev {conflictInfo.current_revision_number}</strong>
                {conflictInfo.current_author_name
                  ? ` saved by ${conflictInfo.current_author_name}`
                  : ""}
                {conflictInfo.current_updated_at
                  ? ` at ${new Date(conflictInfo.current_updated_at).toLocaleString()}`
                  : ""}
                .
              </span>
              <div className="row-actions" style={{ marginTop: "0.5rem" }}>
                {conflictInfo.current_revision_id && (
                  <button
                    type="button"
                    className="btn btn-secondary btn-sm"
                    onClick={() => handleInspectRevision(conflictInfo.current_revision_id!)}
                  >
                    Inspect latest (read-only)
                  </button>
                )}
                {canEdit && (
                  <button
                    type="button"
                    className="btn btn-primary btn-sm"
                    style={{ width: "auto" }}
                    disabled={savingAsBranch}
                    onClick={() => void handleSaveAsNewBranch()}
                  >
                    {savingAsBranch ? "Creating branch..." : "Save as new branch"}
                  </button>
                )}
                <button
                  type="button"
                  className="btn btn-secondary btn-sm"
                  onClick={handleReloadLatest}
                >
                  Reload latest (discard my unsaved edits)
                </button>
              </div>
            </div>
          )}
        </div>
      )}

      {inspectingRevision && (
        <div className="panel ed-inspect-banner" role="status">
          <div className="workspace-header">
            <div>
              <div className="ed-inspect-title">
                <strong>
                  Inspecting immutable Revision {inspectingRevision.revision_number}
                </strong>{" "}
                <span className="badge badge-accent">
                  {inspectingRevision.is_current ? "current" : "read-only snapshot"}
                </span>
              </div>
              <div className="muted-sm">
                Author: {inspectingRevision.author_name ?? "Unknown"} &middot;{" "}
                {new Date(inspectingRevision.created_at).toLocaleString()} &middot; SHA-256:{" "}
                <code>{inspectingRevision.content_sha256.slice(0, 12)}</code>
              </div>
            </div>
            <button
              type="button"
              className="btn btn-secondary btn-sm"
              onClick={() => setInspectingRevision(null)}
            >
              Back to my draft
            </button>
          </div>
        </div>
      )}

      {/* Main Document-First Workspace */}
      <div className="editor-layout ed-workspace-layout">
        <div ref={canvasSectionRef} className="editor-main-column ed-paper-stage">
          {USE_TIPTAP_EDITOR ? (
            <DocumentEditorCanvas
              blocks={displayedBlocks}
              externalSyncKey={tiptapSyncKey}
              editable={canEdit && !inspectingRevision}
              layout={layout}
              documentTitle={doc.title}
              matterReference={matterId}
              firmName={firmName}
              onChange={handleTiptapChange}
              onFocusBlockChange={setFocusedBlockId}
              onSaveShortcut={() => {
                if (canEdit && !inspectingRevision && isDirty) {
                  void handleSave();
                }
              }}
            />
          ) : (
          <article className="ed-paper-sheet" aria-label="Document content">
            {displayedBlocks.map((block, index) => {
              const listNumber = listNumbers.get(block.block_id) ?? 1;
              const level = block.kind === "heading" ? block.level ?? 2 : null;
              return (
                <div
                  key={block.block_id}
                  className="ed-flow-block"
                  data-kind={block.kind}
                  data-level={level ?? undefined}
                >
                  {canEdit && !inspectingRevision && (
                    <div
                      className="ed-flow-controls"
                      role="toolbar"
                      aria-label={`Formatting and actions for ${blockKindLabel(block.kind).toLowerCase()} ${index + 1}`}
                    >
                      <select
                        aria-label={`Block type for section ${index + 1}`}
                        value={block.kind}
                        onChange={(e) =>
                          updateBlockKind(block.block_id, e.target.value as EditorBlockKind)
                        }
                        className="ed-ctrl-select"
                      >
                        <option value="heading">Heading</option>
                        <option value="paragraph">Paragraph</option>
                        <option value="bullet_item">Bullet</option>
                        <option value="numbered_item">Numbered</option>
                      </select>
                      {block.kind === "heading" && (
                        <select
                          aria-label={`Heading level for section ${index + 1}`}
                          value={block.level ?? 2}
                          onChange={(e) => updateBlockLevel(block.block_id, Number(e.target.value))}
                          className="ed-ctrl-select ed-ctrl-level"
                        >
                          <option value={1}>H1</option>
                          <option value={2}>H2</option>
                          <option value={3}>H3</option>
                        </select>
                      )}
                      <span className="ed-ctrl-divider" aria-hidden="true" />
                      <button
                        type="button"
                        className="ed-ctrl-btn"
                        title="Move up"
                        aria-label="Move section up"
                        onClick={() => moveBlock(index, -1)}
                        disabled={index === 0}
                      >
                        &uarr;
                      </button>
                      <button
                        type="button"
                        className="ed-ctrl-btn"
                        title="Move down"
                        aria-label="Move section down"
                        onClick={() => moveBlock(index, 1)}
                        disabled={index === displayedBlocks.length - 1}
                      >
                        &darr;
                      </button>
                      <button
                        type="button"
                        className="ed-ctrl-btn"
                        title="Insert paragraph below"
                        aria-label="Insert paragraph below"
                        onClick={() => addBlockAfter(index, "paragraph")}
                      >
                        +
                      </button>
                      <button
                        type="button"
                        className="ed-ctrl-btn ed-ctrl-danger"
                        title="Remove section"
                        aria-label="Remove section"
                        onClick={() => removeBlock(block.block_id)}
                        disabled={displayedBlocks.length <= 1}
                      >
                        &times;
                      </button>
                    </div>
                  )}

                  {inspectingRevision || !canEdit ? (
                    <div
                      className={`ed-flow-readonly ed-flow-${block.kind}${
                        level ? ` ed-flow-h${level}` : ""
                      }`}
                    >
                      {block.kind === "bullet_item" && (
                        <span className="ed-list-marker" aria-hidden="true">&bull;</span>
                      )}
                      {block.kind === "numbered_item" && (
                        <span className="ed-list-marker" aria-hidden="true">{listNumber}.</span>
                      )}
                      <span>
                        {block.runs && block.runs.length > 0
                          ? block.runs.map((run, rIdx) => {
                              if (run.bold && run.italic) {
                                return (
                                  <strong key={rIdx}>
                                    <em>{run.text}</em>
                                  </strong>
                                );
                              }
                              if (run.bold) return <strong key={rIdx}>{run.text}</strong>;
                              if (run.italic) return <em key={rIdx}>{run.text}</em>;
                              return <span key={rIdx}>{run.text}</span>;
                            })
                          : block.text || <em className="muted-sm">(empty)</em>}
                      </span>
                    </div>
                  ) : (
                    <div className="ed-flow-edit-row">
                      {block.kind === "bullet_item" && (
                        <span className="ed-list-marker" aria-hidden="true">&bull;</span>
                      )}
                      {block.kind === "numbered_item" && (
                        <span className="ed-list-marker" aria-hidden="true">{listNumber}.</span>
                      )}
                      <textarea
                        className={`ed-flow-input ed-flow-${block.kind}${
                          level ? ` ed-flow-h${level}` : ""
                        }`}
                        value={block.text}
                        onFocus={() => setFocusedBlockId(block.block_id)}
                        onBlur={() =>
                          setFocusedBlockId((prev) => (prev === block.block_id ? null : prev))
                        }
                        onChange={(e) => updateBlockText(block.block_id, e.target.value)}
                        rows={
                          block.kind === "heading"
                            ? 1
                            : Math.max(1, Math.ceil(block.text.length / 78))
                        }
                        aria-label={`${blockKindLabel(block.kind)} ${index + 1}`}
                        placeholder={
                          block.kind === "heading"
                            ? "Section heading…"
                            : "Start writing…"
                        }
                      />
                    </div>
                  )}
                </div>
              );
            })}

            {canEdit && !inspectingRevision && (
              <div className="ed-paper-footer">
                <button
                  type="button"
                  className="ed-add-end-btn"
                  onClick={() => addBlockAfter(displayedBlocks.length - 1, "paragraph")}
                >
                  + Add paragraph
                </button>
                <button
                  type="button"
                  className="ed-add-end-btn"
                  onClick={() => addBlockAfter(displayedBlocks.length - 1, "heading")}
                >
                  + Add heading
                </button>
              </div>
            )}
          </article>
          )}
        </div>

        <aside ref={sidePanelRef} className="panel editor-sidebar ed-inspector">
          <div className="sidebar-tabs" role="tablist">
            <button
              type="button"
              role="tab"
              aria-selected={activeTab === "history"}
              className={`sidebar-tab ${activeTab === "history" ? "active" : ""}`}
              onClick={() => selectPanelTab("history")}
            >
              History ({revisions.length})
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={activeTab === "comments"}
              className={`sidebar-tab ${activeTab === "comments" ? "active" : ""}`}
              onClick={() => selectPanelTab("comments")}
            >
              Comments ({comments.length})
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={activeTab === "references"}
              className={`sidebar-tab ${activeTab === "references" ? "active" : ""}`}
              onClick={() => selectPanelTab("references")}
            >
              Refs ({references.length})
            </button>
          </div>

          {activeTab === "history" && (
            <div className="sidebar-content">
              {revisions.map((rev) => (
                <div
                  key={rev.id}
                  className={`sidebar-card ${inspectingRevision?.id === rev.id ? "selected" : ""}`}
                >
                  <div className="workspace-header">
                    <strong>Rev {rev.revision_number}</strong>
                    {rev.is_current && <span className="badge badge-saved">current</span>}
                  </div>
                  <div className="muted-sm">
                    {rev.change_summary || "No summary"}
                  </div>
                  <div className="muted-sm">
                    {rev.author_name ?? "Unknown"} &middot;{" "}
                    {new Date(rev.created_at).toLocaleString()}
                  </div>
                  <div className="muted-sm">
                    SHA-256: <code>{rev.content_sha256.slice(0, 12)}</code>
                  </div>
                  <button
                    type="button"
                    className="btn btn-secondary btn-sm"
                    style={{ marginTop: "0.4rem" }}
                    disabled={loadingRevisionId === rev.id}
                    onClick={() => handleInspectRevision(rev.id)}
                  >
                    {loadingRevisionId === rev.id ? "Loading..." : "Inspect"}
                  </button>
                </div>
              ))}
            </div>
          )}

          {activeTab === "comments" && (
            <div className="sidebar-content">
              {canComment && (
                <form onSubmit={handleAddComment} className="sidebar-form">
                  <select
                    value={commentBlockId}
                    onChange={(e) => setCommentBlockId(e.target.value)}
                    className="move-select"
                    aria-label="Anchor comment to section"
                  >
                    <option value="">Whole document</option>
                    {displayedBlocks.map((b, idx) => (
                      <option key={b.block_id} value={b.block_id}>
                        {getBlockDisplayLabel(b, idx, { listNumber: listNumbers.get(b.block_id) })}
                      </option>
                    ))}
                  </select>
                  <textarea
                    rows={3}
                    value={commentBody}
                    onChange={(e) => setCommentBody(e.target.value)}
                    placeholder="Add a comment (encrypted at rest)..."
                    className="sidebar-textarea"
                  />
                  <button
                    type="submit"
                    className="btn btn-secondary btn-sm"
                    disabled={commentBusy || !commentBody.trim()}
                  >
                    {commentBusy ? "Posting..." : "Post comment"}
                  </button>
                </form>
              )}

              {comments.length === 0 ? (
                <p className="muted-sm">No comments yet.</p>
              ) : (
                comments.map((c) => {
                  const anchorLabel = getBlockAnchorLabel(c.block_id, displayedBlocks, listNumbers);
                  return (
                    <div key={c.id} className="sidebar-card">
                      <div className="workspace-header">
                        <strong>{c.author_name ?? "Unknown"}</strong>
                        <span className="badge">{c.status}</span>
                      </div>
                      <div className="muted-sm">
                        Rev {c.revision_number ?? "?"}
                        {anchorLabel ? ` · ${anchorLabel}` : ""}
                        {!c.anchor_present_in_current && (
                          <>
                            {" "}
                            <span className="badge badge-conflict">anchor removed</span>
                          </>
                        )}
                      </div>
                      <p style={{ margin: "0.4rem 0", fontSize: "0.875rem" }}>{c.body}</p>
                      {canComment && (
                        <button
                          type="button"
                          className="btn btn-secondary btn-sm"
                          onClick={() => handleToggleComment(c)}
                        >
                          {c.status === "open" ? "Resolve" : "Reopen"}
                        </button>
                      )}
                    </div>
                  );
                })
              )}
            </div>
          )}

          {activeTab === "references" && (
            <div className="sidebar-content">
              {canEdit && (
                <form onSubmit={handleAddReference} className="sidebar-form">
                  <select
                    value={refSourceDocId}
                    onChange={(e) => setRefSourceDocId(e.target.value)}
                    className="move-select"
                    aria-label="Source document"
                  >
                    <option value="">Select source file...</option>
                    {matterSourceDocs.map((s) => (
                      <option key={s.id} value={s.id}>
                        {s.display_name} ({s.detected_file_type})
                      </option>
                    ))}
                  </select>
                  <select
                    value={refBlockId}
                    onChange={(e) => setRefBlockId(e.target.value)}
                    className="move-select"
                    aria-label="Target section"
                  >
                    <option value="">Whole document</option>
                    {displayedBlocks.map((b, idx) => (
                      <option key={b.block_id} value={b.block_id}>
                        {getBlockDisplayLabel(b, idx, { listNumber: listNumbers.get(b.block_id) })}
                      </option>
                    ))}
                  </select>
                  <input
                    type="text"
                    value={refLocation}
                    onChange={(e) => setRefLocation(e.target.value)}
                    placeholder="Location (e.g. Clause 1, Page 2)"
                    className="editor-summary-input"
                    style={{ width: "100%" }}
                  />
                  <input
                    type="text"
                    value={refNote}
                    onChange={(e) => setRefNote(e.target.value)}
                    placeholder="Optional note (encrypted)"
                    className="editor-summary-input"
                    style={{ width: "100%" }}
                  />
                  <button
                    type="submit"
                    className="btn btn-secondary btn-sm"
                    disabled={refBusy || !refSourceDocId}
                  >
                    {refBusy ? "Linking..." : "Link reference"}
                  </button>
                </form>
              )}

              {references.length === 0 ? (
                <p className="muted-sm">No linked source references yet.</p>
              ) : (
                references.map((r) => {
                  const anchorLabel = getBlockAnchorLabel(r.block_id, displayedBlocks, listNumbers);
                  return (
                    <div key={r.id} className="sidebar-card">
                      <strong>{r.source_display_name}</strong>
                      <div className="muted-sm">
                        {r.source_location || "Source file"}
                        {anchorLabel ? ` · ${anchorLabel}` : ""}
                        {r.revision_number != null ? ` · Rev ${r.revision_number}` : ""}
                      </div>
                      {r.note && (
                        <p style={{ margin: "0.35rem 0", fontSize: "0.85rem" }}>{r.note}</p>
                      )}
                      <div className="row-actions" style={{ marginTop: "0.4rem" }}>
                        <button
                          type="button"
                          className="btn btn-secondary btn-sm"
                          onClick={() =>
                            setPreviewTarget({
                              id: r.source_document_id,
                              display_name: r.source_display_name,
                              detected_file_type: r.source_file_type,
                            })
                          }
                        >
                          Preview source
                        </button>
                        {canEdit && (
                          <button
                            type="button"
                            className="btn btn-secondary btn-sm"
                            onClick={() => handleDeleteReference(r.id)}
                          >
                            Remove
                          </button>
                        )}
                      </div>
                    </div>
                  );
                })
              )}
            </div>
          )}
        </aside>
      </div>

      {/* Contextual Slide-Over Drawer for Workflows & AI Assistant */}
      {openDrawer && (
        <div
          className="ed-drawer-backdrop"
          role="presentation"
          onClick={(e) => {
            if (e.target === e.currentTarget) setOpenDrawer(null);
          }}
        >
          <div
            className="ed-drawer"
            role="dialog"
            aria-modal="true"
            aria-label={
              openDrawer === "workflows"
                ? "Branches, reviews, and three-way merge"
                : "AI Legal Document Assistant"
            }
          >
            <div className="ed-drawer-header">
              <div>
                <h2 className="ed-drawer-title">
                  {openDrawer === "workflows"
                    ? "Branches, Reviews & Merge"
                    : "AI Legal Document Assistant"}
                </h2>
                <p className="ed-drawer-subtitle">
                  {openDrawer === "workflows"
                    ? "Isolate drafts, submit for partner review, and resolve three-way merges."
                    : "Local deterministic engine — zero external calls; human acceptance required."}
                </p>
              </div>
              <button
                type="button"
                className="btn btn-subtle btn-sm"
                aria-label="Close drawer"
                onClick={() => setOpenDrawer(null)}
              >
                Close
              </button>
            </div>

            <div className="ed-drawer-body">
              {openDrawer === "workflows" && (
                <BranchReviewMergePanel
                  embedded
                  editableDocId={editableDocId}
                  branches={branches}
                  activeBranchId={activeBranchId}
                  allRevisions={revisions}
                  canBranch={Boolean(doc.permissions.can_branch)}
                  canRequestReview={Boolean(doc.permissions.can_request_review)}
                  canComment={canComment}
                  canApprove={Boolean(doc.permissions.can_approve)}
                  canMerge={Boolean(doc.permissions.can_merge)}
                  onSelectBranch={handleSelectBranch}
                  onRefreshAll={loadAll}
                  refreshTick={reviewRefreshTick}
                />
              )}

              {openDrawer === "ai" && (
                <AIAssistantPanel
                  embedded
                  matterId={matterId}
                  editableDocId={editableDocId}
                  activeBranchId={activeBranchId}
                  currentRevisionId={baseRevisionId}
                  blocks={blocks}
                  sourceDocs={matterSourceDocs}
                  canEdit={canEdit}
                  onRefreshAll={loadAll}
                />
              )}
            </div>
          </div>
        </div>
      )}

      {previewTarget && (
        <DocumentPreviewModal
          target={previewTarget}
          onClose={() => setPreviewTarget(null)}
        />
      )}
    </div>
  );
}
