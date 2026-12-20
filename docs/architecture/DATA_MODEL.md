# Data Model

This document defines the full conceptual entity model for VAIDH and explicitly separates **Milestone 1 tables** (implemented now) from **later-milestone tables** (planned, not yet created in SQLite).

## 1. Milestone 1 Entities (Implemented)

Only the tables required for Milestone 1 authentication, multi-firm matter isolation, invitations, and auditability are created in the initial Alembic migration.

### `firms`
| Column | Type | Notes |
| --- | --- | --- |
| `id` | `String(64)` PK | e.g., `FIRM-A`, `FIRM-B` |
| `name` | `String(255)` | Non-null display name |
| `created_at` | `DateTime(tz)` | UTC creation timestamp |

### `users`
| Column | Type | Notes |
| --- | --- | --- |
| `id` | `String(64)` PK | e.g., `A-PARTNER`, `A-EDITOR-1` |
| `email` | `String(255)` UNIQUE | Indexed lowercase login identifier |
| `full_name` | `String(255)` | Display name |
| `password_hash` | `String(255)` | Argon2id hash (never returned by API) |
| `is_active` | `Boolean` | Allows immediate account deactivation |
| `created_at` | `DateTime(tz)` | UTC creation timestamp |

### `firm_memberships`
Associates a user with a firm and records their firm-level role.
| Column | Type | Notes |
| --- | --- | --- |
| `id` | `Integer` PK | Auto-increment |
| `firm_id` | `String(64)` FK → `firms.id` | ON DELETE CASCADE |
| `user_id` | `String(64)` FK → `users.id` | ON DELETE CASCADE |
| `role` | `String(32)` | `partner`, `member`, `invited_reviewer` |
| `status` | `String(32)` | `active` / `revoked` |
| `created_at` | `DateTime(tz)` | UTC creation timestamp |

Unique constraint: `(firm_id, user_id)`.

### `clients`
Minimal client entity owned by a firm.
| Column | Type | Notes |
| --- | --- | --- |
| `id` | `String(64)` PK | Stable identifier |
| `firm_id` | `String(64)` FK → `firms.id` | ON DELETE CASCADE |
| `name` | `String(255)` | Client display name |
| `created_at` | `DateTime(tz)` | UTC creation timestamp |

### `matters`
Legal matters scoped to a single firm (and optionally a client).
| Column | Type | Notes |
| --- | --- | --- |
| `id` | `String(64)` PK | e.g., `MATTER-SAHYADRI` |
| `firm_id` | `String(64)` FK → `firms.id` | Owning firm (enforces tenant boundary) |
| `client_id` | `String(64)` FK → `clients.id` | Nullable if unassigned |
| `name` | `String(255)` | e.g., `Sahyadri`, `Aravali`, `Malabar` |
| `description` | `Text` | Brief non-sensitive summary |
| `status` | `String(32)` | `active` / `archived` |
| `created_at` | `DateTime(tz)` | UTC creation timestamp |

### `matter_memberships`
Authoritative source for matter-level access and role.
| Column | Type | Notes |
| --- | --- | --- |
| `id` | `Integer` PK | Auto-increment |
| `matter_id` | `String(64)` FK → `matters.id` | ON DELETE CASCADE |
| `user_id` | `String(64)` FK → `users.id` | ON DELETE CASCADE |
| `role` | `String(32)` | `partner`, `editor`, `reviewer` |
| `status` | `String(32)` | `active` / `revoked` |
| `granted_by` | `String(64)` FK → `users.id` | Nullable for seeded rows |
| `created_at` | `DateTime(tz)` | UTC creation timestamp |

Unique constraint: `(matter_id, user_id)`.

### `invitations`
Single-use, expiring, firm- and matter-bound invitations.
| Column | Type | Notes |
| --- | --- | --- |
| `id` | `String(64)` PK | UUID |
| `firm_id` | `String(64)` FK → `firms.id` | Firm boundary enforced on accept |
| `matter_id` | `String(64)` FK → `matters.id` | Matter to grant access to |
| `invited_email` | `String(255)` | Lowercase email target |
| `role` | `String(32)` | `editor` or `reviewer` (partner requires explicit policy) |
| `token_hash` | `String(64)` UNIQUE | SHA-256 hash of raw token |
| `created_by` | `String(64)` FK → `users.id` | Inviting partner |
| `expires_at` | `DateTime(tz)` | Expiration timestamp (UTC) |
| `used_at` | `DateTime(tz)` | Nullable; set atomically on acceptance |
| `used_by` | `String(64)` FK → `users.id` | Nullable |
| `created_at` | `DateTime(tz)` | UTC creation timestamp |

### `sessions`
Server-side opaque sessions storing **only** hashed tokens.
| Column | Type | Notes |
| --- | --- | --- |
| `id` | `String(64)` PK | UUID |
| `user_id` | `String(64)` FK → `users.id` | ON DELETE CASCADE |
| `token_hash` | `String(64)` UNIQUE | SHA-256 hash of session cookie value |
| `expires_at` | `DateTime(tz)` | UTC expiry |
| `revoked_at` | `DateTime(tz)` | Nullable; set on logout or revocation |
| `created_at` | `DateTime(tz)` | UTC creation timestamp |

### `audit_events`
Append-only trail for security and workflow actions (never stores passwords, raw tokens, or confidential document text).
| Column | Type | Notes |
| --- | --- | --- |
| `id` | `Integer` PK | Auto-increment |
| `actor_user_id` | `String(64)` FK → `users.id` | Nullable for failed logins |
| `firm_id` | `String(64)` | Nullable context |
| `matter_id` | `String(64)` | Nullable context |
| `action` | `String(64)` | e.g., `auth.login.succeeded`, `matter.member.removed` |
| `target_type` | `String(64)` | Optional entity type |
| `target_id` | `String(128)` | Optional entity ID |
| `outcome` | `String(32)` | `allowed` / `denied` / `succeeded` / `failed` |
| `metadata_json` | `Text` | Non-sensitive structured metadata |
| `created_at` | `DateTime(tz)` | UTC timestamp |

