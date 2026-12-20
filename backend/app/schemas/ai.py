"""Strict Pydantic v2 schemas for Milestone 6 AI API & output validation."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

AIActionType = Literal[
    "rewrite_text",
    "summarize_document",
    "identify_issues",
    "compare_versions",
]

UncertaintyLevel = Literal["low", "medium", "high"]
EpistemicStatus = Literal["source_fact", "missing_term", "unknown", "conflict", "proposed_edit"]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ---------------------------------------------------------------------------
# Case instructions (CONTEXT_REMOVED support)
# ---------------------------------------------------------------------------


class AICaseInstructionCreateRequest(StrictModel):
    title: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1, max_length=10_000)
    source_document_id: str | None = Field(default=None, max_length=64)


class AICaseInstructionUpdateRequest(StrictModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    body: str | None = Field(default=None, min_length=1, max_length=10_000)


class AICaseInstructionItem(BaseModel):
    id: str
    matter_id: str
    source_document_id: str | None
    source_revision: int | None
    title: str
    body: str
    version: int
    status: str
    content_sha256: str
    created_by: str | None
    updated_by: str | None
    created_at: datetime
    updated_at: datetime


# ---------------------------------------------------------------------------
# Evidence & structured provider output envelopes
# ---------------------------------------------------------------------------


class EvidenceReference(StrictModel):
    source_type: Literal["editable_block", "source_document", "case_instruction"]
    source_id: str = Field(min_length=1, max_length=128)
    source_label: str = Field(min_length=1, max_length=255)
    source_revision: int | None = None
    source_status: str | None = None
    block_id: str | None = None
    quote: str = Field(default="", max_length=2_000)
    superseded: bool = False


class RewriteChangeItem(StrictModel):
    block_id: str = Field(min_length=1, max_length=64)
    original_text: str = Field(max_length=100_000)
    proposed_text: str = Field(min_length=1, max_length=100_000)
    meaning_preserved: bool
    rationale: str = Field(min_length=1, max_length=2_000)
    epistemic_status: Literal["proposed_edit"] = "proposed_edit"
    evidence: list[EvidenceReference] = Field(default_factory=list)


class RewriteResultPayload(StrictModel):
    proposed_changes: list[RewriteChangeItem] = Field(min_length=1)
    source_facts: list[str] = Field(default_factory=list)
    missing_information: list[str] = Field(default_factory=list)
    uncertainty_notes: list[str] = Field(default_factory=list)


class SummaryKeyPoint(StrictModel):
    statement: str = Field(min_length=1, max_length=2_000)
    epistemic_status: EpistemicStatus
    evidence: list[EvidenceReference] = Field(min_length=1)


class SummarizeResultPayload(StrictModel):
    summary: str = Field(min_length=1, max_length=8_000)
    key_points: list[SummaryKeyPoint] = Field(default_factory=list)
    missing_information: list[str] = Field(default_factory=list)
    open_questions: list[str] = Field(default_factory=list)
    source_facts: list[str] = Field(default_factory=list)
    preserved_bilingual_lines: list[str] = Field(default_factory=list)
    currency_mentions: list[dict[str, Any]] = Field(default_factory=list)


class IssueItem(StrictModel):
    finding_key: str = Field(min_length=1, max_length=128)
    severity: Literal["low", "medium", "high"]
    category: Literal[
        "ambiguity",
        "inconsistency",
        "missing_term",
        "unknown_term",
        "conflict_with_source",
        "superseded_source",
        "bilingual_check",
    ]
    epistemic_status: EpistemicStatus
    title: str = Field(min_length=1, max_length=255)
    description: str = Field(min_length=1, max_length=2_000)
    values_found: list[dict[str, Any]] = Field(default_factory=list)
    evidence: list[EvidenceReference] = Field(default_factory=list)
    source_conflicts: list[str] = Field(default_factory=list)


class IdentifyIssuesResultPayload(StrictModel):
    issues: list[IssueItem] = Field(default_factory=list)
    source_facts: list[str] = Field(default_factory=list)
    missing_information: list[str] = Field(default_factory=list)
    unknown_items: list[str] = Field(default_factory=list)
    deduplicated_group_count: int = 0
    currency_mentions: list[dict[str, Any]] = Field(default_factory=list)


class VersionDiffItem(StrictModel):
    clause_key: str = Field(min_length=1, max_length=128)
    base_block_id: str | None = None
    target_block_id: str | None = None
    base_clause_number: int | None = None
    target_clause_number: int | None = None
    change_type: Literal["unchanged", "moved", "modified", "moved_and_modified", "added", "removed"]
    summary: str = Field(min_length=1, max_length=2_000)
    base_text: str | None = None
    target_text: str | None = None
    potential_impact: str = Field(default="", max_length=2_000)
    uncertainty: UncertaintyLevel = "medium"
    evidence: list[EvidenceReference] = Field(default_factory=list)


class CompareVersionsResultPayload(StrictModel):
    base_label: str
    target_label: str
    base_revision_id: str | None = None
    target_revision_id: str | None = None
    target_source_document_id: str | None = None
    differences: list[VersionDiffItem] = Field(default_factory=list)
    reordered_clauses: list[str] = Field(default_factory=list)
    missing_information: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# API Request / Response Models
# ---------------------------------------------------------------------------


class CreateAIRequestPayload(StrictModel):
    branch_id: str = Field(min_length=1, max_length=64)
    base_revision_id: str | None = Field(default=None, max_length=64)
    action: AIActionType
    selected_block_ids: list[str] = Field(default_factory=list, max_length=200)
    instruction: str | None = Field(default=None, max_length=4_000)
    case_instruction_ids: list[str] = Field(default_factory=list, max_length=50)
    source_document_ids: list[str] = Field(default_factory=list, max_length=50)
    comparison_revision_id: str | None = Field(default=None, max_length=64)
    comparison_source_document_id: str | None = Field(default=None, max_length=64)
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=128)
    # Demo / test control: when False, request remains queued until explicitly delivered.
    execute_immediately: bool = True


class DeliverAIReplyPayload(StrictModel):
    attempt_id: str | None = Field(default=None, max_length=64)
    delivery_idempotency_key: str | None = Field(default=None, max_length=128)
    proposed_text: str | None = Field(default=None, max_length=100_000)
    simulate_error_code: str | None = Field(default=None, max_length=64)
    simulate_error_message: str | None = Field(default=None, max_length=255)


class AcceptAISuggestionRequest(StrictModel):
    accept_idempotency_key: str | None = Field(default=None, min_length=1, max_length=128)
    change_summary: str | None = Field(default=None, max_length=255)


class RejectAISuggestionRequest(StrictModel):
    reason: str | None = Field(default=None, max_length=500)


class UndoAISuggestionRequest(StrictModel):
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=128)


class AIFeedbackCreateRequest(StrictModel):
    rating: Literal["helpful", "unhelpful"]
    note: str | None = Field(default=None, max_length=2_000)


class AIAttemptItem(BaseModel):
    id: str
    attempt_number: int
    provider_id: str
    prompt_name: str
    prompt_version: str
    prompt_sha256: str
    status: str
    error_code: str | None
    error_message: str | None
    started_at: datetime | None
    completed_at: datetime | None
    created_at: datetime


class AISuggestionItem(BaseModel):
    id: str
    ai_request_id: str
    attempt_id: str
    editable_document_id: str
    branch_id: str
    base_revision_id: str
    action: str
    uncertainty_level: str
    prompt_version: str
    provider_id: str
    evidence_links: list[dict[str, Any]]
    context_changed: bool
    is_stale: bool
    stale_reason: str | None = None
    decision: str
    decided_by: str | None
    decided_at: datetime | None
    applied_revision_id: str | None
    undo_revision_id: str | None
    result: dict[str, Any]
    warnings: list[str]
    created_at: datetime
    updated_at: datetime


class AIRequestItem(BaseModel):
    id: str
    matter_id: str
    editable_document_id: str
    branch_id: str
    base_revision_id: str
    action: str
    status: str
    requested_by: str | None
    active_attempt_number: int
    active_attempt_id: str | None
    selected_block_ids: list[str]
    context_changed: bool
    is_stale: bool
    error_code: str | None
    error_message: str | None
    attempts: list[AIAttemptItem]
    suggestions: list[AISuggestionItem]
    created_at: datetime
    updated_at: datetime


class AcceptAISuggestionResponse(BaseModel):
    suggestion: AISuggestionItem
    revision_id: str
    revision_number: int
    replayed: bool = False


class UndoAISuggestionResponse(BaseModel):
    suggestion: AISuggestionItem
    undo_revision_id: str
    undo_revision_number: int
    replayed: bool = False
