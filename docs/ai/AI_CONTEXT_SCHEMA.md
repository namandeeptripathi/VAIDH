# AI Context Schema (`AI_CONTEXT_SCHEMA.md`)

## 1. Security Principle

The backend is the **sole authority** that builds AI context.

- Client-supplied `role`, `firm_id`, `permissions`, or authorization claims are **never trusted**.
- The backend derives `user_id`, `authorized_role`, `firm_id`, and `matter_id` from the authenticated session and live database records (`firm_memberships`, `matter_memberships`).
- Every document block and source reference included in context must belong to the authorized `firm_id` and `matter_id`.

## 2. Field Classification

### A. Required Context
| Field | Type | Source | Purpose |
| --- | --- | --- | --- |
| `request_id` | `string` (UUID) | Backend | Traceability, idempotency, audit linkage |
| `user_id` | `string` | Auth session | Requesting actor identity |
| `authorized_role` | `"partner" \| "editor" \| "reviewer"` | DB `matter_memberships` | Action-level authorization |
| `firm_id` | `string` | DB `matters.firm_id` | Tenant isolation boundary |
| `matter_id` | `string` | DB `matters.id` | Matter isolation boundary |
| `document_id` | `string` | DB `documents.id` | Target document |
| `document_version_id` | `string` | DB `document_versions.id` | Exact immutable snapshot for staleness check |
| `branch_id` | `string` | DB `branches.id` | Working branch identifier |
| `action` | `enum` | Validated request | One of the 6 permitted AI actions |
| `context_timestamp` | `string` (ISO-8601 UTC) | Backend clock | Snapshot time |
| `version_identifiers` | `object` | Backend | `{ content_hash, block_revisions }` for freshness checks |

### B. Optional Context (Task-Dependent)
| Field | Type | Notes |
| --- | --- | --- |
| `selected_block_ids` | `string[]` | Stable IDs of clauses/blocks targeted by the user |
| `selected_text` | `string` | Exact text extracted by backend from those blocks (treated as untrusted data) |
| `surrounding_text` | `array<{ block_id, text }>` | Minimal adjacent context window needed for coherence |
| `source_references` | `array<{ source_id, title, excerpt, version_or_hash }>` | Only authorized source excerpts linked to this matter |
| `applicable_constraints` | `string[]` | Explicit user/system constraints (e.g., `"preserve_meaning"`, `"formal_tone"`) |
| `comparison_version_id` | `string` | Required only for `compare_versions` |
| `target_suggestion_id` | `string` | Required only for `explain_suggestion` |

### C. Sensitive Context (Never Supplied Without Explicit Authorization & Minimization)
- Documents or excerpts from **other matters** or **other firms**.
- Raw user credentials, session tokens, password hashes, invitation tokens.
- Internal audit logs or private membership administration metadata.
- Personally identifiable information (PII) not strictly necessary for the requested block/action.
- Unrelated full document bodies when a single-block rewrite is requested.
- External web data or unverified third-party references.

## 3. Structured JSON Example

```json
{
  "request_id": "req_01JXYZEXAMPLE0001",
  "user_id": "A-EDITOR-1",
  "authorized_role": "editor",
  "firm_id": "FIRM-A",
  "matter_id": "MATTER-SAHYADRI",
  "document_id": "DOC-SAHYADRI-MSA",
  "document_version_id": "VER-0003",
  "branch_id": "BR-DRAFT-INDEMNITY",
  "action": "rewrite_text",
  "selected_block_ids": ["BLK-04"],
  "selected_text": "The supplier shall fix problems quickly if something goes wrong.",
  "surrounding_text": [
    {
      "block_id": "BLK-03",
      "text": "Service Levels. Availability targets are set out in Schedule A."
    }
  ],
  "source_references": [
    {
      "source_id": "SRC-001",
      "title": "Schedule A - Service Terms (placeholder)",
      "excerpt": "Remediation timelines must align with the agreed response window.",
      "version_or_hash": "sha256:placeholder"
    }
  ],
  "applicable_constraints": [
    "preserve_legal_meaning",
    "no_fabricated_citations",
    "highlight_missing_details"
  ],
  "context_timestamp": "2026-12-19T15:00:00Z",
  "version_identifiers": {
    "content_hash": "sha256:placeholder-version-hash",
    "block_revisions": {
      "BLK-04": 2
    }
  }
}
```
