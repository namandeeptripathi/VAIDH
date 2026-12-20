# VAIDH — Implementation Roadmap & Traceability Matrix (`PLAN.md`)

**Deadline:** 23 December 2026, 11:00 AM IST  
**Authoritative Source:** `assignment/Candidate_Pack(4).zip` (`Workspace_Assignment.pdf`, `START_HERE.txt`, `sample_data/*`).

## Current Status

- **Milestone 1 (Foundation & Audit Corrections):** Complete for identity, firm/matter isolation, session auth, invitations, source manifest verification, AI specs/prompts, minimal frontend, and foundation tests.
- **Milestones 2–5:** Not yet started. No requirement below is marked complete merely because it is documented.

---

## Requirements Traceability Table (Tasks 01–05 + End-to-End Check)

### Task 01 — Workspace for firms and cases

| Requirement | Current Implementation | Evidence or Test | Missing Work | Planned Milestone |
| --- | --- | --- | --- | :---: |
| Login, firms, clients, cases, authoritative seed | Implemented with Argon2id, HttpOnly+SameSite cookies, hashed sessions, exact `seed_data.json` IDs | `test_auth.py`, `test_seed.py`, `python -m app.seed --reset` | Document-level seed import (actual rows for 8 initial docs) | M1 done (docs M2) |
| Partner / editor / invited_reviewer permission matrix | Centralized in `AuthorizationService` (`partner`, `editor`, `invited_reviewer`) | `test_authorization.py` (matter-level + `edit-check`/`approve-check`/`merge-check` guards) | Enforce across real document, folder, branch, review, merge, and WS endpoints | M1 foundation / M2–M4 |
| Expiring, single-use invitations scoped to firm/matter | Implemented with SHA-256 token hash, expiry check, single-use check, cross-firm block | `test_invitations.py` (3 tests passing) | Frontend UI for sending/accepting invitations | M1 backend / M2 UI |
| Non-leaking error responses | Cross-firm and unassigned matter access return `404 Resource not found.` | `test_authorization.py` (`test_cross_firm_access_denied`, `test_same_firm_unassigned_matter_denied`) | Verify on document IDs, preview links, and search once implemented | M1 matter-level / M2 docs |
| Authoritative source manifest & SHA-256 verification | `backend/app/import_sources.py` validates `source_manifest.json`, SHA-256 hashes, and separates initial vs. staged v2 | `test_import_sources.py`, `python -m app.import_sources` | Persist imported originals into encrypted storage & DB rows | M1 verify / M2 import |
| Upload, nested folders, move, rename | Not implemented | None | Folder tree table, upload API, move/rename endpoints + UI | M2 |
| File type and size validation | Not implemented | None | Allowlist (`.docx`, `.pdf`), MIME/signature check, max size limits + tests | M2 |
| Case-scoped search, preview, authorised download | Not implemented | None | Server-side authorized search, inline PDF preview, authorised download | M2 |
| Encrypt stored private files & protect keys | Not implemented | None | Established library (e.g. `cryptography` AES-GCM/Fernet), env-protected key handling, round-trip & tampering tests | M2 |
| Case view: documents, team, branches, reviews, activity | Partial: firm, matter, role, permissions, and active members only | Frontend `/matters/[matterId]` build passes | Documents, folders, branches, review requests, and recent activity feed | M2–M4 |
| Role changes & live revocation (open tabs / reconnecting) | Backend membership revocation takes effect on next request | `test_authorization.py::test_removed_membership_immediately_revokes_access` | Role-change endpoint/UI; block live WS updates & offline pending writes on reconnect | M1 revocation / M3 live |
| Document-level denied-read tests (Aravali, Malabar, Sahyadri) | Not implemented (no document records exist yet) | Matter-level checks only | Run denied-read tests using actual imported document IDs, preview URLs, and search | M2 |

### Task 02 — Evidence-linked document editor

