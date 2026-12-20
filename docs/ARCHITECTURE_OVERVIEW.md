# VAIDH — Architecture Overview

This document describes the **implemented** architecture and data flows of VAIDH across Milestones 1–7.

---

## 1. High-Level System Architecture

```mermaid
flowchart LR
    Browser["Browser (Next.js 15 / React 19)"]
    API["FastAPI Backend (/api/v1)"]
    AuthZ["AuthorizationService (deny-by-default)"]
    WS["WebSocket Endpoint & RealtimeHub (in-memory)"]
    AI["Local Deterministic AI Engine (AIServiceProtocol)"]
    DB[("SQLite (WAL, FK=ON, Alembic 0001-0008)")]
    Store[("Encrypted Private Storage (~/.vaidh/storage/)")]

    Browser -- "REST JSON + HttpOnly Cookie" --> API
    Browser -- "Metadata-only WS + Cookie + Origin" --> WS
    API --> AuthZ
    WS --> AuthZ
    AuthZ --> DB
    API --> DB
    API -- "AES-256-GCM blobs" --> Store
    API -- "Context Allowlist + Guardrails" --> AI
    API -- "Post-commit notify + live auth_check" --> WS
```

### Layer Responsibilities

- **Frontend (`frontend/`):** Next.js 15 App Router UI communicating strictly via `frontend/src/lib/api.ts` (`credentials: "include"`, `cache: "no-store"`) and `frontend/src/hooks/useDocumentRealtime.ts`. Performs no authoritative authorization and stores no legal content in browser storage.
- **Backend (`backend/app/`):** FastAPI REST routers (`health`, `auth`, `matters`, `documents`, `editor`, `branching`, `ai`) and WebSocket route (`realtime/ws.py`), centralized `AuthorizationService`, service layer (`storage`, `validation`, `extraction`, `workspace`, `editor`, `branching`, `merge`, `ai_workflow`), and SQLAlchemy 2.x ORM.
- **Persistence:** SQLite (`PRAGMA foreign_keys = ON`, WAL mode, `busy_timeout = 5000`) for relational metadata and AES-256-GCM encrypted text columns; private local filesystem (`VAIDH_STORAGE_ROOT`) for AES-256-GCM encrypted uploaded/imported file blobs.
- **External Key Material:** 32-byte AES-256-GCM key loaded from `VAIDH_STORAGE_KEY_B64` or `VAIDH_STORAGE_KEY_FILE` (`~/.vaidh/vaidh_storage.key`, mode `0600`) outside the repository.

---

## 2. Authentication & Authorization Flow

1. **Login (`POST /api/v1/auth/login`):** Verifies email and Argon2id password hash, creates a `sessions` row storing only the SHA-256 hash of a 256-bit CSPRNG token, sets an `HttpOnly` + `SameSite=Lax` cookie, and logs an audit event.
2. **Request Auth:** Every protected endpoint resolves the cookie token against `sessions` (checking `revoked_at`, `expires_at`, and `users.is_active`).
3. **Authorization (`AuthorizationService.require_matter_action`):** Always checks live DB rows in order:
   - Active `firm_memberships` matching the matter's `firm_id`.
   - Active `matter_memberships` for the matter.
   - Explicit action permission in `ROLE_PERMISSIONS` (`partner`, `editor`, `invited_reviewer`).
   - Missing firm/matter membership returns `404 Not Found` (`"Resource not found."`); insufficient role returns `403 Forbidden`.
4. **Logout / Revocation:** Marks `sessions.revoked_at` or `matter_memberships.status = "revoked"`, commits, and immediately disconnects matching sockets in `RealtimeHub`.

---

## 3. Documents, Encryption, Extraction & Search

- **Upload (`POST /api/v1/matters/{matter_id}/documents`):** Validates `.pdf`/`.docx` extension, magic bytes, PDF/DOCX structure, uncompressed archive size (50 MiB limit), and compression ratio (100x limit above 1 MiB). Normalizes filenames and generates collision-safe display names.
- **Storage & Extraction:** Encrypts original bytes with AES-256-GCM (fresh 96-bit nonce, random UUID filename, AAD `{document_id}:{matter_id}:{firm_id}`). Extracts text via `pypdf`/`python-docx` and encrypts it into `documents.extracted_text_ciphertext_b64` with purpose-bound AAD (`extracted_text:...`). If DB commit fails, the encrypted blob is deleted as compensation.
- **Preview & Download:** Rechecks permissions, decrypts in memory, verifies SHA-256, logs `document.previewed` / `document.downloaded` audit events, and returns `Cache-Control: no-store`, `X-Content-Type-Options: nosniff`, and RFC 5987 `Content-Disposition` (stripping CR/LF/quotes/backslashes and emitting `filename*=UTF-8''...` for non-ASCII names). DOCX previews return structured JSON blocks instead of inline HTML.
- **Authorized Search:** Queries **only** documents belonging to matters where the caller holds active firm + matter membership, decrypts extracted text strictly in memory, and returns safe snippets.

---

## 4. Editable Documents, Revisions, Branching & Three-Way Merge

