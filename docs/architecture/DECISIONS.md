# Architectural Decisions

This log records key design choices, rationale, trade-offs, and known limitations for VAIDH.

## ADR-001: SQLite with Foreign Keys & Transactions for Local Evaluation
- **Decision**: Use SQLite via SQLAlchemy 2.x with `PRAGMA foreign_keys = ON` and Alembic migrations for local development and evaluation.
- **Rationale**:
  - Zero external services required; evaluators can clone, migrate, seed, and run tests in seconds.
  - Supports ACID transactions and relational constraints sufficient for Milestone 1–4 workloads.
  - SQLAlchemy 2.x ORM + Alembic keep the schema portable to PostgreSQL for future deployment.
- **Trade-offs / Limitations**:
  - Single-writer concurrency ceiling under heavy concurrent write load.
  - No native row-level security (mitigated by centralized backend authorization).
  - No encryption at rest on the local `.db` file (explicitly documented; do not claim otherwise).

## ADR-002: Backend-Enforced, Deny-by-Default Authorization
- **Decision**: Centralize all authorization decisions in `backend/app/security/authorization.py`. Every protected endpoint authenticates the caller and checks live database rows for active firm membership, active matter membership, and role permission on every request.
- **Rationale**:
  - Frontend visibility is strictly UX; never a security boundary.
  - Avoiding embedded role claims in stateless JWTs guarantees that removing a user's membership or deactivating an account immediately revokes access on the next request.
- **Trade-offs / Limitations**:
  - Slightly more DB reads per request (negligible on local SQLite / indexed Postgres).

## ADR-003: Opaque Server-Side Sessions with Hashed Tokens
- **Decision**: Use CSPRNG opaque session tokens (`secrets.token_urlsafe(32)`) sent in `HttpOnly`, `SameSite=Lax` cookies, storing only their SHA-256 hash in the `sessions` table.
- **Rationale**:
  - Immune to XSS token exfiltration via `localStorage` or `document.cookie`.
  - Simple, reliable server-side revocation on logout.
  - Hashing tokens protects active sessions if a read-only copy of the database is leaked.
- **Trade-offs / Limitations**:
  - Requires CORS `allow_credentials=True` with an explicit frontend origin (never `*`).
  - CSRF protection relies on `SameSite=Lax` plus explicit origin/content-type handling; a dedicated CSRF token can be added if cross-site deployments are introduced.

## ADR-004: Argon2id Password Hashing
- **Decision**: Hash passwords using `argon2-cffi` (Argon2id).
- **Rationale**: Current industry standard resistant to GPU/ASIC brute-force attacks.
- **Trade-offs / Limitations**: Higher CPU/memory cost per login, which is desirable for security.

## ADR-005: Non-Leaking Cross-Firm & Unassigned Access Denials
- **Decision**: Enforce active firm membership and active matter membership before checking role permissions. Callers who lack active membership for a matter receive `404 Not Found` (`"Resource not found."`) while the denial is logged in `audit_events`. Active matter members lacking permission for a specific role action (e.g., `invited_reviewer` attempting edit, or `editor` attempting approve/merge) receive `403 Forbidden`.
- **Rationale**: Directly satisfies the assignment requirement to avoid leaking private matter/document names or existence through error responses, while keeping role-permission failures clear for authorized team members.

## ADR-006: Immutable Document Versions *(Milestone 2+)*
- **Decision**: Every save or branch merge writes a new immutable `document_versions` row rather than mutating content in place.
- **Rationale**:
  - Legal documents require an unforgeable audit trail, exact version diffs, and reliable rollback.
  - Prevents lost updates and makes AI suggestion staleness checks exact (compare `base_version_id` / block revision).
- **Trade-offs / Limitations**: Higher storage growth over time compared to in-place updates (acceptable for text/JSON legal drafts).

## ADR-007: AI Suggestions Separate from Document Changes *(Milestone 4+)*
- **Decision**: AI outputs are stored as structured `ai_suggestions` records and never mutate document versions directly. Acceptance requires an explicit human action that rechecks permissions and version freshness, then writes via the ordinary validated document-save path.
- **Rationale**:
  - Preserves legal accountability and human control.
  - Eliminates silent overwrites and makes every AI-assisted edit auditable and idempotent.

## ADR-008: Real-Time Layer as Non-Authoritative *(Milestone 3+)*
- **Decision**: WebSocket/SSE channels will only broadcast change notifications and presence, never serve as the source of truth for document content or permissions.
- **Rationale**: Prevents split-brain state, simplifies reconnection recovery, and keeps transactional integrity inside SQLite/SQLAlchemy.

## ADR-009: Scope Discipline in Milestone 1
- **Decision**: Implement only Milestone 1 database tables (`firms`, `users`, `firm_memberships`, `clients`, `matters`, `matter_memberships`, `invitations`, `sessions`, `audit_events`). Defer document, branch, review, and AI tables to Milestones 2 and 4.
- **Rationale**: Avoids speculative, untested schema bloat and keeps Milestone 1 focused, clean, and fully verified.

