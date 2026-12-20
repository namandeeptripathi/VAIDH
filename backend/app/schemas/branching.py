"""Pydantic schemas for Milestone 4 branching, review workflow, approvals, and three-way merge."""

from __future__ import annotations

from datetime import datetime
import re
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from app.schemas.editor import DocumentBlockSchema, RevisionDetailResponse, StructuredContentSchema

BRANCH_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
ReviewStatus = Literal[
    "draft",
    "submitted_for_review",
    "changes_requested",
    "approved",
    "merged",
    "superseded",
]
ReviewDecision = Literal["approved", "changes_requested"]
ConflictKind = Literal["same_block_edit", "delete_vs_edit", "reorder_conflict"]
ResolutionChoice = Literal["use_source", "use_target", "keep_base", "custom", "delete"]


class BranchCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    base_revision_id: str = Field(min_length=1, max_length=64)

    @field_validator("name")
    @classmethod
    def validate_branch_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not BRANCH_NAME_RE.match(cleaned):
            raise ValueError(
                "Branch name must start with a letter or digit and contain only letters, "
                "digits, '.', '_', or '-' (max 80 chars)."
            )
        if ".." in cleaned:
            raise ValueError("Branch name must not contain '..'.")
        return cleaned


class BranchSummaryItem(BaseModel):
    id: str
    editable_document_id: str
    name: str
    is_default: bool
    base_revision_id: str
    base_revision_number: int | None
    head_revision_id: str
    head_revision_number: int
    status: str
    created_by: str | None
    created_by_name: str | None
    created_at: datetime
    updated_at: datetime


class BranchDetailResponse(BranchSummaryItem):
    head_revision: RevisionDetailResponse


class SaveBranchRevisionRequest(BaseModel):
    base_revision_id: str = Field(min_length=1, max_length=64)
    content: StructuredContentSchema
    change_summary: str = Field(default="", max_length=255)
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=128)


class ReviewRequestCreateRequest(BaseModel):
    source_branch_id: str = Field(min_length=1, max_length=64)
    target_branch_id: str | None = Field(default=None, max_length=64)
    summary: str = Field(default="", max_length=255)
    submit_immediately: bool = False
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=128)


class ReviewCommentCreateRequest(BaseModel):
    body: str = Field(min_length=1, max_length=10_000)


class ReviewCommentItem(BaseModel):
    id: str
    review_request_id: str
    revision_id: str
    revision_number: int | None
    author_id: str | None
    author_name: str | None
    body: str
    created_at: datetime


class ReviewDecisionRequest(BaseModel):
    decision: ReviewDecision
    note: str = Field(default="", max_length=5_000)
    expected_source_revision_id: str = Field(min_length=1, max_length=64)
    expected_target_revision_id: str = Field(min_length=1, max_length=64)
    expected_resolved_content_sha256: str | None = Field(default=None, min_length=64, max_length=64)
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=128)


class ReviewApprovalItem(BaseModel):
    id: str
    review_request_id: str
    source_revision_id: str
    source_revision_number: int | None
    target_revision_id: str
    target_revision_number: int | None
    resolved_content_sha256: str | None = None
    decision: ReviewDecision
    reviewer_id: str | None
    reviewer_name: str | None
    note: str | None
    is_stale: bool
    created_at: datetime


class ReviewRequestItem(BaseModel):
    id: str
    editable_document_id: str
    source_branch_id: str
    source_branch_name: str
    target_branch_id: str
    target_branch_name: str
    source_revision_id: str
    source_revision_number: int | None
    target_revision_id: str
    target_revision_number: int | None
    status: str
    is_stale: bool
    target_changed: bool
    requested_by: str | None
    requested_by_name: str | None
    summary: str
    submitted_at: datetime | None
    decided_by: str | None
    decided_by_name: str | None
    decided_at: datetime | None
    merged_revision_id: str | None
    comment_count: int
    approval_count: int
    created_at: datetime
    updated_at: datetime


class ReviewRequestDetailResponse(ReviewRequestItem):
    comments: list[ReviewCommentItem]
    approvals: list[ReviewApprovalItem]


class MergeConflictItem(BaseModel):
    conflict_id: str
    kind: ConflictKind
    block_id: str | None
    message: str
    base_block: DocumentBlockSchema | None = None
    source_block: DocumentBlockSchema | None = None
    target_block: DocumentBlockSchema | None = None
    base_order: list[str] | None = None
    source_order: list[str] | None = None
    target_order: list[str] | None = None


class ConcurrentInsertionItem(BaseModel):
    anchor_block_id: str | None
    target_block_ids: list[str]
    source_block_ids: list[str]
    ordered_block_ids: list[str]


class ReorderInfoItem(BaseModel):
    side: Literal["source", "target"]
    block_ids: list[str]


class MergePreviewResponse(BaseModel):
    editable_document_id: str
    source_branch_id: str
    source_branch_name: str
    source_revision_id: str
    source_revision_number: int
    target_branch_id: str
    target_branch_name: str
    target_revision_id: str
    target_revision_number: int
    status: Literal["clean", "conflicts", "missing_ancestor", "ambiguous_ancestor"]
    common_ancestor_revision_id: str | None
    common_ancestor_revision_number: int | None
    ambiguous_ancestor_ids: list[str] = Field(default_factory=list)
    merged_content: StructuredContentSchema | None = None
    merged_content_sha256: str | None = None
    conflicts: list[MergeConflictItem] = Field(default_factory=list)
    concurrent_insertions: list[ConcurrentInsertionItem] = Field(default_factory=list)
    reordered: list[ReorderInfoItem] = Field(default_factory=list)
    auto_merged_block_ids: list[str] = Field(default_factory=list)
    eligible_review_request_id: str | None = None
    has_valid_approval: bool = False


class ConflictResolutionInput(BaseModel):
    conflict_id: str = Field(min_length=1, max_length=128)
    choice: ResolutionChoice
    custom_block: DocumentBlockSchema | None = None
    custom_order: list[str] | None = None
    reason: str = Field(default="", max_length=1_000)


class MergePreviewRequest(BaseModel):
    source_branch_id: str = Field(min_length=1, max_length=64)
    target_branch_id: str = Field(min_length=1, max_length=64)
    resolutions: list[ConflictResolutionInput] = Field(default_factory=list)


class ExecuteMergeRequest(BaseModel):
    source_branch_id: str = Field(min_length=1, max_length=64)
    target_branch_id: str = Field(min_length=1, max_length=64)
    review_request_id: str = Field(min_length=1, max_length=64)
    expected_source_revision_id: str = Field(min_length=1, max_length=64)
    expected_target_revision_id: str = Field(min_length=1, max_length=64)
    expected_common_ancestor_revision_id: str = Field(min_length=1, max_length=64)
    resolutions: list[ConflictResolutionInput] = Field(default_factory=list)
    change_summary: str = Field(default="", max_length=255)
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=128)


class MergeRecordItem(BaseModel):
    id: str
    editable_document_id: str
    source_branch_id: str
    target_branch_id: str
    review_request_id: str
    approval_id: str
    common_ancestor_revision_id: str
    source_revision_id: str
    target_revision_id: str
    merged_revision_id: str
    merged_by: str | None
    merged_by_name: str | None
    conflict_count: int
    resolution_sha256: str | None = None
    resolutions: list[dict[str, Any]] = Field(default_factory=list)
    created_at: datetime


class ExecuteMergeResponse(BaseModel):
    merge_record: MergeRecordItem
    merged_revision: RevisionDetailResponse
    replayed: bool = False
