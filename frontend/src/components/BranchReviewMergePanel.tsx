"use client";

import { FormEvent, useCallback, useEffect, useRef, useState } from "react";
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
  onSelectBranch: (branchId: string, opts?: { skipConfirm?: boolean }) => Promise<void>;
  onRefreshAll: () => Promise<void>;
  refreshTick?: number;
  embedded?: boolean;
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
      return "brm-badge brm-badge-approved";
    case "submitted_for_review":
      return "brm-badge brm-badge-pending";
    case "changes_requested":
      return "brm-badge brm-badge-rejected";
    case "merged":
      return "brm-badge brm-badge-merged";
    case "superseded":
      return "brm-badge brm-badge-muted";
    default:
      return "brm-badge";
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
  embedded = false,
}: BranchReviewMergePanelProps) {
  const [section, setSection] = useState<"branches" | "reviews" | "merge">("branches");
  const [expanded, setExpanded] = useState(embedded);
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

  const selectedReviewIdRef = useRef<string | null>(selectedReviewId);
  useEffect(() => {
    selectedReviewIdRef.current = selectedReviewId;
  }, [selectedReviewId]);

  const loadReviews = useCallback(async () => {
    try {
      const list = await api.listReviews(editableDocId);
      setReviews(list);
      const currentSelectedId = selectedReviewIdRef.current;
      if (currentSelectedId) {
        const detail = await api.getReview(currentSelectedId);
        if (selectedReviewIdRef.current === currentSelectedId) {
          setReviewDetail(detail);
        }
      }
    } catch {
      // Ignore transient refresh errors here; user actions display explicit errors.
    }
  }, [editableDocId]);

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
    selectedReviewIdRef.current = reviewId;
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
      if (selectedReviewIdRef.current === reviewId) {
        setReviewDetail(detail);
      }
    } catch (err) {
      if (selectedReviewIdRef.current === reviewId) {
        setBanner({
          kind: "err",
          text: err instanceof ApiError ? err.message : "Failed to load review details.",
        });
      }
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
      await onSelectBranch(created.id);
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
      await Promise.all([
        onSelectBranch(result.merge_record.target_branch_id),
        loadReviews(),
        loadMerges(),
      ]);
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

  function selectWorkflowTab(next: "branches" | "reviews" | "merge") {
    setSection(next);
    setExpanded(true);
  }

  return (
    <section
      className={embedded ? "brm-panel brm-panel--embedded" : "panel brm-panel brm-panel--compact"}
      aria-label="Branches, reviews, and three-way merge"
    >
      <div className={embedded ? "brm-header brm-header--embedded" : "brm-header brm-header--compact"}>
        <div className="brm-tabs" role="tablist" aria-label="Collaboration workflows">
          <button
            type="button"
            role="tab"
            aria-selected={(embedded || expanded) && section === "branches"}
            onClick={() => selectWorkflowTab("branches")}
            className={`brm-tab ${(embedded || expanded) && section === "branches" ? "active" : ""}`}
          >
            Branches ({branches.length})
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={(embedded || expanded) && section === "reviews"}
            onClick={() => selectWorkflowTab("reviews")}
            className={`brm-tab ${(embedded || expanded) && section === "reviews" ? "active" : ""}`}
          >
            Reviews ({reviews.length})
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={(embedded || expanded) && section === "merge"}
            onClick={() => selectWorkflowTab("merge")}
            className={`brm-tab ${(embedded || expanded) && section === "merge" ? "active" : ""}`}
          >
            Three-Way Merge ({merges.length})
          </button>
        </div>
        {!embedded && (
          <button
            type="button"
            className="btn btn-subtle btn-sm brm-collapse-btn"
            aria-expanded={expanded}
            aria-controls="brm-workflow-body"
            onClick={() => setExpanded((prev) => !prev)}
          >
            <span>{expanded ? "Collapse workflow" : "Expand workflow"}</span>
            <svg
              className={`ws-access-chevron${expanded ? " is-open" : ""}`}
              width="14"
              height="14"
              viewBox="0 0 24 24"
              fill="none"
              aria-hidden="true"
            >
              <path
                d="M6 9l6 6 6-6"
                stroke="currentColor"
                strokeWidth="1.7"
                strokeLinecap="round"
                strokeLinejoin="round"
              />
            </svg>
          </button>
        )}
      </div>

      {(embedded || expanded) && (
      <div id="brm-workflow-body">

      {banner && (
        <div
          className={banner.kind === "ok" ? "alert-success brm-banner" : "alert-error brm-banner"}
          role={banner.kind === "ok" ? "status" : "alert"}
        >
          {banner.text}
        </div>
      )}

      {/* BRANCHES */}
      {section === "branches" && (
        <div className="brm-body">
          <div className="brm-branch-grid">
            {branches.map((b) => {
              const isActive = b.id === activeBranchId;
              return (
                <button
                  key={b.id}
                  type="button"
                  onClick={() => onSelectBranch(b.id)}
                  className={`brm-branch-card ${isActive ? "active" : ""}`}
                  aria-pressed={isActive}
                >
                  <div className="brm-card-top">
                    <span className="brm-branch-name">{b.name}</span>
                    <span className={statusBadgeClass(b.status)}>
                      {b.is_default ? "default" : b.status}
                    </span>
                  </div>
                  <div className="brm-card-meta">
                    <span>
                      Base: rev #{b.base_revision_number ?? "?"} &middot; Head: rev #
                      {b.head_revision_number}
                    </span>
                    <span className="brm-truncate">By: {b.created_by_name ?? "System"}</span>
                  </div>
                </button>
              );
            })}
          </div>

          {canBranch && (
            <form onSubmit={handleCreateBranch} className="brm-subpanel brm-create-branch">
              <div className="brm-field brm-field-grow">
                <label htmlFor="brm-branch-name" className="brm-label">
                  New branch name
                </label>
                <input
                  id="brm-branch-name"
                  type="text"
                  value={newBranchName}
                  onChange={(e) => setNewBranchName(e.target.value)}
                  placeholder="e.g. liability-cap-edit"
                  className="brm-input"
                  required
                />
              </div>
              <div className="brm-field">
                <label htmlFor="brm-base-rev" className="brm-label">
                  Base revision
                </label>
                <select
                  id="brm-base-rev"
                  value={newBranchBaseRev}
                  onChange={(e) => setNewBranchBaseRev(e.target.value)}
                  className="brm-select"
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
                className="btn btn-primary btn-inline btn-sm"
              >
                {creatingBranch ? "Creating…" : "Create branch"}
              </button>
            </form>
          )}
        </div>
      )}

      {/* REVIEWS */}
      {section === "reviews" && (
        <div className="brm-body">
          {canRequestReview && nonDefaultActive.length > 0 && (
            <div className="brm-subpanel">
              <div className="brm-subpanel-title">Create / Submit Review Request</div>
              <div className="brm-grid-3">
                <select
                  aria-label="Review source branch"
                  value={reviewSourceId}
                  onChange={(e) => {
                    const nextSource = e.target.value;
                    setReviewSourceId(nextSource);
                    if (nextSource === reviewTargetId) {
                      const fallback = branches.find(
                        (b) => b.status === "active" && b.id !== nextSource,
                      );
                      setReviewTargetId(fallback?.id ?? "");
                    }
                  }}
                  className="brm-select"
                >
                  {nonDefaultActive.map((b) => (
                    <option key={b.id} value={b.id}>
                      Source: {b.name} (rev #{b.head_revision_number})
                    </option>
                  ))}
                </select>
                <select
                  aria-label="Review target branch"
                  value={reviewTargetId}
                  onChange={(e) => setReviewTargetId(e.target.value)}
                  className="brm-select"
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
                  aria-label="Review summary"
                  value={reviewSummary}
                  onChange={(e) => setReviewSummary(e.target.value)}
                  placeholder="Summary of proposed changes"
                  className="brm-input"
                />
              </div>
              <div className="brm-actions">
                <button
                  type="button"
                  disabled={reviewBusy}
                  onClick={() => void handleCreateReview(false)}
                  className="btn btn-secondary btn-sm"
                >
                  Save Draft
                </button>
                <button
                  type="button"
                  disabled={reviewBusy}
                  onClick={() => void handleCreateReview(true)}
                  className="btn btn-primary btn-inline btn-sm"
                >
                  Submit for Review
                </button>
              </div>
            </div>
          )}

          <div className="brm-review-layout">
            <div className="brm-list">
              {reviews.length === 0 ? (
                <p className="muted-sm">No review requests yet.</p>
              ) : (
                reviews.map((r) => (
                  <button
                    key={r.id}
                    type="button"
                    onClick={() => void handleOpenReview(r.id)}
                    className={`brm-review-item ${selectedReviewId === r.id ? "active" : ""}`}
                  >
                    <div className="brm-card-top">
                      <span className="brm-review-title">
                        {r.source_branch_name} &rarr; {r.target_branch_name}
                      </span>
                      <span className={statusBadgeClass(r.status)}>{r.status}</span>
                    </div>
                    <div className="brm-card-meta">
                      <span>
                        {r.summary || "No summary"} &middot; src rev #
                        {r.source_revision_number ?? "?"} &middot; tgt rev #
                        {r.target_revision_number ?? "?"}
                      </span>
                    </div>
                    {(r.is_stale || r.target_changed) && (
                      <div className="brm-stale-warning">
                        {r.is_stale ? "Source changed since submission. " : ""}
                        {r.target_changed ? "Target changed since submission." : ""}
                      </div>
                    )}
                  </button>
                ))
              )}
            </div>

            {reviewDetail && (
              <div className="brm-subpanel brm-review-detail">
                <div className="brm-card-top">
                  <div>
                    <div className="brm-review-title">
                      {reviewDetail.source_branch_name} &rarr; {reviewDetail.target_branch_name}
                    </div>
                    <div className="muted-sm">
                      Exact revisions: src #{reviewDetail.source_revision_number ?? "?"} / tgt #
                      {reviewDetail.target_revision_number ?? "?"}
                    </div>
                  </div>
                  <span className={statusBadgeClass(reviewDetail.status)}>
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
                      className="btn btn-primary btn-inline btn-sm"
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
                    <div className="brm-decision-box">
                      <input
                        type="text"
                        aria-label="Decision note"
                        value={decisionNote}
                        onChange={(e) => setDecisionNote(e.target.value)}
                        placeholder="Optional encrypted decision note"
                        className="brm-input"
                      />
                      <input
                        type="text"
                        aria-label="Resolved content SHA-256"
                        value={decisionResolvedHash}
                        onChange={(e) => {
                          setDecisionResolvedHash(e.target.value);
                          setDecisionResolvedHashReviewId(reviewDetail.id);
                        }}
                        placeholder="Resolved content SHA-256 (required if conflicts exist)"
                        className="brm-input brm-mono"
                      />
                      <div className="brm-actions">
                        <button
                          type="button"
                          disabled={reviewBusy}
                          onClick={() => void handleDecision("approved")}
                          className="btn btn-approve btn-sm"
                        >
                          Approve rev #{reviewDetail.source_revision_number ?? "?"}
                        </button>
                        <button
                          type="button"
                          disabled={reviewBusy}
                          onClick={() => void handleDecision("changes_requested")}
                          className="btn btn-danger btn-sm"
                        >
                          Request Changes
                        </button>
                      </div>
                    </div>
                  )}

                <div className="brm-subsection">
                  <div className="brm-subsection-title">
                    Comments ({reviewDetail.comments.length})
                  </div>
                  {reviewDetail.comments.map((c) => (
                    <div key={c.id} className="brm-mini-card">
                      <div className="brm-mini-meta">
                        <span>{c.author_name ?? "User"}</span>
                        <span>rev #{c.revision_number ?? "?"}</span>
                      </div>
                      <p className="brm-mini-body">{c.body}</p>
                    </div>
                  ))}
                  {canComment && (
                    <form onSubmit={handleAddReviewComment} className="brm-comment-form">
                      <input
                        type="text"
                        aria-label="Add review comment"
                        value={reviewCommentBody}
                        onChange={(e) => setReviewCommentBody(e.target.value)}
                        placeholder="Add review comment…"
                        className="brm-input"
                      />
                      <button
                        type="submit"
                        disabled={reviewBusy || !reviewCommentBody.trim()}
                        className="btn btn-secondary btn-sm"
                      >
                        Post
                      </button>
                    </form>
                  )}
                </div>

                {reviewDetail.approvals.length > 0 && (
                  <div className="brm-subsection">
                    <div className="brm-subsection-title">
                      Decision History ({reviewDetail.approvals.length})
                    </div>
                    {reviewDetail.approvals.map((a) => (
                      <div key={a.id} className="brm-mini-card">
                        <div className="brm-card-top">
                          <span className="ws-cell-strong">{a.reviewer_name ?? "Partner"}</span>
                          <span className={statusBadgeClass(a.decision)}>
                            {a.decision}
                            {a.is_stale ? " (stale)" : ""}
                          </span>
                        </div>
                        <div className="muted-sm">
                          Bound to src #{a.source_revision_number ?? "?"} &rarr; tgt #
                          {a.target_revision_number ?? "?"}
                        </div>
                        {a.note && <p className="brm-mini-body">{a.note}</p>}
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
        <div className="brm-body">
          <div className="brm-subpanel brm-merge-selectors">
            <div className="brm-field">
              <label htmlFor="brm-merge-source" className="brm-label">
                Source branch
              </label>
              <select
                id="brm-merge-source"
                value={mergeSourceId}
                onChange={(e) => {
                  const nextSource = e.target.value;
                  setMergeSourceId(nextSource);
                  if (nextSource === mergeTargetId) {
                    const fallback = branches.find(
                      (b) => b.status === "active" && b.id !== nextSource,
                    );
                    setMergeTargetId(fallback?.id ?? "");
                  }
                  setMergePreview(null);
                  setResolutions({});
                  clearResolvedHash();
                }}
                className="brm-select"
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
            <div className="brm-field">
              <label htmlFor="brm-merge-target" className="brm-label">
                Target branch
              </label>
              <select
                id="brm-merge-target"
                value={mergeTargetId}
                onChange={(e) => {
                  setMergeTargetId(e.target.value);
                  setMergePreview(null);
                  setResolutions({});
                  clearResolvedHash();
                }}
                className="brm-select"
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
              className="btn btn-primary btn-inline btn-sm"
            >
              {mergeBusy ? "Comparing…" : "Compare & Preview Merge"}
            </button>
          </div>

          {mergePreview && (
            <div className="brm-merge-preview">
              <div className="brm-merge-summary">
                <div className="muted-sm">
                  <strong>{mergePreview.source_branch_name}</strong> (rev #
                  {mergePreview.source_revision_number}) &rarr;{" "}
                  <strong>{mergePreview.target_branch_name}</strong> (rev #
                  {mergePreview.target_revision_number}) &middot; Ancestor:{" "}
                  {mergePreview.common_ancestor_revision_number !== null
                    ? `rev #${mergePreview.common_ancestor_revision_number}`
                    : "Unavailable"}
                </div>
                <span
                  className={
                    mergePreview.status === "clean"
                      ? "brm-badge brm-badge-approved"
                      : mergePreview.status === "conflicts"
                        ? "brm-badge brm-badge-pending"
                        : "brm-badge brm-badge-rejected"
                  }
                >
                  {mergePreview.status}
                </span>
              </div>

              {(mergePreview.status === "missing_ancestor" ||
                mergePreview.status === "ambiguous_ancestor") && (
                <div className="alert-error">
                  Automatic merge refused: common ancestor is {mergePreview.status}.
                </div>
              )}

              {mergePreview.concurrent_insertions.length > 0 && (
                <div className="alert-info">
                  Concurrent insertions preserved deterministically (target then source) at{" "}
                  {mergePreview.concurrent_insertions.length} anchor(s).
                </div>
              )}

              {mergePreview.conflicts.map((conflict) => {
                const entry = resolutions[conflict.conflict_id];
                return (
                  <div key={conflict.conflict_id} className="brm-conflict-card">
                    <div className="brm-conflict-title">
                      [{conflict.kind}] {conflict.message}
                    </div>
                    <div className="brm-grid-3">
                      <div className="brm-diff-pane">
                        <div className="brm-diff-label">Base</div>
                        <p className="brm-mini-body">
                          {conflict.base_block?.text ??
                            conflict.base_order?.join(" → ") ??
                            "(deleted / none)"}
                        </p>
                      </div>
                      <div className="brm-diff-pane brm-diff-source">
                        <div className="brm-diff-label">
                          Source ({mergePreview.source_branch_name})
                        </div>
                        <p className="brm-mini-body">
                          {conflict.source_block?.text ??
                            conflict.source_order?.join(" → ") ??
                            "(deleted)"}
                        </p>
                      </div>
                      <div className="brm-diff-pane brm-diff-target">
                        <div className="brm-diff-label">
                          Target ({mergePreview.target_branch_name})
                        </div>
                        <p className="brm-mini-body">
                          {conflict.target_block?.text ??
                            conflict.target_order?.join(" → ") ??
                            "(deleted)"}
                        </p>
                      </div>
                    </div>

                    {entry && (
                      <div className="brm-resolution-controls">
                        <select
                          aria-label={`Resolution choice for ${conflict.conflict_id}`}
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
                          className="brm-select"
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
                          aria-label="Reason for conflict resolution"
                          value={entry.reason}
                          onChange={(e) => {
                            clearResolvedHash();
                            setResolutions((prev) => ({
                              ...prev,
                              [conflict.conflict_id]: { ...entry, reason: e.target.value },
                            }));
                          }}
                          placeholder="Reason for resolution (stored encrypted)"
                          className="brm-input"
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
                            className="brm-textarea"
                            placeholder="Enter resolved block text"
                          />
                        )}
                      </div>
                    )}
                  </div>
                );
              })}

              {(mergePreview.status === "clean" || mergePreview.status === "conflicts") && (
                <div className="brm-subpanel brm-hash-box">
                  <div className="brm-card-top">
                    <div className="brm-subsection-title">Resolved Content SHA-256</div>
                    {mergePreview.status === "conflicts" && (
                      <button
                        type="button"
                        disabled={mergeBusy || !allConflictsResolved}
                        onClick={() => void handleComputeResolvedHash()}
                        className="btn btn-secondary btn-sm"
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
                    <div className="brm-hash-content">
                      <code
                        data-testid="resolved-content-sha256"
                        className="brm-hash-code"
                      >
                        {displayedResolvedHash}
                      </code>
                      <div className="brm-actions">
                        <button
                          type="button"
                          onClick={() => void handleCopyResolvedHash()}
                          className="btn btn-secondary btn-sm"
                        >
                          {copyFeedback === "copied" ? "Copied!" : "Copy SHA-256"}
                        </button>
                        <button
                          type="button"
                          onClick={() => void handlePopulateReviewHash()}
                          disabled={!matchingReviewForMerge}
                          className="btn btn-primary btn-inline btn-sm"
                        >
                          {matchingReviewForMerge
                            ? "Use in Review Approval"
                            : "No matching review found"}
                        </button>
                      </div>
                      <p className="muted-sm brm-hash-caption">
                        Bound to {mergePreview.source_branch_name} rev #
                        {mergePreview.source_revision_number} &rarr;{" "}
                        {mergePreview.target_branch_name} rev #{mergePreview.target_revision_number}
                        {mergePreview.status === "conflicts"
                          ? " and the current conflict resolutions."
                          : " (clean merge)."}
                      </p>
                    </div>
                  ) : (
                    <p className="muted-sm brm-hash-caption">
                      {mergePreview.status === "conflicts"
                        ? "Select conflict resolutions above and click “Calculate Resolved SHA-256” to compute the exact hash required for partner approval."
                        : "Resolved SHA-256 is unavailable for this preview. Click “Compare & Preview Merge” to recalculate."}
                    </p>
                  )}
                </div>
              )}

              <div className="brm-merge-footer">
                <div className="muted-sm">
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
                      className="btn btn-primary btn-inline btn-sm"
                    >
                      {mergeBusy ? "Merging…" : "Execute Approved Merge"}
                    </button>
                  )}
              </div>
            </div>
          )}

          {merges.length > 0 && (
            <div className="brm-subsection">
              <div className="brm-subsection-title">Merge History</div>
              {merges.map((m) => (
                <div key={m.id} className="brm-mini-card">
                  Merged by <strong>{m.merged_by_name ?? "Partner"}</strong> &middot;{" "}
                  {m.conflict_count} conflict(s) resolved &middot;{" "}
                  {new Date(m.created_at).toLocaleString()}
                </div>
              ))}
            </div>
          )}
        </div>
      )}
      </div>
      )}
    </section>
  );
}
