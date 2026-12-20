"use client";

import { FormEvent, useCallback, useEffect, useState } from "react";
import { ApiError, api } from "@/lib/api";
import {
  arePreviewRevisionsCurrent,
  buildConflictResolutionPayload,
  buildMergePreviewFingerprint,
  findMatchingReviewForMerge,
  isResolvedHashCurrent,
  type ConflictResolutionDraftMap,
} from "@/lib/mergeApproval";
import type {
  BranchSummary,
  MergePreviewResponse,
  MergeRecordItem,
  ResolutionChoice,
  ReviewRequestDetail,
  ReviewRequestItem,
  RevisionSummaryItem,
} from "@/lib/types";

interface BranchReviewMergePanelProps {
  editableDocId: string;
  branches: BranchSummary[];
  activeBranchId: string | null;
  allRevisions: RevisionSummaryItem[];
  canBranch: boolean;
  canRequestReview: boolean;
  canComment: boolean;
  canApprove: boolean;
  canMerge: boolean;
  onSelectBranch: (branchId: string) => void;
  onRefreshAll: () => Promise<void>;
  refreshTick?: number;
}

function makeIdemKey(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }
  return `m4_${Date.now()}_${Math.random().toString(16).slice(2)}`;
}

function statusBadgeClass(status: string): string {
  switch (status) {
    case "approved":
      return "bg-emerald-50 text-emerald-700 border-emerald-200";
    case "submitted_for_review":
      return "bg-amber-50 text-amber-800 border-amber-200";
    case "changes_requested":
      return "bg-rose-50 text-rose-700 border-rose-200";
    case "merged":
      return "bg-indigo-50 text-indigo-700 border-indigo-200";
    case "superseded":
      return "bg-slate-100 text-slate-600 border-slate-300";
    default:
      return "bg-slate-50 text-slate-700 border-slate-200";
  }
}