---

## 2. Planned Entities (Not Implemented in Milestone 1)

These tables will be added via subsequent Alembic migrations when their corresponding milestones begin.

### Milestone 2 — Secure Document Workspace *(Implemented — migration `0002_documents_and_folders`)*
- **`folders`**: Nested folder tree per matter (`id`, `firm_id`, `matter_id`, `parent_id`, `name`, `created_by`, `created_at`, `updated_at`).
- **`documents`**: Encrypted document metadata, checksums, provenance, and encrypted search index (`id`, `firm_id`, `matter_id`, `folder_id`, `original_filename`, `display_name`, `storage_key`, `declared_mime_type`, `detected_mime_type`, `detected_file_type`, `size_bytes`, `sha256_checksum`, `encryption_algorithm`, `encryption_key_id`, `encryption_nonce_b64`, `status`, `source_id`, `source_revision`, `replaces_source_revision`, `source_relative_path`, `extraction_status`, `extracted_text_ciphertext_b64`, `extracted_text_nonce_b64`, `extracted_text_key_id`, `extraction_error`, `uploaded_by`, `created_at`, `updated_at`). Unique constraint on `(matter_id, source_id, source_revision)`. Plaintext `extracted_text` was removed in migration `0003_encrypt_extracted_text`.

### Milestone 3 — Document Editor, Immutable Revisions, Comments & References *(Implemented — migration `0004_editor_and_revisions`)*
- **`editable_documents`**: Logical editable legal document scoped to a firm/matter, optionally seeded from an immutable `documents` row (`id`, `firm_id`, `matter_id`, `source_document_id`, `title`, `status`, `current_revision_id`, `current_revision_number`, `created_by`, `created_at`, `updated_at`).
- **`document_revisions`**: **Immutable** encrypted snapshots of structured block content (`id`, `editable_document_id`, `firm_id`, `matter_id`, `revision_number`, `parent_revision_id`, `author_id`, `change_summary`, `content_sha256`, `block_count`, `content_ciphertext_b64`, `content_nonce_b64`, `content_key_id`, `encryption_algorithm`, `idempotency_key`, `metadata_json`, `created_at`). Protected by a SQLite `BEFORE UPDATE` trigger, unique `(editable_document_id, revision_number)`, and unique `(editable_document_id, idempotency_key)`.
- **`document_comments`**: Revision- and optional block-anchored comments with AES-256-GCM encrypted bodies (`id`, `editable_document_id`, `firm_id`, `matter_id`, `revision_id`, `block_id`, `author_id`, `body_ciphertext_b64`, `body_nonce_b64`, `body_key_id`, `encryption_algorithm`, `status`, `resolved_by`, `resolved_at`, `created_at`, `updated_at`).
- **`document_references`**: Links from an editable document revision/block to an immutable source `documents` row in the same matter (`id`, `editable_document_id`, `firm_id`, `matter_id`, `revision_id`, `block_id`, `source_document_id`, `source_location`, `note_ciphertext_b64`, `note_nonce_b64`, `note_key_id`, `encryption_algorithm`, `created_by`, `created_at`).

### Later Milestones — Collaboration, Branching & Merge *(Planned — not yet implemented)*
- **`branches`**: Named working line for an editable document (`id`, `editable_document_id`, `name`, `base_revision_id`, `head_revision_id`, `status`, `created_by`, `created_at`).
- **`review_requests`**: Request to review/merge a branch head into a target branch (`id`, `editable_document_id`, `source_branch_id`, `target_branch_id`, `source_revision_id`, `requested_by`, `status`, `created_at`).
- **`approvals`**: Explicit partner decision linked to a `review_request` and exact `source_revision_id` (`id`, `review_request_id`, `reviewer_id`, `decision`, `note`, `decided_at`).

### Milestone 4 — AI Assistance & Human Review
- **`ai_requests`**: Tracks user-initiated AI actions with context identifiers (`id`, `firm_id`, `matter_id`, `document_id`, `version_id`, `branch_id`, `user_id`, `action`, `status`, `idempotency_key`, `created_at`).
- **`ai_attempts`**: Tracks individual execution attempts/retries, prompt version, provider name, validation outcome, and latency (`id`, `ai_request_id`, `attempt_number`, `prompt_version`, `status`, `error_code`, `created_at`).
- **`ai_suggestions`**: Structured, immutable AI output waiting for human review (`id`, `ai_request_id`, `base_version_id`, `target_block_ids_json`, `payload_json`, `status`, `decided_by`, `decided_at`, `applied_version_id`).

---

## 3. Entity Relationship Diagram (Conceptual)

```mermaid
erDiagram
    FIRMS ||--o{ FIRM_MEMBERSHIPS : has
    USERS ||--o{ FIRM_MEMBERSHIPS : belongs_to
    FIRMS ||--o{ CLIENTS : owns
    FIRMS ||--o{ MATTERS : owns
    CLIENTS ||--o{ MATTERS : associated_with
    MATTERS ||--o{ MATTER_MEMBERSHIPS : grants
    USERS ||--o{ MATTER_MEMBERSHIPS : holds
    MATTERS ||--o{ INVITATIONS : scopes
    USERS ||--o{ SESSIONS : owns
    USERS ||--o{ AUDIT_EVENTS : triggers
```
