import type {
  BranchSummary,
  ConflictResolutionInput,
  EditorBlock,
  MergeConflictItem,
  MergePreviewResponse,
  ResolutionChoice,
  ReviewRequestItem,
} from "./types";

export interface ConflictResolutionDraft {
  choice: ResolutionChoice;
  customText: string;
  reason: string;
}

export type ConflictResolutionDraftMap = Record<string, ConflictResolutionDraft>;

export function buildConflictResolutionPayload(
  conflicts: MergeConflictItem[],
  resolutions: ConflictResolutionDraftMap,
): ConflictResolutionInput[] {
  return conflicts.map((conflict: MergeConflictItem) => {
    const entry = resolutions[conflict.conflict_id];
    const baseBlock: EditorBlock | null =
      conflict.source_block ?? conflict.target_block ?? conflict.base_block ?? null;
    return {
      conflict_id: conflict.conflict_id,
      choice: entry.choice,
      custom_block:
        entry.choice === "custom" && baseBlock
          ? {
              ...baseBlock,
              text: entry.customText,
            }
          : undefined,
      reason: entry.reason.trim(),
    };
  });
}

export function buildMergePreviewFingerprint(
  preview: Pick<
    MergePreviewResponse,
    | "source_branch_id"
    | "target_branch_id"
    | "source_revision_id"
    | "target_revision_id"
    | "common_ancestor_revision_id"
    | "conflicts"
  >,
  resolutions: ConflictResolutionDraftMap,
): string {
  const sortedConflicts = [...preview.conflicts]
    .sort((a, b) => a.conflict_id.localeCompare(b.conflict_id))
    .map((conflict) => {
      const entry = resolutions[conflict.conflict_id];
      return {
        conflict_id: conflict.conflict_id,
        choice: entry?.choice ?? null,
        customText: entry?.choice === "custom" ? entry.customText : "",
        reason: entry?.reason.trim() ?? "",
      };
    });

  return JSON.stringify({
    source_branch_id: preview.source_branch_id,
    target_branch_id: preview.target_branch_id,
    source_revision_id: preview.source_revision_id,
    target_revision_id: preview.target_revision_id,
    common_ancestor_revision_id: preview.common_ancestor_revision_id,
    resolutions: sortedConflicts,
  });
}

export function arePreviewRevisionsCurrent(
  preview: Pick<
    MergePreviewResponse,
    "source_branch_id" | "target_branch_id" | "source_revision_id" | "target_revision_id"
  >,
  branches: BranchSummary[],
): boolean {
  const srcBranch = branches.find((b) => b.id === preview.source_branch_id);
  const tgtBranch = branches.find((b) => b.id === preview.target_branch_id);
  if (!srcBranch || !tgtBranch) return false;
  if (srcBranch.status !== "active" || tgtBranch.status !== "active") return false;
  return (
    srcBranch.head_revision_id === preview.source_revision_id &&
    tgtBranch.head_revision_id === preview.target_revision_id
  );
}

export function isResolvedHashCurrent(
  params: {
    preview: MergePreviewResponse | null;
    resolvedHash: string | null;
    resolvedHashFingerprint: string | null;
    mergeSourceId: string;
    mergeTargetId: string;
    resolutions: ConflictResolutionDraftMap;
    branches: BranchSummary[];
  },
): boolean {
  const {
    preview,
    resolvedHash,
    resolvedHashFingerprint,
    mergeSourceId,
    mergeTargetId,
    resolutions,
    branches,
  } = params;
  if (!preview || !resolvedHash || !resolvedHashFingerprint) return false;
  if (preview.source_branch_id !== mergeSourceId || preview.target_branch_id !== mergeTargetId) {
    return false;
  }
  if (!arePreviewRevisionsCurrent(preview, branches)) return false;
  return buildMergePreviewFingerprint(preview, resolutions) === resolvedHashFingerprint;
}

export function findMatchingReviewForMerge(
  reviews: ReviewRequestItem[],
  preview: Pick<
    MergePreviewResponse,
    "source_branch_id" | "target_branch_id" | "source_revision_id" | "target_revision_id"
  >,
): ReviewRequestItem | null {
  const exactMatches = reviews.filter(
    (r) =>
      r.source_branch_id === preview.source_branch_id &&
      r.target_branch_id === preview.target_branch_id &&
      r.source_revision_id === preview.source_revision_id &&
      r.target_revision_id === preview.target_revision_id,
  );
  if (exactMatches.length === 0) return null;

  const submittedActive = exactMatches.find(
    (r) => r.status === "submitted_for_review" && !r.is_stale && !r.target_changed,
  );
  if (submittedActive) return submittedActive;

  const submitted = exactMatches.find((r) => r.status === "submitted_for_review");
  if (submitted) return submitted;

  return exactMatches[0];
}