| Requirement | Current Implementation | Evidence or Test | Missing Work | Planned Milestone |
| --- | --- | --- | --- | :---: |
| Formatting & autosave | Not implemented | None | Structured block editor, formatting toolbar, backend autosave | M2 |
| DOCX import/export preserving headings, lists, bold, italic, Hindi | Not implemented | None | Round-trip test with `03_bilingual_client_note.docx` | M2 |
| PDF preview & side-by-side source viewer | Not implemented | None | Authorized PDF preview + source pane | M2 |
| Comments anchored to doc/branch/version/location (resolve/reopen) | Not implemented | None | Comment threads, move resilience, unresolved marker when deleted | M2 |
| Review table (Effective date, Liability cap, Notice period; conflicts & unknown) | Documented only | None | Extraction/demo table, lawyer corrections labelled separately, source links & "Older version"/"Source unavailable" | M2 |
| Preserve originals on `SRC-AGREEMENT` v2 replacement | Staged in `import_sources.py` (`staged_replacement`) | `test_import_sources.py` | Runtime replacement flow keeping v1 citations pinned | M2 |

### Task 03 — Real-time editing and recovery

| Requirement | Current Implementation | Evidence or Test | Missing Work | Planned Milestone |
| --- | --- | --- | --- | :---: |
| Live edits, presence, Saved/Saving/Offline states | Not implemented | None | WebSocket/SSE channel + branch-scoped presence & sync state | M3 |
| Offline concurrent edit handling (no silent overwrite) | Not implemented | None | Conflict detection / CRDT or optimistic concurrency + resolution UI | M3 |
| Lost "Saved" reply, idempotent retry, survive restart | Not implemented | None | Idempotency keys, persisted revisions, restart verification | M3 |
| Offline edit rejected after access revocation | Not implemented | None | Reconnect auth check blocking reads/writes/live updates with clear message | M3 |
| Propagation timing measurement in README | Not implemented | None | Measure and record one edit-to-peer latency result | M3 |

### Task 04 — Git-style revision and merge engine

| Requirement | Current Implementation | Evidence or Test | Missing Work | Planned Milestone |
| --- | --- | --- | --- | :---: |
| Immutable versions, branches, restore-as-new-version | Documented only (`DATA_MODEL.md`, `DECISIONS.md`) | None | ORM tables, migrations, APIs, UI, immutability tests | M4 |
| Three-way clause comparison & conflict resolution | Not implemented | None | Shared-ancestor lookup, clause diff, conflict UI retaining comments | M4 |
| Review states (`Draft`, `In Review`, `Changes Requested`, `Approved`, `Merged`) | Not implemented | None | State machine, partner-only approval bound to exact branch versions + combined text | M4 |
| Stale approval/preview rejection & idempotent approve/merge | Not implemented | None | Rejection tests after branch change, duplicate request idempotency | M4 |
| Atomic all-or-nothing merge surviving backend interruption | Not implemented | None | Single DB transaction covering merged version, parent links, approval & history + crash test | M4 |

### Task 05 — AI suggestions, agent UI and context

| Requirement | Current Implementation | Evidence or Test | Missing Work | Planned Milestone |
| --- | --- | --- | --- | :---: |
| Selected-text rewrite action with demo mode (no model/API keys) | Specified in `docs/ai/` + prompt templates + `AIServiceProtocol` stub | `test_seed.py::test_prompt_templates_load_with_versions` | Executable AI demo service using `ai_cases.json` | M4 |
| Accept / reject / undo creating normal revision | Documented only | None | `ai_requests`, `ai_attempts`, `ai_suggestions` tables & endpoints | M4 |
| States: queued, running, failed, waiting_for_review, completed, cancelled | Documented only | None | State machine, progress UI, cancel/retry/feedback | M4 |
| Case-specific context store (correct/delete, isolated per case) | Documented only | None | Context records + `CONTEXT_REMOVED` invalidation | M4 |
| All 8 `ai_cases.json` behavioural checks | Listed in `docs/ai/AI_EVALUATION.md` | None | Automated tests for `NORMAL`, `DELAYED_RESULT`, `DUPLICATE_RESULT`, `CANCELLED`, `RETRY_OLD_REPLY`, `ACCESS_REMOVED`, `CONTEXT_REMOVED`, `FAILED` | M4 |

### Connected End-to-End Check & Submission Deliverables

| Requirement | Current Implementation | Missing Work | Planned Milestone |
| --- | --- | --- | :---: |
| 5-step connected workflow (edit → branch/comment → approve/stale/merge → late AI/revoke → restart recovery) | Not implemented | Implement and record repeatable steps/tests | M5 |
| Clean fresh-copy setup & local demo credentials | Foundation runnable via README | Re-verify after all tasks complete | M5 |
| 3–4 minute demo video & 10 handwritten answers PDF | Not started | Candidate deliverable before 23 Dec 2026, 11:00 AM IST | M5 |
