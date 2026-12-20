"use client";

import Link from "next/link";
import { FormEvent, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ApiError, api } from "@/lib/api";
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
import { AIAssistantPanel } from "./AIAssistantPanel";
import { BranchReviewMergePanel } from "./BranchReviewMergePanel";
import { DocumentPreviewModal } from "./DocumentPreviewModal";

type SaveState = "loading" | "saved" | "unsaved" | "saving" | "offline" | "conflict" | "error";

interface StructuredDocumentEditorProps {
  matterId: string;
  editableDocId: string;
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

function blockKindLabel(kind: EditorBlockKind): string {
  switch (kind) {
    case "heading":
      return "Heading";
    case "bullet_item":
      return "Bullet item";
    case "numbered_item":
      return "Numbered item";
    default:
      return "Paragraph";
  }
}

export function StructuredDocumentEditor({
  matterId,
  editableDocId,
}: StructuredDocumentEditorProps) {
  const [doc, setDoc] = useState<EditableDocumentDetail | null>(null);
  const [branches, setBranches] = useState<BranchSummary[]>([]);
  const [activeBranchId, setActiveBranchId] = useState<string | null>(null);
  const [revisions, setRevisions] = useState<RevisionSummaryItem[]>([]);
  const [comments, setComments] = useState<CommentItem[]>([]);
  const [references, setReferences] = useState<ReferenceItem[]>([]);
  const [matterSourceDocs, setMatterSourceDocs] = useState<DocumentItem[]>([]);

  const [blocks, setBlocks] = useState<EditorBlock[]>([]);
  const [baseRevisionId, setBaseRevisionId] = useState<string | null>(null);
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

  // Side panel tab: history | comments | references
  const [activeTab, setActiveTab] = useState<"history" | "comments" | "references">("history");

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

  const isDirty =
    saveState === "unsaved" ||
    saveState === "conflict" ||
    saveState === "error" ||
    saveState === "offline";
  const canEdit = Boolean(doc?.permissions.can_edit) && !revokedAccess;
  const canComment = Boolean(doc?.permissions.can_comment) && !revokedAccess;

  // Refs for reading current editor state inside realtime callbacks without tearing down WS.
  const isDirtyRef = useRef(isDirty);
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
            setBlocks(cloneBlocks(branchDetail.head_revision.content.blocks));
            setBaseRevisionId(branchDetail.head_revision.id);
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
        setBlocks(cloneBlocks(detail.current_revision.content.blocks));
        setBaseRevisionId(detail.current_revision.id);
      } else {
        setBlocks([]);
        setBaseRevisionId(null);
      }
      setInspectingRevision(null);
      pendingIdempotencyKeyRef.current = null;
      setSaveState("saved");
    } catch (err) {
      setLoadError(err instanceof ApiError ? err.message : "Failed to load document editor.");
      setSaveState("error");
    }
  }, [editableDocId, matterId]);

  const handleSelectBranch = useCallback(
    async (branchId: string) => {
      if (
        isDirty &&
        !window.confirm("You have unsaved changes on the current branch. Switch branch anyway?")
      ) {
        return;
      }
      setSaveState("loading");
      setStatusMessage(null);
      setConflictInfo(null);
      try {
        const [branchDetail, branchRevs, latestBranches] = await Promise.all([
          api.getBranch(editableDocId, branchId),
          api.listBranchRevisions(editableDocId, branchId),
          api.listBranches(editableDocId),
        ]);
        setBranches(latestBranches);
        setActiveBranchId(branchDetail.id);
        setRevisions(branchRevs);
        setBlocks(cloneBlocks(branchDetail.head_revision.content.blocks));
        setBaseRevisionId(branchDetail.head_revision.id);
        setInspectingRevision(null);
        pendingIdempotencyKeyRef.current = null;
        setSaveState("saved");
      } catch (err) {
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

  function updateBlockText(blockId: string, nextText: string) {
    setBlocks((prev) =>
      prev.map((b) => (b.block_id === blockId ? { ...b, text: nextText, runs: undefined } : b)),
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
    if (!canEdit || !baseRevisionId || blocks.length === 0 || revokedAccess) return;
    if (!pendingIdempotencyKeyRef.current) {
      pendingIdempotencyKeyRef.current = generateIdempotencyKey();
    }
    const idemKey = pendingIdempotencyKeyRef.current;
    const activeBranch = branches.find((b) => b.id === activeBranchId) ?? null;

    // Stage in strictly in-memory buffer for safe offline/lost-reply retry.
    const staged = saveBufferRef.current.stage({
      editableDocId,
      branchId: activeBranch && !activeBranch.is_default ? activeBranch.id : null,
      baseRevisionId,
      blocks,
      changeSummary: changeSummary.trim() || (activeBranch && !activeBranch.is_default ? "Updated branch draft" : "Updated draft"),
      idempotencyKey: idemKey,
    });

    if (typeof navigator !== "undefined" && !navigator.onLine) {
      setSaveState("offline");
      setStatusMessage(
        "You are offline. Your unsaved edits are buffered safely in memory and will retry automatically when reconnected.",
      );
      return;
    }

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
      setChangeSummary("");
      setInspectingRevision(null);
      setSaveState("saved");
      setStatusMessage(
        result.replayed
          ? `Retry matched already-saved Revision ${result.revision.revision_number} (no duplicate created).`
          : `Saved as immutable Revision ${result.revision.revision_number}.`,
      );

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
      if (err instanceof ApiError && (err.status === 401 || err.status === 403 || err.status === 404)) {
        saveBufferRef.current.clear();
        pendingIdempotencyKeyRef.current = null;
        setRevokedAccess(true);
        setRevokedMessage(
          err.status === 401
            ? "Your session ended while saving. Your unsaved edits remain visible on screen only."
            : "Your access was revoked. Your offline edits could not be saved.",
        );
        setSaveState("error");
        return;
      }
      if (err instanceof ApiError && err.status === 409 && err.code === "revision_conflict") {
        saveBufferRef.current.clear();
        setSaveState("conflict");
        setConflictInfo(err.conflict ?? null);
        setStatusMessage(
          "Conflict detected: another user saved a newer revision. Your unsaved edits remain preserved in memory below.",
        );
        return;
      }
      if (!(err instanceof ApiError) || (typeof navigator !== "undefined" && !navigator.onLine)) {
        setSaveState("offline");
        setStatusMessage(
          "Network unavailable while saving. Your edits remain buffered in memory with the same idempotency key and will retry safely when reconnected.",
        );
        return;
      }
      setSaveState("error");
      setStatusMessage(
        `${err.message} Your unsaved changes are still in the editor — you can safely retry.`,
      );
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

  async function handleAddComment(e: FormEvent) {
    e.preventDefault();
    if (!canComment || !commentBody.trim() || !doc?.current_revision_id) return;
    setCommentBusy(true);
    setStatusMessage(null);
    try {
      const targetRevId = inspectingRevision ? inspectingRevision.id : doc.current_revision_id;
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
    if (!canEdit || !refSourceDocId || !doc?.current_revision_id) return;
    setRefBusy(true);
    setStatusMessage(null);
    try {
      await api.createReference(editableDocId, {
        revision_id: inspectingRevision ? inspectingRevision.id : doc.current_revision_id,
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

  function handleBackClick(e: React.MouseEvent<HTMLAnchorElement>) {
    if (
      isDirty &&
      !window.confirm("You have unsaved changes. Leave the editor and discard them?")
    ) {
      e.preventDefault();
    }
  }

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

  return (
    <div className="editor-shell">
      <div className="panel editor-topbar">
        <div>
          <Link
            href={`/matters/${encodeURIComponent(matterId)}`}
            onClick={handleBackClick}
            className="back-link"
            style={{ marginBottom: "0.35rem" }}
          >
            &larr; Back to matter workspace
          </Link>
          <h1 className="page-title" style={{ marginBottom: "0.2rem" }}>
            {doc.title}
          </h1>
          <div className="muted-sm">
            Active branch: <strong>{activeBranch ? activeBranch.name : "main"}</strong>
            {activeBranch && <> (rev #{activeBranch.head_revision_number})</>}
            {" "}&middot; Current doc revision: <strong>Rev {doc.current_revision_number}</strong>
            {doc.source_display_name && (
              <>
                {" "}
                &middot; Origin file (unchanged): <strong>{doc.source_display_name}</strong>
                {doc.source_revision != null ? ` v${doc.source_revision}` : ""}
              </>
            )}
            {!canEdit && <> &middot; Read-only role</>}
          </div>
        </div>

        <div className="editor-save-controls">
          <span
            className={connectionBadge.cls}
            role="status"
            aria-live="polite"
            aria-label={`Realtime connection status: ${connectionBadge.label}`}
          >
            {connectionBadge.label}
          </span>
          <span className={stateBadge.cls} role="status" aria-live="polite">
            {stateBadge.label}
          </span>
          {canEdit && !inspectingRevision && (
            <>
              <input
                type="text"
                value={changeSummary}
                onChange={(e) => setChangeSummary(e.target.value)}
                placeholder="Change summary (non-sensitive)"
                aria-label="Change summary"
                className="editor-summary-input"
              />
              <button
                type="button"
                className="btn btn-primary"
                style={{ width: "auto" }}
                onClick={() => void handleSave()}
                disabled={saveState === "saving" || !isDirty}
              >
                {saveState === "saving"
                  ? "Saving..."
                  : saveState === "error" || saveState === "offline"
                    ? "Retry save"
                    : "Save revision"}
              </button>
            </>
          )}
          {inspectingRevision && (
            <button
              type="button"
              className="btn btn-secondary btn-sm"
              onClick={() => setInspectingRevision(null)}
            >
              Return to current draft
            </button>
          )}
        </div>
      </div>

      {realtime.participants.length > 0 && !revokedAccess && (
        <div
          className="panel"
          style={{ padding: "0.6rem 1rem", display: "flex", alignItems: "center", gap: "0.5rem", flexWrap: "wrap" }}
          aria-label="Active collaborators"
        >
          <span className="muted-sm" style={{ fontWeight: 600 }}>
            Collaborators ({realtime.participants.length}):
          </span>
          {realtime.participants.map((p) => {
            const branchName = branches.find((b) => b.id === p.branch_id)?.name;
            const roleLabel = p.role.replace("_", " ");
            return (
              <span
                key={p.connection_id}
                className={`badge ${p.state === "editing" ? "badge-staged" : ""}`}
                title={`${p.full_name} (${roleLabel}) — ${p.state}${p.focused_block_id ? ` block ${p.focused_block_id}` : ""}`}
              >
                {p.full_name} ({roleLabel}) &middot; {p.state}
                {branchName ? ` on ${branchName}` : ""}
                {p.state === "editing" && p.focused_block_id ? ` (${p.focused_block_id})` : ""}
              </span>
            );
          })}
        </div>
      )}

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

      <BranchReviewMergePanel
        editableDocId={editableDocId}
        branches={branches}
        activeBranchId={activeBranchId}
        allRevisions={revisions}
        canBranch={Boolean(doc.permissions.can_branch)}
        canRequestReview={Boolean(doc.permissions.can_request_review)}
        canComment={canComment}
        canApprove={Boolean(doc.permissions.can_approve)}
        canMerge={Boolean(doc.permissions.can_merge)}
        onSelectBranch={(bid) => void handleSelectBranch(bid)}
        onRefreshAll={loadAll}
        refreshTick={reviewRefreshTick}
      />

      <AIAssistantPanel
        matterId={matterId}
        editableDocId={editableDocId}
        activeBranchId={activeBranchId}
        currentRevisionId={baseRevisionId}
        blocks={blocks}
        sourceDocs={matterSourceDocs}
        canEdit={canEdit}
        onRefreshAll={loadAll}
      />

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
        <div className="panel" style={{ background: "#f8fafc", borderColor: "#cbd5e1" }}>
          <div className="workspace-header">
            <div>
              <strong>
                Inspecting immutable Revision {inspectingRevision.revision_number}
              </strong>{" "}
              <span className="badge">
                {inspectingRevision.is_current ? "current" : "read-only snapshot"}
              </span>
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

      <div className="editor-layout">
        <div className="panel editor-canvas">
          {displayedBlocks.map((block, index) => (
            <div key={block.block_id} className="editor-block">
              <div className="editor-block-toolbar">
                <span className="muted-sm">
                  <code>{block.block_id}</code> &middot; {blockKindLabel(block.kind)}
                </span>

                {canEdit && !inspectingRevision && (
                  <div className="row-actions">
                    <select
                      aria-label={`Block type for ${block.block_id}`}
                      value={block.kind}
                      onChange={(e) =>
                        updateBlockKind(block.block_id, e.target.value as EditorBlockKind)
                      }
                      className="move-select"
                    >
                      <option value="heading">Heading</option>
                      <option value="paragraph">Paragraph</option>
                      <option value="bullet_item">Bullet item</option>
                      <option value="numbered_item">Numbered item</option>
                    </select>
                    {block.kind === "heading" && (
                      <select
                        aria-label={`Heading level for ${block.block_id}`}
                        value={block.level ?? 2}
                        onChange={(e) => updateBlockLevel(block.block_id, Number(e.target.value))}
                        className="move-select"
                      >
                        <option value={1}>H1</option>
                        <option value={2}>H2</option>
                        <option value={3}>H3</option>
                      </select>
                    )}
                    <button
                      type="button"
                      className="btn btn-secondary btn-sm"
                      onClick={() => moveBlock(index, -1)}
                      disabled={index === 0}
                    >
                      Up
                    </button>
                    <button
                      type="button"
                      className="btn btn-secondary btn-sm"
                      onClick={() => moveBlock(index, 1)}
                      disabled={index === displayedBlocks.length - 1}
                    >
                      Down
                    </button>
                    <button
                      type="button"
                      className="btn btn-secondary btn-sm"
                      onClick={() => addBlockAfter(index, "paragraph")}
                    >
                      + Block
                    </button>
                    <button
                      type="button"
                      className="btn btn-secondary btn-sm"
                      onClick={() => removeBlock(block.block_id)}
                      disabled={displayedBlocks.length <= 1}
                    >
                      Remove
                    </button>
                  </div>
                )}
              </div>

              {inspectingRevision || !canEdit ? (
                <div className={`block-readonly block-${block.kind}`}>
                  {block.kind === "bullet_item" && <span className="list-marker">&bull;</span>}
                  {block.kind === "numbered_item" && (
                    <span className="list-marker">{index + 1}.</span>
                  )}
                  <span>{block.text || <em className="muted-sm">(empty)</em>}</span>
                </div>
              ) : (
                <textarea
                  className={`block-input block-input-${block.kind}`}
                  value={block.text}
                  onFocus={() => setFocusedBlockId(block.block_id)}
                  onBlur={() =>
                    setFocusedBlockId((prev) => (prev === block.block_id ? null : prev))
                  }
                  onChange={(e) => updateBlockText(block.block_id, e.target.value)}
                  rows={block.kind === "heading" ? 1 : Math.max(2, Math.ceil(block.text.length / 90))}
                  placeholder={`Enter ${blockKindLabel(block.kind).toLowerCase()} text...`}
                />
              )}
            </div>
          ))}
        </div>

        <aside className="panel editor-sidebar">
          <div className="sidebar-tabs" role="tablist">
            <button
              type="button"
              role="tab"
              aria-selected={activeTab === "history"}
              className={`sidebar-tab ${activeTab === "history" ? "active" : ""}`}
              onClick={() => setActiveTab("history")}
            >
              History ({revisions.length})
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={activeTab === "comments"}
              className={`sidebar-tab ${activeTab === "comments" ? "active" : ""}`}
              onClick={() => setActiveTab("comments")}
            >
              Comments ({comments.length})
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={activeTab === "references"}
              className={`sidebar-tab ${activeTab === "references" ? "active" : ""}`}
              onClick={() => setActiveTab("references")}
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
                    aria-label="Anchor comment to block"
                  >
                    <option value="">Whole document</option>
                    {displayedBlocks.map((b) => (
                      <option key={b.block_id} value={b.block_id}>
                        {b.block_id} ({blockKindLabel(b.kind)})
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
                comments.map((c) => (
                  <div key={c.id} className="sidebar-card">
                    <div className="workspace-header">
                      <strong>{c.author_name ?? "Unknown"}</strong>
                      <span className="badge">{c.status}</span>
                    </div>
                    <div className="muted-sm">
                      Rev {c.revision_number ?? "?"}
                      {c.block_id ? ` · ${c.block_id}` : ""}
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
                ))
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
                    aria-label="Target block"
                  >
                    <option value="">Whole document</option>
                    {displayedBlocks.map((b) => (
                      <option key={b.block_id} value={b.block_id}>
                        {b.block_id} ({blockKindLabel(b.kind)})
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
                references.map((r) => (
                  <div key={r.id} className="sidebar-card">
                    <strong>{r.source_display_name}</strong>
                    <div className="muted-sm">
                      {r.source_location || "Source file"}
                      {r.block_id ? ` · linked to ${r.block_id}` : ""}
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
                ))
              )}
            </div>
          )}
        </aside>
      </div>

      {previewTarget && (
        <DocumentPreviewModal
          target={previewTarget}
          onClose={() => setPreviewTarget(null)}
        />
      )}
    </div>
  );
}
