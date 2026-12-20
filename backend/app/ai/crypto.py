"""Purpose-bound AES-256-GCM AAD helpers for Milestone 6 AI records."""

from __future__ import annotations

import hashlib


def sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def ai_instruction_title_aad(instruction_id: str, matter_id: str, firm_id: str) -> str:
    return f"ai_instruction_title:{instruction_id}:{matter_id}:{firm_id}"


def ai_instruction_body_aad(instruction_id: str, matter_id: str, firm_id: str) -> str:
    return f"ai_instruction_body:{instruction_id}:{matter_id}:{firm_id}"


def ai_request_instruction_aad(
    request_id: str,
    editable_document_id: str,
    matter_id: str,
    firm_id: str,
) -> str:
    return f"ai_request_instruction:{request_id}:{editable_document_id}:{matter_id}:{firm_id}"


def ai_suggestion_result_aad(
    suggestion_id: str,
    ai_request_id: str,
    editable_document_id: str,
    matter_id: str,
    firm_id: str,
) -> str:
    return (
        f"ai_suggestion_result:{suggestion_id}:{ai_request_id}:"
        f"{editable_document_id}:{matter_id}:{firm_id}"
    )


def ai_feedback_note_aad(
    feedback_id: str,
    suggestion_id: str,
    matter_id: str,
    firm_id: str,
) -> str:
    return f"ai_feedback_note:{feedback_id}:{suggestion_id}:{matter_id}:{firm_id}"