## ADR-010: Separate Editable Working Documents from Immutable Uploaded Originals *(Milestone 3)*
- **Decision**: Keep `documents` (Milestone 2) strictly for immutable encrypted uploaded/imported source files. Introduce `editable_documents` (with optional `source_document_id` FK) and `document_revisions` for structured legal editing.
- **Rationale**:
  - Guarantees that editing never mutates or overwrites original imported agreements (`01_acquisition_agreement_v1.docx`, etc.).
  - Preserves source provenance and keeps later source-replacement citations pinned to the exact original file.
  - Allows future milestones to add `branches` pointing into `document_revisions` without rewriting existing history.

## ADR-011: Structured Block Content with Stable `block_id`s *(Milestone 3)*
- **Decision**: Represent editable document content as a validated JSON document `{ "blocks": [{ "block_id", "kind", "level", "text", "runs?" }] }` where `kind` is `heading`, `paragraph`, `bullet_item`, or `numbered_item`.
- **Rationale**:
  - Preserves headings, paragraphs, lists, inline bold/italic runs, and Hindi/Devanagari UTF-8 text without unsafe HTML.
  - Stable `block_id` values support comment anchoring, document-linked references, and future three-way clause merges and AI suggestions.
  - Canonical JSON SHA-256 (`content_sha256`) ensures deterministic integrity verification and idempotency checks.

## ADR-012: Encrypted Immutable Revisions with Optimistic Concurrency and Idempotency *(Milestone 3)*
- **Decision**:
  - Store each revision's structured content encrypted at rest in SQLite (`AES-256-GCM`, fresh 96-bit nonce, AAD `document_revision:{revision_id}:{editable_document_id}:{matter_id}:{firm_id}`).
  - Encrypt comment bodies (`document_comment:{comment_id}:...`) and reference notes (`document_reference:{ref_id}:...`) with purpose-bound AAD as well — zero plaintext legal text in SQLite.
  - Enforce immutability via API design (no update/delete endpoints for revisions) **and** a SQLite `BEFORE UPDATE` trigger on `document_revisions`.
  - Enforce optimistic concurrency via required `base_revision_id` and atomic conditional `UPDATE` (`WHERE id = :doc_id AND current_revision_id = :base_revision_id`), returning `409 Conflict` with non-sensitive metadata on stale saves.
  - Support client-supplied `idempotency_key` unique per `(editable_document_id, idempotency_key)` so retried saves return the original revision without duplicating it.
- **Trade-offs / Limitations**:
  - Does not auto-merge concurrent edits (explicit conflict resolution is left to later milestones).
  - Real-time broadcast, offline queue persistence, branching, merging, and AI suggestions are intentionally deferred to Milestones 4+.

## ADR-013: Branching, Review Workflow & Deterministic Three-Way Block Merge *(Milestone 4)*
- **Decision**:
  - Model branches in `document_branches` with a default `main` branch automatically created for every editable document, case-insensitive unique branch names per document, immutable `base_revision_id`, and CAS-updated `head_revision_id`.
  - Extend `document_revisions` with nullable `branch_id` and `second_parent_revision_id` so merge commits form a true two-parent DAG for accurate lowest-common-ancestor (LCA) lookup on subsequent merges.
  - Refuse automatic merging whenever the common ancestor is missing or ambiguous (multiple incomparable minimal common ancestors in criss-cross DAGs).
  - Perform three-way merges at block granularity using stable `block_id`s, detecting `same_block_edit`, `delete_vs_edit`, and `reorder_conflict`, while preserving concurrent insertions at the same anchor deterministically (`target` insertions followed by `source` insertions, never discarding either side).
  - Bind review approvals (`review_approvals`) and review requests (`review_requests`) to exact `(source_revision_id, target_revision_id)`. Saving a new revision on a branch automatically supersedes prior `approved` reviews for that branch so old approvals can never silently authorize newer revisions.
  - Encrypt `review_comments.body`, `review_approvals.note`, and `merge_records.resolution` using AES-256-GCM with fresh 96-bit nonces and purpose-bound AAD (`review_comment:...`, `review_approval_note:...`, `merge_resolution:...`).
  - Reinforce immutability with SQLite `BEFORE UPDATE` triggers on `review_approvals` and `merge_records` alongside `document_revisions`.
  - Execute merges atomically in a single DB transaction (merged revision + conditional CAS target branch head update + default doc head sync + source branch `merged` + review `merged` + encrypted `merge_records` + audit event) with client-supplied `idempotency_key` protection.
- **Trade-offs / Limitations**:
  - Conflict resolution operates at block granularity rather than character-level diffs.
  - Approvals verify exact source/target revision IDs and unique LCA; if a conflict resolution is modified by a user, the partner executes the merge with that explicit resolution payload (stored encrypted in `merge_records`).
  - Real-time collaboration, offline sync, and AI execution are intentionally deferred to subsequent milestones.
