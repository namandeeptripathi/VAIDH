# Revision Model, Save Protocol & Conflict Behaviour (Milestone 3)

## 1. Separation from Immutable Uploaded Originals
- Uploaded/imported source files remain stored in `documents` and encrypted AES-256-GCM blobs on disk.
- Editing **never** modifies or overwrites an uploaded original.
- Creating an editable copy (`POST /api/v1/documents/{document_id}/editable-copy`) creates a separate `editable_documents` record with `source_document_id` pointing to the immutable source file and initializes Revision `1` inside `document_revisions`.

## 2. Structured Block Content
Content is stored as a deterministic JSON structure (UTF-8, preserving English and Hindi/Devanagari verbatim):

```json
{
  "blocks": [
    {
      "block_id": "blk_001_a1b2c3d4",
      "kind": "heading | paragraph | bullet_item | numbered_item",
      "level": 2,
      "text": "1. Effective date"
    }
  ]
}
```

- `block_id` values must be unique within a revision and remain stable across edits and reordering to support comment anchoring, source references, and future merges/AI suggestions.
- `content_sha256` is computed over canonical JSON (`sort_keys=True`, `ensure_ascii=False`, `separators=(",", ":")`).

## 3. Immutable Encrypted Revisions
Each save writes a new `document_revisions` row:
- Unique `(editable_document_id, revision_number)` (monotonic: `1, 2, 3, ...`).
- `parent_revision_id` points to the exact revision the save was based on (`null` for Revision `1`).
- Encrypted with **AES-256-GCM**, fresh 96-bit CSPRNG nonce, and AAD:
  `document_revision:{revision_id}:{editable_document_id}:{matter_id}:{firm_id}`.
- Comment bodies and reference notes are likewise AES-256-GCM encrypted with purpose-bound AAD (`document_comment:...`, `document_reference:...`).
- Immutability is enforced by API design (no update/delete endpoints for revisions), an ORM `before_update` listener, and a SQLite `BEFORE UPDATE` trigger (`trg_document_revisions_immutable`).

## 4. Save Protocol & Optimistic Concurrency
`POST /api/v1/editable-documents/{editable_document_id}/revisions` requires:
- `base_revision_id`
- `content` (validated structured blocks)
- `change_summary` (non-sensitive summary)
- `idempotency_key` (optional on API, always supplied by the frontend per save attempt)

Execution flow (single SQLAlchemy transaction):
1. Authenticate session and recheck active firm membership + active matter membership + `MatterAction.EDIT` (`partner`/`editor`; `invited_reviewer` → `403`, cross-firm/unassigned → `404`).
2. **Idempotency check**: if `(editable_document_id, idempotency_key)` already exists:
   - Matching `parent_revision_id` and `content_sha256` → return `200 OK` with `replayed: true` (no duplicate revision).
   - Different payload → return `409 Conflict` (`idempotency_key_mismatch`).
3. Validate `base_revision_id` belongs to the document.
4. **Optimistic concurrency check**: reject if `current_revision_id != base_revision_id`, returning `409 Conflict` (`revision_conflict`).
5. Encrypt content, insert new `document_revisions` row, and execute atomic conditional compare-and-swap:
   `UPDATE editable_documents SET current_revision_id = :new_id, current_revision_number = :new_num WHERE id = :doc_id AND current_revision_id = :base_revision_id`.
   If `rowcount != 1`, roll back and return `409 Conflict` (`revision_conflict`).

## 5. Conflict Response
On stale save, the backend returns HTTP `409`:

```json
{
  "error": {
    "code": "revision_conflict",
    "message": "Document has been updated since you opened this revision.",
    "conflict": {
      "base_revision_id": "...",
      "current_revision_id": "...",
      "current_revision_number": 2,
      "current_author_id": "A-EDITOR-1",
      "current_author_name": "Arjun Rao",
      "current_updated_at": "2026-12-19T..."
    }
  }
}
```

No confidential document content is included in the conflict payload or audit logs. The frontend preserves the user's unsaved edits in memory (never in `localStorage`/`sessionStorage`) and offers read-only inspection or explicit reload of the latest revision. No automatic merge is performed in Milestone 3.
