import assert from "node:assert/strict";
import { describe, it } from "node:test";
import {
  arePreviewRevisionsCurrent,
  buildConflictResolutionPayload,
  buildMergePreviewFingerprint,
  findMatchingReviewForMerge,
  isResolvedHashCurrent,
  type ConflictResolutionDraftMap,
} from "../src/lib/mergeApproval.ts";
import type { BranchSummary, MergePreviewResponse, ReviewRequestItem } from "../src/lib/types.ts";

const sampleBranches: BranchSummary[] = [
  {
    id: "br-main",
    editable_document_id: "doc-1",
    name: "main",
    is_default: true,
    base_revision_id: "rev-1",
    base_revision_number: 1,
    head_revision_id: "rev-main-2",
    head_revision_number: 2,
    status: "active",
    created_by: "u-1",
    created_by_name: "Partner",
    created_at: "2026-12-19T00:00:00Z",
    updated_at: "2026-12-19T00:00:00Z",
  },
  {
    id: "br-feat",
    editable_document_id: "doc-1",
    name: "liability-cap",
    is_default: false,
    base_revision_id: "rev-1",
    base_revision_number: 1,
    head_revision_id: "rev-feat-3",
    head_revision_number: 3,
    status: "active",
    created_by: "u-2",
    created_by_name: "Associate",
    created_at: "2026-12-19T00:00:00Z",
    updated_at: "2026-12-19T00:00:00Z",
  },
];

const samplePreview: MergePreviewResponse = {
  editable_document_id: "doc-1",
  source_branch_id: "br-feat",
  source_branch_name: "liability-cap",
  source_revision_id: "rev-feat-3",
  source_revision_number: 3,
  target_branch_id: "br-main",
  target_branch_name: "main",
  target_revision_id: "rev-main-2",
  target_revision_number: 2,
  status: "conflicts",
  common_ancestor_revision_id: "rev-1",
  common_ancestor_revision_number: 1,
  ambiguous_ancestor_ids: [],
  merged_content: null,
  merged_content_sha256: "a".repeat(64),
  conflicts: [
    {
      conflict_id: "c-1",
      kind: "same_block_edit",
      block_id: "blk-1",
      message: "Both branches modified clause 1.",
      base_block: { block_id: "blk-1", kind: "paragraph", level: null, text: "Base text" },
      source_block: { block_id: "blk-1", kind: "paragraph", level: null, text: "Source text" },
      target_block: { block_id: "blk-1", kind: "paragraph", level: null, text: "Target text" },
    },
  ],
  concurrent_insertions: [],
  reordered: [],
  auto_merged_block_ids: [],
  eligible_review_request_id: null,
  has_valid_approval: false,
};

const baseResolutions: ConflictResolutionDraftMap = {
  "c-1": { choice: "use_source", customText: "Source text", reason: "Accept cap" },
};