export function BranchReviewMergePanel({
  editableDocId,
  branches,
  activeBranchId,
  allRevisions,
  canBranch,
  canRequestReview,
  canComment,
  canApprove,
  canMerge,
  onSelectBranch,
  onRefreshAll,
  refreshTick = 0,
}: BranchReviewMergePanelProps) {
  const [section, setSection] = useState<"branches" | "reviews" | "merge">("branches");
  const [banner, setBanner] = useState<{ kind: "ok" | "err"; text: string } | null>(null);

  // Branch creation form
  const [newBranchName, setNewBranchName] = useState("");
  const [newBranchBaseRev, setNewBranchBaseRev] = useState("");
  const [creatingBranch, setCreatingBranch] = useState(false);

  // Reviews state
  const [reviews, setReviews] = useState<ReviewRequestItem[]>([]);
  const [selectedReviewId, setSelectedReviewId] = useState<string | null>(null);
  const [reviewDetail, setReviewDetail] = useState<ReviewRequestDetail | null>(null);
  const [reviewSourceId, setReviewSourceId] = useState("");
  const [reviewTargetId, setReviewTargetId] = useState("");
  const [reviewSummary, setReviewSummary] = useState("");
  const [reviewBusy, setReviewBusy] = useState(false);
  const [reviewCommentBody, setReviewCommentBody] = useState("");
  const [decisionNote, setDecisionNote] = useState("");
  const [decisionResolvedHash, setDecisionResolvedHash] = useState("");
  const [decisionResolvedHashReviewId, setDecisionResolvedHashReviewId] = useState<string | null>(
    null,
  );

  // Merge state
  const [mergeSourceId, setMergeSourceId] = useState("");
  const [mergeTargetId, setMergeTargetId] = useState("");
  const [mergePreview, setMergePreview] = useState<MergePreviewResponse | null>(null);
  const [mergeBusy, setMergeBusy] = useState(false);
  const [merges, setMerges] = useState<MergeRecordItem[]>([]);
  const [resolutions, setResolutions] = useState<ConflictResolutionDraftMap>({});
  const [resolvedHash, setResolvedHash] = useState<string | null>(null);
  const [resolvedHashFingerprint, setResolvedHashFingerprint] = useState<string | null>(null);
  const [copyFeedback, setCopyFeedback] = useState<"copied" | "error" | null>(null);

  const defaultBranch = branches.find((b) => b.is_default) ?? branches[0] ?? null;
  const nonDefaultActive = branches.filter((b) => !b.is_default && b.status === "active");

  useEffect(() => {
    if (!newBranchBaseRev && allRevisions.length > 0) {
      setNewBranchBaseRev(allRevisions[0].id);
    }
  }, [allRevisions, newBranchBaseRev]);

  useEffect(() => {
    if (!reviewTargetId && defaultBranch) setReviewTargetId(defaultBranch.id);
    if (!reviewSourceId && nonDefaultActive.length > 0) {
      setReviewSourceId(nonDefaultActive[0].id);
    }
    if (!mergeTargetId && defaultBranch) setMergeTargetId(defaultBranch.id);
    if (!mergeSourceId && nonDefaultActive.length > 0) {
      setMergeSourceId(nonDefaultActive[0].id);
    }
  }, [defaultBranch, nonDefaultActive, reviewSourceId, reviewTargetId, mergeSourceId, mergeTargetId]);

  const loadReviews = useCallback(async () => {
    try {
      const list = await api.listReviews(editableDocId);
      setReviews(list);
      if (selectedReviewId) {
        const detail = await api.getReview(selectedReviewId);
        setReviewDetail(detail);
      }
    } catch {
      // Ignore transient refresh errors here; user actions display explicit errors.
    }
  }, [editableDocId, selectedReviewId]);

  const loadMerges = useCallback(async () => {
    try {
      const list = await api.listMerges(editableDocId);
      setMerges(list);
    } catch {
      // Ignore transient refresh errors.
    }
  }, [editableDocId]);

  useEffect(() => {
    void loadReviews();
    void loadMerges();
  }, [loadReviews, loadMerges, refreshTick]);

  useEffect(() => {
    if (
      mergePreview &&
      (mergePreview.source_branch_id !== mergeSourceId ||
        mergePreview.target_branch_id !== mergeTargetId ||
        !arePreviewRevisionsCurrent(mergePreview, branches))
    ) {
      setMergePreview(null);
      setResolutions({});
      setResolvedHash(null);
      setResolvedHashFingerprint(null);
      setCopyFeedback(null);
    }
  }, [branches, mergePreview, mergeSourceId, mergeTargetId]);

  const clearResolvedHash = () => {
    setResolvedHash(null);
    setResolvedHashFingerprint(null);
    setCopyFeedback(null);
  };

  const handleOpenReview = async (
    reviewId: string,
    opts?: { preserveResolvedHash?: string },
  ) => {
    setSelectedReviewId(reviewId);
    if (opts?.preserveResolvedHash !== undefined) {
      setDecisionResolvedHash(opts.preserveResolvedHash);
      setDecisionResolvedHashReviewId(reviewId);
    } else if (decisionResolvedHashReviewId !== reviewId) {
      setDecisionResolvedHash("");
      setDecisionResolvedHashReviewId(null);
    }
    setBanner(null);
    try {
      const detail = await api.getReview(reviewId);
      setReviewDetail(detail);
    } catch (err) {
      setBanner({
        kind: "err",
        text: err instanceof ApiError ? err.message : "Failed to load review details.",
      });
    }
  };

  const handleCreateBranch = async (e: FormEvent) => {
    e.preventDefault();
    if (!newBranchName.trim() || !newBranchBaseRev) return;
    setCreatingBranch(true);
    setBanner(null);
    try {
      const created = await api.createBranch(editableDocId, {
        name: newBranchName.trim(),
        base_revision_id: newBranchBaseRev,
      });
      setNewBranchName("");
      await onRefreshAll();
      onSelectBranch(created.id);
      setBanner({
        kind: "ok",
        text: `Created branch '${created.name}' from rev #${created.base_revision_number ?? "?"}.`,
      });
    } catch (err) {
      setBanner({
        kind: "err",
        text: err instanceof ApiError ? err.message : "Unable to create branch.",
      });
    } finally {
      setCreatingBranch(false);
    }
  };

  const handleCreateReview = async (submitImmediately: boolean) => {
    if (!reviewSourceId || !reviewTargetId) return;
    setReviewBusy(true);
    setBanner(null);
    try {
      const created = await api.createReview(editableDocId, {
        source_branch_id: reviewSourceId,
        target_branch_id: reviewTargetId,
        summary: reviewSummary.trim() || "Review request",
        submit_immediately: submitImmediately,
        idempotency_key: makeIdemKey(),
      });
      setReviewSummary("");
      await loadReviews();
      await handleOpenReview(created.id);
      setBanner({
        kind: "ok",
        text: submitImmediately
          ? `Submitted review for revision #${created.source_revision_number ?? "?"}.`
          : `Created draft review for revision #${created.source_revision_number ?? "?"}.`,
      });
    } catch (err) {
      setBanner({
        kind: "err",
        text: err instanceof ApiError ? err.message : "Unable to create review request.",
      });
    } finally {
      setReviewBusy(false);
    }
  };

  const handleSubmitReview = async (reviewId: string) => {
    setReviewBusy(true);
    setBanner(null);
    try {
      const updated = await api.submitReview(reviewId);
      await loadReviews();
      setReviewDetail(await api.getReview(updated.id));
      setBanner({
        kind: "ok",
        text: `Review submitted for revision #${updated.source_revision_number ?? "?"}.`,
      });
    } catch (err) {
      setBanner({
        kind: "err",
        text: err instanceof ApiError ? err.message : "Unable to submit review.",
      });
    } finally {
      setReviewBusy(false);
    }
  };

  const handleAddReviewComment = async (e: FormEvent) => {
    e.preventDefault();
    if (!reviewDetail || !reviewCommentBody.trim()) return;
    setReviewBusy(true);
    setBanner(null);
    try {
      await api.addReviewComment(reviewDetail.id, reviewCommentBody.trim());
      setReviewCommentBody("");
      setReviewDetail(await api.getReview(reviewDetail.id));
      await loadReviews();
      setBanner({ kind: "ok", text: "Review comment saved." });
    } catch (err) {
      setBanner({
        kind: "err",
        text: err instanceof ApiError ? err.message : "Unable to post comment.",
      });
    } finally {
      setReviewBusy(false);
    }
  };

  const handleDecision = async (decision: "approved" | "changes_requested") => {
    if (!reviewDetail) return;
    setReviewBusy(true);
    setBanner(null);
    try {
      await api.decideReview(reviewDetail.id, {
        decision,
        note: decisionNote.trim(),
        expected_source_revision_id: reviewDetail.source_revision_id,
        expected_target_revision_id: reviewDetail.target_revision_id,
        expected_resolved_content_sha256: decisionResolvedHash.trim() || undefined,
        idempotency_key: makeIdemKey(),
      });
      setDecisionNote("");
      setDecisionResolvedHash("");
      setDecisionResolvedHashReviewId(null);
      setReviewDetail(await api.getReview(reviewDetail.id));
      await loadReviews();
      setBanner({
        kind: "ok",
        text:
          decision === "approved"
            ? `Approved exact source revision #${reviewDetail.source_revision_number ?? "?"}.`
            : "Changes requested on this review.",
      });
    } catch (err) {
      setBanner({
        kind: "err",
        text: err instanceof ApiError ? err.message : "Unable to record decision.",
      });
    } finally {
      setReviewBusy(false);
    }
  };

  const handlePreviewMerge = async () => {
    if (!mergeSourceId || !mergeTargetId) return;
    setMergeBusy(true);
    setBanner(null);
    clearResolvedHash();
    try {
      const preview = await api.getMergePreview(editableDocId, mergeSourceId, mergeTargetId);
      setMergePreview(preview);
      const initial: ConflictResolutionDraftMap = {};
      for (const c of preview.conflicts) {
        initial[c.conflict_id] = {
          choice: c.source_block ? "use_source" : "use_target",
          customText: c.source_block?.text ?? c.target_block?.text ?? c.base_block?.text ?? "",
          reason: "",
        };
      }
      setResolutions(initial);
      if (preview.status === "clean" && preview.merged_content_sha256) {
        setResolvedHash(preview.merged_content_sha256);
        setResolvedHashFingerprint(buildMergePreviewFingerprint(preview, initial));
      }
    } catch (err) {
      setMergePreview(null);
      setResolutions({});
      setBanner({
        kind: "err",
        text: err instanceof ApiError ? err.message : "Failed to compute merge preview.",
      });
    } finally {
      setMergeBusy(false);
    }
  };

  const handleComputeResolvedHash = async () => {
    if (!mergePreview || mergePreview.status !== "conflicts") return;
    setMergeBusy(true);
    setBanner(null);
    clearResolvedHash();
    try {
      const resolutionPayload = buildConflictResolutionPayload(mergePreview.conflicts, resolutions);
      const preview = await api.computeResolvedMergePreview(editableDocId, {
        source_branch_id: mergePreview.source_branch_id,
        target_branch_id: mergePreview.target_branch_id,
        resolutions: resolutionPayload,
      });
      setMergePreview(preview);
      if (preview.merged_content_sha256) {
        setResolvedHash(preview.merged_content_sha256);
        setResolvedHashFingerprint(buildMergePreviewFingerprint(preview, resolutions));
      }
    } catch (err) {
      setBanner({
        kind: "err",
        text: err instanceof ApiError ? err.message : "Failed to calculate resolved merge hash.",
      });
    } finally {
      setMergeBusy(false);
    }
  };

  const hashIsCurrent = isResolvedHashCurrent({
    preview: mergePreview,
    resolvedHash,
    resolvedHashFingerprint,
    mergeSourceId,
    mergeTargetId,
    resolutions,
    branches,
  });

  const displayedResolvedHash = hashIsCurrent ? resolvedHash : null;
  const matchingReviewForMerge = mergePreview
    ? findMatchingReviewForMerge(reviews, mergePreview)
    : null;

  const handleCopyResolvedHash = async () => {
    if (!displayedResolvedHash) return;
    try {
      await navigator.clipboard.writeText(displayedResolvedHash);
      setCopyFeedback("copied");
    } catch {
      setCopyFeedback("error");
      setBanner({
        kind: "err",
        text: "Clipboard access failed. Copy the displayed SHA-256 manually.",
      });
    }
  };

  const handlePopulateReviewHash = async () => {
    if (!mergePreview || !displayedResolvedHash) return;
    if (!matchingReviewForMerge) {
      setBanner({
        kind: "err",
        text: `No review request matches ${mergePreview.source_branch_name} rev #${mergePreview.source_revision_number} → ${mergePreview.target_branch_name} rev #${mergePreview.target_revision_number}. Create or submit a review for those exact revisions first.`,
      });
      return;
    }
    setSection("reviews");
    await handleOpenReview(matchingReviewForMerge.id, {
      preserveResolvedHash: displayedResolvedHash,
    });
    setBanner({
      kind: "ok",
      text: `Populated Resolved content SHA-256 for review ${matchingReviewForMerge.source_branch_name} rev #${matchingReviewForMerge.source_revision_number ?? "?"} → ${matchingReviewForMerge.target_branch_name} rev #${matchingReviewForMerge.target_revision_number ?? "?"}.`,
    });
  };

  const allConflictsResolved =
    mergePreview !== null &&
    (mergePreview.status === "clean" ||
      (mergePreview.status === "conflicts" &&
        mergePreview.conflicts.every((c) => Boolean(resolutions[c.conflict_id]?.choice))));

  const handleExecuteMerge = async () => {
    if (
      !mergePreview ||
      !mergePreview.common_ancestor_revision_id ||
      !mergePreview.eligible_review_request_id
    ) {
      return;
    }
    setMergeBusy(true);
    setBanner(null);
    try {
      const resolutionPayload = buildConflictResolutionPayload(mergePreview.conflicts, resolutions);
      const result = await api.executeMerge(editableDocId, {
        source_branch_id: mergePreview.source_branch_id,
        target_branch_id: mergePreview.target_branch_id,
        review_request_id: mergePreview.eligible_review_request_id,
        expected_source_revision_id: mergePreview.source_revision_id,
        expected_target_revision_id: mergePreview.target_revision_id,
        expected_common_ancestor_revision_id: mergePreview.common_ancestor_revision_id,
        resolutions: resolutionPayload,
        change_summary: `Merge '${mergePreview.source_branch_name}' into '${mergePreview.target_branch_name}'`,
        idempotency_key: makeIdemKey(),
      });
      setMergePreview(null);
      setResolutions({});
      clearResolvedHash();
      await Promise.all([onRefreshAll(), loadReviews(), loadMerges()]);
      onSelectBranch(result.merge_record.target_branch_id);
      setBanner({
        kind: "ok",
        text: `Merged into rev #${result.merged_revision.revision_number} (${result.merge_record.conflict_count} conflicts resolved).`,
      });
    } catch (err) {
      setBanner({
        kind: "err",
        text: err instanceof ApiError ? err.message : "Merge failed on backend.",
      });
    } finally {
      setMergeBusy(false);
    }
  };

  return (
    <section className="rounded-lg border border-slate-200 bg-white p-4 shadow-sm">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2 border-b border-slate-200 pb-2">
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() => setSection("branches")}
            className={`rounded px-3 py-1 text-xs font-medium ${
              section === "branches"
                ? "bg-slate-900 text-white"
                : "bg-slate-100 text-slate-700 hover:bg-slate-200"
            }`}
          >
            Branches ({branches.length})
          </button>
          <button
            type="button"
            onClick={() => setSection("reviews")}
            className={`rounded px-3 py-1 text-xs font-medium ${
              section === "reviews"
                ? "bg-slate-900 text-white"
                : "bg-slate-100 text-slate-700 hover:bg-slate-200"
            }`}
          >
            Reviews ({reviews.length})
          </button>
          <button
            type="button"
            onClick={() => setSection("merge")}
            className={`rounded px-3 py-1 text-xs font-medium ${
              section === "merge"
                ? "bg-slate-900 text-white"
                : "bg-slate-100 text-slate-700 hover:bg-slate-200"
            }`}
          >
            Three-Way Merge ({merges.length})
          </button>
        </div>
        <span className="text-[11px] text-slate-500">
          Backend-verified approvals &amp; AES-256-GCM encrypted records
        </span>
      </div>

      {banner && (
        <div
          className={`mb-3 rounded border px-3 py-2 text-xs ${
            banner.kind === "ok"
              ? "border-emerald-200 bg-emerald-50 text-emerald-800"
              : "border-rose-200 bg-rose-50 text-rose-800"
          }`}
        >
          {banner.text}
        </div>
      )}

      {/* BRANCHES */}
      {section === "branches" && (
        <div className="space-y-4">
          <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
            {branches.map((b) => {
              const isActive = b.id === activeBranchId;
              return (
                <button
                  key={b.id}
                  type="button"
                  onClick={() => onSelectBranch(b.id)}
                  className={`rounded border p-2.5 text-left transition ${
                    isActive
                      ? "border-slate-900 bg-slate-50 ring-1 ring-slate-900"
                      : "border-slate-200 hover:border-slate-400"
                  }`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="truncate font-mono text-xs font-semibold text-slate-900">
                      {b.name}
                    </span>
                    <span
                      className={`rounded border px-1.5 py-0.5 text-[10px] font-medium ${statusBadgeClass(b.status)}`}
                    >
                      {b.is_default ? "default" : b.status}
                    </span>
                  </div>
                  <div className="mt-1 space-y-0.5 text-[11px] text-slate-600">
                    <div>
                      Base: rev #{b.base_revision_number ?? "?"} · Head: rev #{b.head_revision_number}
                    </div>
                    <div className="truncate">By: {b.created_by_name ?? "System"}</div>
                  </div>
                </button>
              );
            })}
          </div>

          {canBranch && (
            <form
              onSubmit={handleCreateBranch}
              className="flex flex-wrap items-end gap-2 rounded border border-slate-200 bg-slate-50 p-3"
            >
              <div className="min-w-[160px] flex-1">
                <label className="mb-1 block text-[11px] font-medium text-slate-700">
                  New branch name
                </label>
                <input
                  type="text"
                  value={newBranchName}
                  onChange={(e) => setNewBranchName(e.target.value)}
                  placeholder="e.g. liability-cap-edit"
                  className="w-full rounded border border-slate-300 px-2.5 py-1.5 text-xs"
                  required
                />
              </div>
              <div className="min-w-[180px]">
                <label className="mb-1 block text-[11px] font-medium text-slate-700">
                  Base revision
                </label>
                <select
                  value={newBranchBaseRev}
                  onChange={(e) => setNewBranchBaseRev(e.target.value)}
                  className="w-full rounded border border-slate-300 bg-white px-2.5 py-1.5 text-xs"
                >
                  {allRevisions.map((r) => (
                    <option key={r.id} value={r.id}>
                      rev #{r.revision_number} — {r.change_summary || "Snapshot"}
                    </option>
                  ))}
                </select>
              </div>
              <button
                type="submit"
                disabled={creatingBranch || !newBranchName.trim()}
                className="rounded bg-slate-900 px-3 py-1.5 text-xs font-medium text-white hover:bg-slate-800 disabled:opacity-50"
              >
                {creatingBranch ? "Creating…" : "Create branch"}
              </button>
            </form>
          )}
        </div>
      )}

      {/* REVIEWS */}
      {section === "reviews" && (
        <div className="space-y-4">
          {canRequestReview && nonDefaultActive.length > 0 && (
            <div className="rounded border border-slate-200 bg-slate-50 p-3">
              <div className="mb-2 text-xs font-semibold text-slate-800">
                Create / Submit Review Request
              </div>
              <div className="grid gap-2 sm:grid-cols-3">
                <select
                  value={reviewSourceId}
                  onChange={(e) => setReviewSourceId(e.target.value)}
                  className="rounded border border-slate-300 bg-white px-2 py-1.5 text-xs"
                >
                  {nonDefaultActive.map((b) => (
                    <option key={b.id} value={b.id}>
                      Source: {b.name} (rev #{b.head_revision_number})
                    </option>
                  ))}
                </select>
                <select
                  value={reviewTargetId}
                  onChange={(e) => setReviewTargetId(e.target.value)}
                  className="rounded border border-slate-300 bg-white px-2 py-1.5 text-xs"
                >
                  {branches
                    .filter((b) => b.status === "active" && b.id !== reviewSourceId)
                    .map((b) => (
                      <option key={b.id} value={b.id}>
                        Target: {b.name} (rev #{b.head_revision_number})
                      </option>
                    ))}
                </select>
                <input
                  type="text"
                  value={reviewSummary}
                  onChange={(e) => setReviewSummary(e.target.value)}
                  placeholder="Summary of proposed changes"
                  className="rounded border border-slate-300 px-2 py-1.5 text-xs"
                />
              </div>
              <div className="mt-2 flex gap-2">
                <button
                  type="button"
                  disabled={reviewBusy}
                  onClick={() => void handleCreateReview(false)}
                  className="rounded border border-slate-300 bg-white px-3 py-1 text-xs font-medium text-slate-700 hover:bg-slate-100 disabled:opacity-50"
                >
                  Save Draft
                </button>
                <button
                  type="button"
                  disabled={reviewBusy}
                  onClick={() => void handleCreateReview(true)}
                  className="rounded bg-slate-900 px-3 py-1 text-xs font-medium text-white hover:bg-slate-800 disabled:opacity-50"
                >
                  Submit for Review
                </button>
              </div>
            </div>
          )}

          <div className="grid gap-3 lg:grid-cols-2">
            <div className="space-y-2">
              {reviews.length === 0 ? (
                <p className="text-xs text-slate-500">No review requests yet.</p>
              ) : (
                reviews.map((r) => (
                  <button
                    key={r.id}
                    type="button"
                    onClick={() => void handleOpenReview(r.id)}
                    className={`w-full rounded border p-2.5 text-left ${
                      selectedReviewId === r.id
                        ? "border-slate-900 bg-slate-50"
                        : "border-slate-200 hover:border-slate-400"
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-xs font-semibold text-slate-900">
                        {r.source_branch_name} → {r.target_branch_name}
                      </span>
                      <span
                        className={`rounded border px-1.5 py-0.5 text-[10px] font-medium ${statusBadgeClass(r.status)}`}
                      >
                        {r.status}
                      </span>
                    </div>
                    <div className="mt-1 text-[11px] text-slate-600">
                      {r.summary || "No summary"} · src rev #{r.source_revision_number ?? "?"} · tgt
                      rev #{r.target_revision_number ?? "?"}
                    </div>
                    {(r.is_stale || r.target_changed) && (
                      <div className="mt-1 text-[10px] font-medium text-amber-700">
                        {r.is_stale ? "Source changed since submission. " : ""}
                        {r.target_changed ? "Target changed since submission." : ""}
                      </div>
                    )}
                  </button>
                ))
              )}
            </div>

            {reviewDetail && (
              <div className="space-y-3 rounded border border-slate-200 bg-slate-50 p-3">
                <div className="flex items-start justify-between gap-2">
                  <div>
                    <div className="text-xs font-semibold text-slate-900">
                      {reviewDetail.source_branch_name} → {reviewDetail.target_branch_name}
                    </div>
                    <div className="text-[11px] text-slate-600">
                      Exact revisions: src #{reviewDetail.source_revision_number ?? "?"} / tgt #
                      {reviewDetail.target_revision_number ?? "?"}
                    </div>
                  </div>
                  <span
                    className={`rounded border px-1.5 py-0.5 text-[10px] font-medium ${statusBadgeClass(reviewDetail.status)}`}
                  >
                    {reviewDetail.status}
                  </span>
                </div>

                {canRequestReview &&
                  (reviewDetail.status === "draft" ||
                    reviewDetail.status === "changes_requested") && (
                    <button
                      type="button"
                      disabled={reviewBusy}
                      onClick={() => void handleSubmitReview(reviewDetail.id)}
                      className="rounded bg-slate-900 px-3 py-1 text-xs font-medium text-white hover:bg-slate-800 disabled:opacity-50"
                    >
                      {reviewDetail.status === "changes_requested"
                        ? "Resubmit Current Head for Review"
                        : "Submit for Review"}
                    </button>
                  )}

                {canApprove &&
                  reviewDetail.status === "submitted_for_review" &&
                  !reviewDetail.is_stale &&
                  !reviewDetail.target_changed && (
                    <div className="space-y-2 rounded border border-slate-200 bg-white p-2.5">
                      <input
                        type="text"
                        value={decisionNote}
                        onChange={(e) => setDecisionNote(e.target.value)}
                        placeholder="Optional encrypted decision note"
                        className="w-full rounded border border-slate-300 px-2 py-1 text-xs"
                      />
                      <input
                        type="text"
                        value={decisionResolvedHash}
                        onChange={(e) => {
                          setDecisionResolvedHash(e.target.value);
                          setDecisionResolvedHashReviewId(reviewDetail.id);
                        }}
                        placeholder="Resolved content SHA-256 (required if conflicts exist)"
                        className="w-full rounded border border-slate-300 px-2 py-1 font-mono text-[11px]"
                      />
                      <div className="flex gap-2">
                        <button
                          type="button"
                          disabled={reviewBusy}
                          onClick={() => void handleDecision("approved")}
                          className="rounded bg-emerald-700 px-3 py-1 text-xs font-medium text-white hover:bg-emerald-800 disabled:opacity-50"
                        >
                          Approve rev #{reviewDetail.source_revision_number ?? "?"}
                        </button>
                        <button
                          type="button"
                          disabled={reviewBusy}
                          onClick={() => void handleDecision("changes_requested")}
                          className="rounded bg-rose-700 px-3 py-1 text-xs font-medium text-white hover:bg-rose-800 disabled:opacity-50"
                        >
                          Request Changes
                        </button>
                      </div>
                    </div>
                  )}

                <div className="space-y-1.5">
                  <div className="text-[11px] font-semibold text-slate-700">
                    Comments ({reviewDetail.comments.length})
                  </div>
                  {reviewDetail.comments.map((c) => (
                    <div key={c.id} className="rounded border border-slate-200 bg-white p-2 text-xs">
                      <div className="flex justify-between text-[10px] text-slate-500">
                        <span>{c.author_name ?? "User"}</span>
                        <span>rev #{c.revision_number ?? "?"}</span>
                      </div>
                      <p className="mt-1 whitespace-pre-wrap text-slate-800">{c.body}</p>
                    </div>
                  ))}
                  {canComment && (
                    <form onSubmit={handleAddReviewComment} className="flex gap-1.5 pt-1">
                      <input
                        type="text"
                        value={reviewCommentBody}
                        onChange={(e) => setReviewCommentBody(e.target.value)}
                        placeholder="Add review comment…"
                        className="flex-1 rounded border border-slate-300 bg-white px-2 py-1 text-xs"
                      />
                      <button
                        type="submit"
                        disabled={reviewBusy || !reviewCommentBody.trim()}
                        className="rounded border border-slate-300 bg-white px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-100 disabled:opacity-50"
                      >
                        Post
                      </button>
                    </form>
                  )}
                </div>

                {reviewDetail.approvals.length > 0 && (
                  <div className="space-y-1.5">
                    <div className="text-[11px] font-semibold text-slate-700">
                      Decision History ({reviewDetail.approvals.length})
                    </div>
                    {reviewDetail.approvals.map((a) => (
                      <div
                        key={a.id}
                        className="rounded border border-slate-200 bg-white p-2 text-[11px]"
                      >
                        <div className="flex items-center justify-between">
                          <span className="font-semibold">{a.reviewer_name ?? "Partner"}</span>
                          <span
                            className={`rounded border px-1.5 py-0.5 text-[10px] ${statusBadgeClass(a.decision)}`}
                          >
                            {a.decision}
                            {a.is_stale ? " (stale)" : ""}
                          </span>
                        </div>
                        <div className="text-[10px] text-slate-500">
                          Bound to src #{a.source_revision_number ?? "?"} → tgt #
                          {a.target_revision_number ?? "?"}
                        </div>
                        {a.note && <p className="mt-1 text-slate-700">{a.note}</p>}
                      </div>
                    ))}
                  </div>
                )}
              </div>
            )}
          </div>
        </div>
      )}

      {/* THREE-WAY MERGE */}
      {section === "merge" && (
        <div className="space-y-4">
          <div className="flex flex-wrap items-end gap-2 rounded border border-slate-200 bg-slate-50 p-3">
            <div>
              <label className="mb-1 block text-[11px] font-medium text-slate-700">
                Source branch
              </label>
              <select
                value={mergeSourceId}
                onChange={(e) => {
                  setMergeSourceId(e.target.value);
                  setMergePreview(null);
                  setResolutions({});
                  clearResolvedHash();
                }}
                className="rounded border border-slate-300 bg-white px-2.5 py-1.5 text-xs"
              >
                {branches
                  .filter((b) => b.status === "active")
                  .map((b) => (
                    <option key={b.id} value={b.id}>
                      {b.name} (rev #{b.head_revision_number})
                    </option>
                  ))}
              </select>
            </div>
            <div>
              <label className="mb-1 block text-[11px] font-medium text-slate-700">
                Target branch
              </label>
              <select
                value={mergeTargetId}
                onChange={(e) => {
                  setMergeTargetId(e.target.value);
                  setMergePreview(null);
                  setResolutions({});
                  clearResolvedHash();
                }}
                className="rounded border border-slate-300 bg-white px-2.5 py-1.5 text-xs"
              >
                {branches
                  .filter((b) => b.status === "active" && b.id !== mergeSourceId)
                  .map((b) => (
                    <option key={b.id} value={b.id}>
                      {b.name} (rev #{b.head_revision_number})
                    </option>
                  ))}
              </select>
            </div>
            <button
              type="button"
              disabled={mergeBusy || !mergeSourceId || !mergeTargetId || mergeSourceId === mergeTargetId}
              onClick={() => void handlePreviewMerge()}
              className="rounded bg-slate-900 px-3 py-1.5 text-xs font-medium text-white hover:bg-slate-800 disabled:opacity-50"
            >
              {mergeBusy ? "Comparing…" : "Compare & Preview Merge"}
            </button>
          </div>

          {mergePreview && (
            <div className="space-y-3 rounded border border-slate-200 p-3">
              <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                <div>
                  <strong>{mergePreview.source_branch_name}</strong> (rev #
                  {mergePreview.source_revision_number}) →{" "}
                  <strong>{mergePreview.target_branch_name}</strong> (rev #
                  {mergePreview.target_revision_number}) · Ancestor:{" "}
                  {mergePreview.common_ancestor_revision_number !== null
                    ? `rev #${mergePreview.common_ancestor_revision_number}`
                    : "Unavailable"}
                </div>
                <span
                  className={`rounded border px-2 py-0.5 text-[11px] font-medium ${
                    mergePreview.status === "clean"
                      ? "border-emerald-200 bg-emerald-50 text-emerald-700"
                      : mergePreview.status === "conflicts"
                        ? "border-amber-200 bg-amber-50 text-amber-800"
                        : "border-rose-200 bg-rose-50 text-rose-700"
                  }`}
                >
                  {mergePreview.status}
                </span>
              </div>

              {(mergePreview.status === "missing_ancestor" ||
                mergePreview.status === "ambiguous_ancestor") && (
                <div className="rounded border border-rose-200 bg-rose-50 p-2.5 text-xs text-rose-800">
                  Automatic merge refused: common ancestor is {mergePreview.status}.
                </div>
              )}

              {mergePreview.concurrent_insertions.length > 0 && (
                <div className="rounded border border-sky-200 bg-sky-50 p-2 text-[11px] text-sky-900">
                  Concurrent insertions preserved deterministically (target then source) at{" "}
                  {mergePreview.concurrent_insertions.length} anchor(s).
                </div>
              )}

              {mergePreview.conflicts.map((conflict) => {
                const entry = resolutions[conflict.conflict_id];
                return (
                  <div
                    key={conflict.conflict_id}
                    className="space-y-2 rounded border border-amber-300 bg-amber-50/40 p-3"
                  >
                    <div className="text-xs font-semibold text-amber-900">
                      [{conflict.kind}] {conflict.message}
                    </div>
                    <div className="grid gap-2 md:grid-cols-3">
                      <div className="rounded border border-slate-200 bg-white p-2">
                        <div className="text-[10px] font-semibold uppercase text-slate-500">
                          Base
                        </div>
                        <p className="mt-1 whitespace-pre-wrap text-xs text-slate-700">
                          {conflict.base_block?.text ??
                            conflict.base_order?.join(" → ") ??
                            "(deleted / none)"}
                        </p>
                      </div>
                      <div className="rounded border border-slate-200 bg-white p-2">
                        <div className="text-[10px] font-semibold uppercase text-indigo-600">
                          Source ({mergePreview.source_branch_name})
                        </div>
                        <p className="mt-1 whitespace-pre-wrap text-xs text-slate-800">
                          {conflict.source_block?.text ??
                            conflict.source_order?.join(" → ") ??
                            "(deleted)"}
                        </p>
                      </div>
                      <div className="rounded border border-slate-200 bg-white p-2">
                        <div className="text-[10px] font-semibold uppercase text-emerald-700">
                          Target ({mergePreview.target_branch_name})
                        </div>
                        <p className="mt-1 whitespace-pre-wrap text-xs text-slate-800">
                          {conflict.target_block?.text ??
                            conflict.target_order?.join(" → ") ??
                            "(deleted)"}
                        </p>
                      </div>
                    </div>

                    {entry && (
                      <div className="grid gap-2 sm:grid-cols-2">
                        <select
                          value={entry.choice}
                          onChange={(e) => {
                            clearResolvedHash();
                            setResolutions((prev) => ({
                              ...prev,
                              [conflict.conflict_id]: {
                                ...entry,
                                choice: e.target.value as ResolutionChoice,
                              },
                            }));
                          }}
                          className="rounded border border-slate-300 bg-white px-2 py-1 text-xs"
                        >
                          <option value="use_source">Use source wording</option>
                          <option value="use_target">Use target wording</option>
                          <option value="keep_base">Keep base wording</option>
                          {conflict.kind !== "reorder_conflict" && (
                            <>
                              <option value="custom">Custom wording</option>
                              <option value="delete">Delete block</option>
                            </>
                          )}
                        </select>
                        <input
                          type="text"
                          value={entry.reason}
                          onChange={(e) => {
                            clearResolvedHash();
                            setResolutions((prev) => ({
                              ...prev,
                              [conflict.conflict_id]: { ...entry, reason: e.target.value },
                            }));
                          }}
                          placeholder="Reason for resolution (stored encrypted)"
                          className="rounded border border-slate-300 bg-white px-2 py-1 text-xs"
                        />
                        {entry.choice === "custom" && conflict.kind !== "reorder_conflict" && (
                          <textarea
                            rows={2}
                            value={entry.customText}
                            onChange={(e) => {
                              clearResolvedHash();
                              setResolutions((prev) => ({
                                ...prev,
                                [conflict.conflict_id]: { ...entry, customText: e.target.value },
                              }));
                            }}
                            className="sm:col-span-2 rounded border border-slate-300 bg-white px-2 py-1 text-xs"
                            placeholder="Enter resolved block text"
                          />
                        )}
                      </div>
                    )}
                  </div>
                );
              })}

              {(mergePreview.status === "clean" || mergePreview.status === "conflicts") && (
                <div className="space-y-2 rounded border border-slate-200 bg-slate-50 p-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="text-[11px] font-semibold text-slate-800">
                      Resolved Content SHA-256
                    </div>
                    {mergePreview.status === "conflicts" && (
                      <button
                        type="button"
                        disabled={mergeBusy || !allConflictsResolved}
                        onClick={() => void handleComputeResolvedHash()}
                        className="rounded border border-slate-300 bg-white px-2.5 py-1 text-[11px] font-medium text-slate-800 hover:bg-slate-100 disabled:opacity-50"
                      >
                        {mergeBusy
                          ? "Calculating…"
                          : displayedResolvedHash
                            ? "Recalculate Resolved SHA-256"
                            : "Calculate Resolved SHA-256"}
                      </button>
                    )}
                  </div>

                  {displayedResolvedHash ? (
                    <div className="space-y-2">
                      <code
                        data-testid="resolved-content-sha256"
                        className="block select-all break-all rounded border border-slate-200 bg-white px-2.5 py-1.5 font-mono text-[11px] text-slate-900"
                      >
                        {displayedResolvedHash}
                      </code>
                      <div className="flex flex-wrap items-center gap-2">
                        <button
                          type="button"
                          onClick={() => void handleCopyResolvedHash()}
                          className="rounded border border-slate-300 bg-white px-2.5 py-1 text-[11px] font-medium text-slate-700 hover:bg-slate-100"
                        >
                          {copyFeedback === "copied" ? "Copied!" : "Copy SHA-256"}
                        </button>
                        <button
                          type="button"
                          onClick={() => void handlePopulateReviewHash()}
                          disabled={!matchingReviewForMerge}
                          className="rounded bg-slate-900 px-2.5 py-1 text-[11px] font-medium text-white hover:bg-slate-800 disabled:opacity-50"
                        >
                          {matchingReviewForMerge
                            ? "Use in Review Approval"
                            : "No matching review found"}
                        </button>
                      </div>
                      <p className="text-[10px] text-slate-500">
                        Bound to {mergePreview.source_branch_name} rev #
                        {mergePreview.source_revision_number} → {mergePreview.target_branch_name}{" "}
                        rev #{mergePreview.target_revision_number}
                        {mergePreview.status === "conflicts"
                          ? " and the current conflict resolutions."
                          : " (clean merge)."}
                      </p>
                    </div>
                  ) : (
                    <p className="text-[11px] text-slate-600">
                      {mergePreview.status === "conflicts"
                        ? "Select conflict resolutions above and click “Calculate Resolved SHA-256” to compute the exact hash required for partner approval."
                        : "Resolved SHA-256 is unavailable for this preview. Click “Compare & Preview Merge” to recalculate."}
                    </p>
                  )}
                </div>
              )}

              <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
                <div className="text-[11px] text-slate-600">
                  {mergePreview.has_valid_approval
                    ? "Valid partner approval verified for exact source & target heads."
                    : "Partner approval for these exact branch heads is required before merging."}
                </div>
                {canMerge &&
                  mergePreview.has_valid_approval &&
                  (mergePreview.status === "clean" || mergePreview.status === "conflicts") && (
                    <button
                      type="button"
                      disabled={mergeBusy || !allConflictsResolved}
                      onClick={() => void handleExecuteMerge()}
                      className="rounded bg-indigo-700 px-3 py-1.5 text-xs font-medium text-white hover:bg-indigo-800 disabled:opacity-50"
                    >
                      {mergeBusy ? "Merging…" : "Execute Approved Merge"}
                    </button>
                  )}
              </div>
            </div>
          )}

          {merges.length > 0 && (
            <div className="space-y-1.5">
              <div className="text-[11px] font-semibold text-slate-700">Merge History</div>
              {merges.map((m) => (
                <div key={m.id} className="rounded border border-slate-200 bg-slate-50 p-2 text-xs">
                  Merged by <strong>{m.merged_by_name ?? "Partner"}</strong> ·{" "}
                  {m.conflict_count} conflict(s) resolved ·{" "}
                  {new Date(m.created_at).toLocaleString()}
                </div>
              ))}
            </div>
          )}
        </div>
      )}
    </section>
  );
}
