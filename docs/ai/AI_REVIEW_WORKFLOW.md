# AI Review Workflow (`AI_REVIEW_WORKFLOW.md`)

## 1. Lifecycle State Machine

Primary happy path:

`queued → running → waiting_for_review → accepted | rejected`

Additional terminal and transitional states:
- `retrying`: Transient provider/validation failure eligible for bounded retry (tracked in `ai_attempts`).
- `failed`: Unrecoverable execution or schema-validation error after max retries.
- `cancelled`: Explicitly cancelled by the requester or authorized partner before completion.
- `stale`: Marked when the referenced `base_document_version_id` or target block revision is no longer current.

```mermaid
stateDiagram-v2
    [*] --> queued
    queued --> running
    queued --> cancelled
    running --> waiting_for_review
    running --> retrying
    running --> failed
    running --> cancelled
    retrying --> running
    retrying --> failed
    waiting_for_review --> accepted
    waiting_for_review --> rejected
    waiting_for_review --> stale
    waiting_for_review --> cancelled
```

## 2. Mandatory Acceptance Rules

1. **A suggestion is not a document edit.** Creating or storing an `ai_suggestion` does not alter any document version.
2. **Explicit human acceptance is required.** Only an authenticated user with edit permission on the matter (`partner` or `editor`) may accept a suggestion. Reviewers (`reviewer`) may view/comment but cannot accept edits.
3. **Recheck authorization on acceptance.** Re-verify active `firm_memberships`, active `matter_memberships`, and role permission at the exact moment of acceptance.
4. **Verify freshness.** Confirm that `document_version_id` and target `block_revisions` still match the suggestion's `base_version_id`.
5. **Reject stale suggestions.** If the document or target block has changed since the suggestion was generated, transition the suggestion to `stale` and return `409 Conflict`—never overwrite newer edits.
6. **Use the standard document-save path.** Accepting a suggestion writes a new immutable `document_versions` row inside the same validated transaction logic used for ordinary human edits.
7. **Full auditability.** Record both acceptance and rejection decisions in `audit_events` with `actor_user_id`, `suggestion_id`, `base_version_id`, and (if accepted) `applied_version_id`.
8. **Idempotency.** Duplicate acceptance requests carrying the same suggestion ID (or idempotency key) must return the original acceptance outcome without creating duplicate document versions.