describe("mergeApproval helpers", () => {
  it("invalidates resolved hash when conflict choice, custom text, or reason changes", () => {
    const fp = buildMergePreviewFingerprint(samplePreview, baseResolutions);

    assert.equal(
      isResolvedHashCurrent({
        preview: samplePreview,
        resolvedHash: "a".repeat(64),
        resolvedHashFingerprint: fp,
        mergeSourceId: "br-feat",
        mergeTargetId: "br-main",
        resolutions: baseResolutions,
        branches: sampleBranches,
      }),
      true,
    );

    // Changing choice invalidates hash
    assert.equal(
      isResolvedHashCurrent({
        preview: samplePreview,
        resolvedHash: "a".repeat(64),
        resolvedHashFingerprint: fp,
        mergeSourceId: "br-feat",
        mergeTargetId: "br-main",
        resolutions: {
          "c-1": { choice: "use_target", customText: "Source text", reason: "Accept cap" },
        },
        branches: sampleBranches,
      }),
      false,
    );

    // Changing custom text when choice is custom invalidates hash
    const customRes: ConflictResolutionDraftMap = {
      "c-1": { choice: "custom", customText: "Combined v1", reason: "" },
    };
    const customFp = buildMergePreviewFingerprint(samplePreview, customRes);
    assert.equal(
      isResolvedHashCurrent({
        preview: samplePreview,
        resolvedHash: "a".repeat(64),
        resolvedHashFingerprint: customFp,
        mergeSourceId: "br-feat",
        mergeTargetId: "br-main",
        resolutions: {
          "c-1": { choice: "custom", customText: "Combined v2", reason: "" },
        },
        branches: sampleBranches,
      }),
      false,
    );

    // Changing reason invalidates hash
    assert.equal(
      isResolvedHashCurrent({
        preview: samplePreview,
        resolvedHash: "a".repeat(64),
        resolvedHashFingerprint: fp,
        mergeSourceId: "br-feat",
        mergeTargetId: "br-main",
        resolutions: {
          "c-1": { choice: "use_source", customText: "Source text", reason: "Different reason" },
        },
        branches: sampleBranches,
      }),
      false,
    );
  });

  it("invalidates resolved hash when branch selection or head revision changes", () => {
    const fp = buildMergePreviewFingerprint(samplePreview, baseResolutions);

    // Branch selection changed
    assert.equal(
      isResolvedHashCurrent({
        preview: samplePreview,
        resolvedHash: "a".repeat(64),
        resolvedHashFingerprint: fp,
        mergeSourceId: "br-other",
        mergeTargetId: "br-main",
        resolutions: baseResolutions,
        branches: sampleBranches,
      }),
      false,
    );

    // Source head revision advanced
    const advancedBranches = sampleBranches.map((b) =>
      b.id === "br-feat" ? { ...b, head_revision_id: "rev-feat-4", head_revision_number: 4 } : b,
    );
    assert.equal(arePreviewRevisionsCurrent(samplePreview, advancedBranches), false);
    assert.equal(
      isResolvedHashCurrent({
        preview: samplePreview,
        resolvedHash: "a".repeat(64),
        resolvedHashFingerprint: fp,
        mergeSourceId: "br-feat",
        mergeTargetId: "br-main",
        resolutions: baseResolutions,
        branches: advancedBranches,
      }),
      false,
    );
  });

  it("matches only exact source/target branches and revisions, preferring active submitted review", () => {
    const reviews: ReviewRequestItem[] = [
      {
        id: "revreq-stale",
        editable_document_id: "doc-1",
        source_branch_id: "br-feat",
        source_branch_name: "liability-cap",
        target_branch_id: "br-main",
        target_branch_name: "main",
        source_revision_id: "rev-feat-2",
        source_revision_number: 2,
        target_revision_id: "rev-main-2",
        target_revision_number: 2,
        status: "submitted_for_review",
        requested_by: "u-2",
        requested_by_name: "Associate",
        summary: "Old rev",
        submitted_at: null,
        decided_by: null,
        decided_by_name: null,
        decided_at: null,
        merged_revision_id: null,
        is_stale: true,
        target_changed: false,
        comment_count: 0,
        approval_count: 0,
        created_at: "2026-12-19T00:00:00Z",
        updated_at: "2026-12-19T00:00:00Z",
      },
      {
        id: "revreq-draft",
        editable_document_id: "doc-1",
        source_branch_id: "br-feat",
        source_branch_name: "liability-cap",
        target_branch_id: "br-main",
        target_branch_name: "main",
        source_revision_id: "rev-feat-3",
        source_revision_number: 3,
        target_revision_id: "rev-main-2",
        target_revision_number: 2,
        status: "draft",
        requested_by: "u-2",
        requested_by_name: "Associate",
        summary: "Draft exact",
        submitted_at: null,
        decided_by: null,
        decided_by_name: null,
        decided_at: null,
        merged_revision_id: null,
        is_stale: false,
        target_changed: false,
        comment_count: 0,
        approval_count: 0,
        created_at: "2026-12-19T00:00:00Z",
        updated_at: "2026-12-19T00:00:00Z",
      },
      {
        id: "revreq-exact-submitted",
        editable_document_id: "doc-1",
        source_branch_id: "br-feat",
        source_branch_name: "liability-cap",
        target_branch_id: "br-main",
        target_branch_name: "main",
        source_revision_id: "rev-feat-3",
        source_revision_number: 3,
        target_revision_id: "rev-main-2",
        target_revision_number: 2,
        status: "submitted_for_review",
        requested_by: "u-2",
        requested_by_name: "Associate",
        summary: "Ready for approval",
        submitted_at: "2026-12-19T00:01:00Z",
        decided_by: null,
        decided_by_name: null,
        decided_at: null,
        merged_revision_id: null,
        is_stale: false,
        target_changed: false,
        comment_count: 0,
        approval_count: 0,
        created_at: "2026-12-19T00:00:00Z",
        updated_at: "2026-12-19T00:01:00Z",
      },
    ];

    const matched = findMatchingReviewForMerge(reviews, samplePreview);
    assert.equal(matched?.id, "revreq-exact-submitted");
  });

  it("builds custom resolution payload with edited block text", () => {
    const payload = buildConflictResolutionPayload(samplePreview.conflicts, {
      "c-1": { choice: "custom", customText: "Merged clause wording", reason: "  Agreed  " },
    });
    assert.equal(payload.length, 1);
    assert.equal(payload[0].choice, "custom");
    assert.equal(payload[0].custom_block?.text, "Merged clause wording");
    assert.equal(payload[0].reason, "Agreed");
  });
});