```mermaid
flowchart TD
    Source["Immutable Source Document (documents)"]
    Doc["Editable Document (editable_documents, sync_seq)"]
    Main["main branch (head_revision_id)"]
    Feat["feature branch (base_revision_id -> head_revision_id)"]
    Rev["Review Request (bound to exact source/target revisions)"]
    Approve["Partner Approval (ReviewApproval, resolved_content_sha256)"]
    Merge["Three-Way Merge (MergeRecord + 2-parent DocumentRevision)"]

    Source -- "Create editable copy" --> Doc
    Doc --> Main
    Main -- "Create branch" --> Feat
    Feat -- "Edit & CAS save" --> Rev
    Rev -- "Submit & partner approve" --> Approve
    Approve -- "Atomic CAS merge" --> Merge
    Merge --> Main
```

- **Separation of concerns:** Uploaded/imported originals (`documents`) are immutable. Working drafts live in `editable_documents` (with optional `source_document_id`) and store structured block JSON (`block_id`, `kind`, `level`, `text`, optional `runs`) in `document_revisions`.
- **Immutability:** SQLAlchemy `before_update` listeners prevent updates to `DocumentRevision`, `ReviewApproval`, and `MergeRecord`.
- **Concurrency & Idempotency:** Saves (`save_revision`, `save_branch_revision`) compute document-wide monotonic `revision_number`, enforce `base_revision_id` and `DocumentBranch.status == "active"` via atomic conditional `UPDATE` (CAS), and replay identical `idempotency_key` retries safely (rejecting mismatched payloads with `409 idempotency_key_mismatch`).
- **Three-Way Merge:** Uses lowest common ancestor (LCA) across the two-parent DAG, refusing missing or ambiguous ancestors. Merges at block granularity, preserving concurrent insertions deterministically and requiring explicit resolution of conflicts. Partner approval binds to `resolved_content_sha256`; any branch edit supersedes prior approvals.

---

## 5. Realtime Collaboration & Offline Recovery

- **WebSocket (`WS /api/v1/ws/editable-documents/{editable_document_id}`):**
  - Requires exact `Origin == VAIDH_FRONTEND_ORIGIN` (CSWSH protection).
  - Authenticates session cookie and live `READ` permission **before** `accept()`.
  - Strictly metadata-only envelopes (`extra="forbid"`) — never transmits legal text, comment bodies, reference notes, or prompts.
  - Emits sequenced events (`revision_saved`, `branch_created`, `branch_merged`, `comment_updated`, `reference_updated`, `review_updated`) using `editable_documents.sync_seq` bumped inside the mutation transaction and published **only after commit**.
  - Re-verifies live DB auth on `ping`, `sync`, `presence_update`, and before delivering every mutation or presence broadcast.
  - Forces `invited_reviewer` presence to `viewing`.
- **Frontend Sync (`useDocumentRealtime.ts` + `SyncEventTracker`):** Tracks seen `event_id`s and monotonic `sync_seq`, drops duplicates/stale events, detects sequence gaps (`sync_required`), and refreshes metadata (including `reviewRefreshTick` for `BranchReviewMergePanel`) without overwriting dirty editor blocks.
- **Offline Recovery (`InMemorySaveBuffer`):** Retains unsaved blocks, `base_revision_id`, and `idempotency_key` strictly in memory while the tab remains open. Supports retry with the same idempotency key or saving as a new recovery branch. Intentionally does **not** persist across tab closure or browser crash.

---

## 6. AI Request Lifecycle (Deterministic Local Prototype)

- **Provider:** Zero-network deterministic Python rule engine (`local_deterministic`) behind `AIServiceProtocol`. No generative LLM, model downloads, or external egress.
- **Actions:** `rewrite_text` (requires `EDIT`), `summarize_document`, `identify_issues`, `compare_versions` (allow `READ`).
- **Pipeline:** Builds matter-scoped context with allowlisted `source_id`/`block_id`s → validates output against strict Pydantic v2 schemas and guardrails (no unverified citations, no fabricated `0 days` notice period, prompt-injection patterns flagged as inert data) → stores encrypted `AISuggestion` separate from `EditableDocument`.
- **Safety & Fencing:** Per-request `AIAttempt` fencing blocks stale/retried late replies; cancelled/terminal requests reject deliveries; simulated reply fields on `/deliver` are blocked outside `development`/`test`.
- **Human Control:** Acceptance rechecks live `EDIT` permission, context freshness, and branch head/status (`DocumentBranch.status == "active"`), then writes a normal immutable `DocumentRevision` (superseding prior approvals). Undo creates a new reverting revision. All AI endpoints (success and error) emit `Cache-Control: no-store`.

---

## 7. Database Schema & Migrations

Alembic manages a single linear migration chain (`0001_initial_schema` → `0008_ai_intelligence`, 26 tables total):

| Migration | Scope |
| --- | --- |
| `0001_initial_schema` | `firms`, `users`, `firm_memberships`, `clients`, `matters`, `matter_memberships`, `invitations`, `sessions`, `audit_events` |
| `0002_documents_and_folders` | `folders`, `documents` |
| `0003_encrypt_extracted_text` | Migrates plaintext extracted text to AES-256-GCM columns and sanitizes SQLite pages |
| `0004_editor_and_revisions` | `editable_documents`, `document_revisions`, `document_comments`, `document_references` |
| `0005_branches_reviews_merges` | `document_branches`, `review_requests`, `review_comments`, `review_approvals`, `merge_records` |
| `0006_m4_corrective_integrity` | Adds `resolved_content_sha256` and `resolution_sha256` integrity bindings |
| `0007_realtime_sync_seq` | Adds monotonic `editable_documents.sync_seq` |
| `0008_ai_intelligence` | `ai_case_instructions`, `ai_requests`, `ai_attempts`, `ai_suggestions`, `ai_feedback` |
