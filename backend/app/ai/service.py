"""Provider-independent AI service boundary (Milestone 1 foundation).

No live paid LLM provider is integrated in Milestone 1. This module defines the
interface and a deterministic placeholder strategy for Milestone 4 implementation.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal, Protocol

AIAction = Literal[
    "rewrite_text",
    "summarize_document",
    "compare_versions",
    "identify_issues",
    "suggest_corrections",
    "explain_suggestion",
]


@dataclass(frozen=True)
class AIContext:
    request_id: str
    user_id: str
    authorized_role: str
    firm_id: str
    matter_id: str
    document_id: str
    document_version_id: str
    branch_id: str
    action: AIAction
    selected_block_ids: list[str]
    selected_text: str | None = None
    surrounding_text: list[dict[str, str]] | None = None
    source_references: list[dict[str, str]] | None = None
    applicable_constraints: list[str] | None = None


@dataclass(frozen=True)
class AIServiceResponse:
    status: Literal["ok", "insufficient_context", "error"]
    prompt_version: str
    base_document_version_id: str
    uncertainty_level: Literal["low", "medium", "high"]
    result: dict[str, Any]
    warnings: list[str]


class AIServiceProtocol(Protocol):
    """Provider-independent interface for executing VAIDH AI actions."""

    def execute(self, context: AIContext) -> AIServiceResponse:
        ...


class NotImplementedMockAIService:
    """Deterministic Milestone 1 stub marking AI execution as deferred to Milestone 4."""

    def execute(self, context: AIContext) -> AIServiceResponse:
        raise NotImplementedError(
            "AI suggestion generation is specified in docs/ai/ and scheduled for Milestone 4."
        )
