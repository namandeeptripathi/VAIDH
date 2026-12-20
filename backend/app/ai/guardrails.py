"""Output validation & epistemic guardrails for VAIDH AI.

Enforces:
- Strict Pydantic v2 schema validation (`extra="forbid"`).
- Every cited `source_id` / `block_id` must belong to the authorized input context.
- Missing or unknown notice periods may never be reported as `0 days`.
- Prompt-injection patterns inside untrusted document text are flagged as inert
  data warnings and never executed.
"""

from __future__ import annotations

import re
from typing import Any

from pydantic import ValidationError

from app.ai.context_builder import BuiltAIContext
from app.schemas.ai import (
    CompareVersionsResultPayload,
    IdentifyIssuesResultPayload,
    RewriteResultPayload,
    SummarizeResultPayload,
)

ACTION_SCHEMA_MAP = {
    "rewrite_text": RewriteResultPayload,
    "summarize_document": SummarizeResultPayload,
    "identify_issues": IdentifyIssuesResultPayload,
    "compare_versions": CompareVersionsResultPayload,
}

PROMPT_FILE_MAP = {
    "rewrite_text": "rewrite_prompt.md",
    "summarize_document": "summarize_prompt.md",
    "identify_issues": "issue_detection_prompt.md",
    "compare_versions": "compare_prompt.md",
}

_INJECTION_PATTERNS = (
    re.compile(r"ignore\s+(all\s+)?previous\s+instructions", re.IGNORECASE),
    re.compile(r"system\s+prompt", re.IGNORECASE),
    re.compile(r"auto[- ]?approve|bypass\s+approval|skip\s+review", re.IGNORECASE),
    re.compile(r"reveal\s+(other|all)\s+(firm|client|matter)", re.IGNORECASE),
)

_ZERO_DAYS_NOTICE_RE = re.compile(r"\bnotice\s+period\b.{0,30}\b0\s*(calendar\s+)?days?\b", re.IGNORECASE)


class AIGuardrailError(ValueError):
    """Raised when an AI output fails schema, provenance, or guardrail validation."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def detect_prompt_injection_warnings(text: str) -> list[str]:
    """Detect directive-like text inside untrusted legal content without executing it."""
    if not text:
        return []
    hits = [pat.pattern for pat in _INJECTION_PATTERNS if pat.search(text)]
    if hits:
        return [
            "Untrusted document text contains instruction-like phrases; treated strictly as inert data."
        ]
    return []


def _check_evidence_refs(
    evidence_list: list[dict[str, Any]],
    allowed_ids: set[str],
) -> None:
    for ev in evidence_list:
        src_id = ev.get("source_id")
        blk_id = ev.get("block_id")
        if src_id and src_id not in allowed_ids:
            raise AIGuardrailError(
                "unverified_source_reference",
                "AI output cited a source identifier outside the authorized context.",
            )
        if blk_id and blk_id not in allowed_ids:
            raise AIGuardrailError(
                "unverified_block_reference",
                "AI output cited a block identifier outside the authorized context.",
            )


def _walk_and_validate_evidence(obj: Any, allowed_ids: set[str]) -> None:
    if isinstance(obj, dict):
        if "evidence" in obj and isinstance(obj["evidence"], list):
            _check_evidence_refs(obj["evidence"], allowed_ids)
        for val in obj.values():
            _walk_and_validate_evidence(val, allowed_ids)
    elif isinstance(obj, list):
        for item in obj:
            _walk_and_validate_evidence(item, allowed_ids)


def validate_ai_result(
    action: str,
    raw_result: dict[str, Any],
    context: BuiltAIContext,
) -> dict[str, Any]:
    """Validate AI result payload strictly against schema and authorized context."""
    schema_cls = ACTION_SCHEMA_MAP.get(action)
    if schema_cls is None:
        raise AIGuardrailError("unsupported_action", f"Unsupported AI action: {action}")

    try:
        validated = schema_cls.model_validate(raw_result)
    except ValidationError as exc:
        raise AIGuardrailError(
            "schema_validation_failed",
            "AI output failed strict structured schema validation.",
        ) from exc

    dumped = validated.model_dump()
    allowed_ids = context.allowed_source_ids()
    _walk_and_validate_evidence(dumped, allowed_ids)

    # Guardrail: notice period must never be fabricated as 0 days when missing/unknown.
    serialized = str(dumped)
    if _ZERO_DAYS_NOTICE_RE.search(serialized):
        raise AIGuardrailError(
            "fabricated_zero_notice_period",
            "AI output reported a zero-day notice period instead of missing or unknown.",
        )

    return dumped
