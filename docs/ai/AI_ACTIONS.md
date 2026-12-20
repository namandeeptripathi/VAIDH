# AI Actions Specification (`AI_ACTIONS.md`)

All actions return a common envelope validated by Pydantic before storage or display:

```json
{
  "action": "rewrite_text",
  "status": "ok | insufficient_context | error",
  "prompt_version": "1.0.0",
  "base_document_version_id": "VER-0003",
  "uncertainty_level": "low | medium | high",
  "assumptions": [],
  "warnings": ["AI-generated suggestion; requires human legal review."],
  "result": {}
}
```

---

## 1. Rewrite Text (`rewrite_text`)
- **Required input**: `selected_block_ids`, user instruction (e.g., clarity/conciseness/tone), optional `preserve_meaning` flag (default `true`).
- **Context required**: Required base context + `selected_text` + minimal `surrounding_text`.
- **Expected output (`result`)**:
```json
{
  "proposed_changes": [
    {
      "block_id": "BLK-04",
      "original_text": "The supplier shall fix problems quickly if something goes wrong.",
      "proposed_text": "The supplier shall remediate defects promptly upon notification.",
      "meaning_preserved": true,
      "rationale": "Improves professional drafting clarity without introducing new timelines or obligations."
    }
  ],
  "missing_information": ["Specific remediation timeline is not defined in supplied text."]
}
```
- **Error cases**: Empty selection; stale `document_version_id`; unauthorized reviewer invoking edit-producing rewrite; output fails schema validation; output fabricates new obligations/citations.
- **Human review**: Must be explicitly accepted by Partner or Editor before any document write occurs.

---

## 2. Summarize Document (`summarize_document`)
- **Required input**: `document_id`, `document_version_id`, optional focus (`executive` | `obligations` | `risks`).
- **Context required**: Required base context + authorized document blocks for that version.
- **Expected output (`result`)**:
```json
{
  "summary": "Grounded summary based solely on supplied blocks.",
  "key_points": [
    {
      "statement": "Extracted key term.",
      "source_block_ids": ["BLK-02"]
    }
  ],
  "open_questions": ["Missing termination notice period in supplied excerpt."]
}
```
- **Error cases**: Truncated/missing document blocks; cross-matter document ID; model introduces facts absent from source blocks.
- **Human review**: Read-only output; never modifies the document. Marked as non-authoritative summary requiring human verification.

---

## 3. Compare Versions (`compare_versions`)
- **Required input**: `document_version_id` (base) and `comparison_version_id` (target).
- **Context required**: Required base context + both immutable versions (both verified authorized for the same matter).
- **Expected output (`result`)**:
```json
{
  "base_version_id": "VER-0002",
  "target_version_id": "VER-0003",
  "differences": [
    {
      "block_id": "BLK-04",
      "change_type": "modified | added | removed",
      "summary": "Replaced vague obligation wording with defined remediation language.",
      "potential_impact": "Needs review to confirm whether response window intent changed.",
      "uncertainty": "medium"
    }
  ]
}
```
- **Error cases**: Either version missing or belongs to another matter/firm; identical version IDs; missing block mapping.
- **Human review**: Advisory comparison; does not approve or merge branches.

---

## 4. Identify Issues (`identify_issues`)
- **Required input**: `document_id`, `document_version_id`, optional `selected_block_ids`.
- **Context required**: Required base context + target blocks + optional authorized `source_references`.
- **Expected output (`result`)**:
```json
{
  "issues": [
    {
      "issue_id": "ISS-1",
      "severity": "low | medium | high",
      "category": "ambiguity | inconsistency | missing_term | conflict_with_source",
      "block_ids": ["BLK-04"],
      "description": "Term 'quickly' is undefined and measurable criteria are missing.",
      "evidence_quotes": ["The supplier shall fix problems quickly"],
      "source_conflicts": []
    }
  ]
}
```
- **Error cases**: Empty text; fabricated statutory/case claims; missing evidence quotes.
- **Human review**: Read-only findings for human triage; AI never auto-edits flagged clauses.

---

## 5. Suggest Corrections (`suggest_corrections`)
- **Required input**: `selected_block_ids` and/or identified issue references + authorized `source_references`.
- **Context required**: Required base context + target blocks + relevant authorized sources.
- **Expected output (`result`)**:
```json
{
  "corrections": [
    {
      "block_id": "BLK-04",
      "proposed_text": "Proposed wording aligned strictly with SRC-001.",
      "source_ids_used": ["SRC-001"],
      "fact_vs_suggestion_note": "Fact: SRC-001 requires aligned response windows. Suggestion: wording update.",
      "confidence": "medium",
      "conflicts_detected": []
    }
  ]
}
```
- **Error cases**: Required source missing (must return `status: "insufficient_context"`, not fabricate); conflicting sources without flagging conflict; stale version.
- **Human review**: Explicit human acceptance required; rechecks version and permissions.

---

## 6. Explain a Suggestion (`explain_suggestion`)
- **Required input**: `target_suggestion_id`.
- **Context required**: Required base context + stored `ai_suggestion` record + its original `base_version_id` blocks + cited `source_references`.
- **Expected output (`result`)**:
```json
{
  "suggestion_id": "SUG-001",
  "reasoning": "Step-by-step explanation referencing only supplied facts.",
  "source_facts": ["Exact quoted fact from supplied block/source."],
  "assumptions_made": ["Assumed drafting style prefers defined obligations."],
  "limitations": ["Does not constitute legal advice or confirmation of enforceability."]
}
```
- **Error cases**: Suggestion belongs to another matter/firm; suggestion missing; explanation contradicts the original suggestion.
- **Human review**: Read-only explanation to support informed human approval/rejection.
