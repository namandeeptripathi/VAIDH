# VAIDH — Technical Decisions, Trade-Offs & Limitations

This document summarizes VAIDH's key engineering trade-offs, links to the historical ADRs in [docs/architecture/DECISIONS.md](architecture/DECISIONS.md), and clearly separates verified behavior from known prototype limitations.

---

## 1. Key Architectural Decisions & Rationale

| Area | Decision | Trade-Off / Rationale | Reference |
| --- | --- | --- | --- |
| **Database** | SQLite (WAL, `PRAGMA foreign_keys = ON`) + SQLAlchemy 2.x + Alembic | Zero external services for local evaluation; portable ORM/migrations for future PostgreSQL migration. Single-writer ceiling under heavy concurrent writes. | `ADR-001` |
| **Authorization** | Centralized deny-by-default `AuthorizationService` querying live DB rows | Immediate revocation on membership removal; no stale JWT role claims. Slightly more DB reads per request. | `ADR-002`, `ADR-005` |
| **Sessions & Passwords** | Argon2id + opaque 256-bit tokens (SHA-256 hashed in DB) in `HttpOnly`, `SameSite=Lax` cookies | Resistant to XSS token theft and easy server-side revocation. Requires explicit CORS origin and `SameSite` care. | `ADR-003`, `ADR-004` |
| **Document Separation** | Immutable uploaded originals (`documents`) separate from editable drafts (`editable_documents`) | Source agreements and provenance citations are never mutated by editing. | `ADR-010` |
| **Revision & Block Model** | Structured JSON blocks with stable `block_id`s, AES-256-GCM encrypted immutable revisions, CAS + `idempotency_key` | Supports Hindi/UTF-8, safe rendering without raw HTML, comment anchoring, and deterministic merge/AI diffs. Higher storage growth than in-place updates. | `ADR-006`, `ADR-011`, `ADR-012` |
| **Branching & 3-Way Merge** | Named branches, two-parent DAG, LCA check, block-level 3-way merge, partner approval bound to `resolved_content_sha256` | Refuses ambiguous criss-cross merges and stale approvals; guarantees explicit conflict resolution. Block granularity rather than character-level diffs. | `ADR-013` |
| **Realtime Sync** | Non-authoritative metadata-only WebSocket via in-memory `RealtimeHub` behind `RealtimeBroker` protocol | Prevents split-brain document state and keeps plaintext off WebSockets. Single-process only until backed by an external pub/sub broker. | `ADR-008` |
| **Offline Recovery** | Strictly in-memory `InMemorySaveBuffer` preserving `base_revision_id` and `idempotency_key` | Zero legal content written to `localStorage`/`sessionStorage`/`IndexedDB`. Does **not** survive tab closure or browser crash. | M5 design |
| **AI Assistance** | Deterministic local Python rule engine (`local_deterministic`) behind `AIServiceProtocol` with human-in-the-loop review | Zero network egress, zero API keys, deterministic tests, strict allowlist/schema guardrails. Rule-based prototype — **not** a generative LLM. | `ADR-007`, [docs/ai/](ai/) |
| **Testing Strategy** | Pytest + FastAPI `TestClient` (isolated temp SQLite + encrypted storage) and Node `--experimental-strip-types --test` | Fast, deterministic, repeatable verification covering authz, encryption, migrations, merges, WS revocation, and AI lifecycle. | [docs/testing/TEST_STRATEGY.md](testing/TEST_STRATEGY.md) |

---

## 2. Verification Status Breakdown

### Implemented & Verified (Automated)
- **Backend pytest suite:** `104 passed`, `0 failed` (15 pre-existing Starlette/Alembic deprecation warnings).
- **Frontend unit tests (`npm test`):** `16 passed`, `0 failed` (`api.test.ts`, `mergeApproval.test.ts`, `realtime.test.ts`).
- **Frontend typecheck (`npm run typecheck`):** Passed (`0` errors).
- **Frontend production build (`npm run build`):** Passed (6/6 static pages generated, executed with no concurrent dev server).
- **Alembic migrations:** Clean `0001_initial_schema` → `0008_ai_intelligence (head)` on fresh temp DB (26 tables, single head, `PRAGMA foreign_key_check = []`) and intact live `backend/vaidh.db`.
- **Database reset (`seed.py --reset`):** Verified on populated M1–M6 tables with `PRAGMA foreign_keys = ON` (including child-first deletion of self-referential `DocumentRevision` rows).
- **Security hardening:** `204 No Content` deletion handling, `Cache-Control: no-store` on AI success & error responses, CAS `status == "active"` guards, idempotent replay on `IntegrityError`, live WS recipient auth checks, atomic invitation acceptance, DOCX zip-bomb/ratio validation, RFC 5987 `Content-Disposition`, `document.previewed` audit event, and safe global `422`/`500` JSON handlers.
- **Browser storage / XSS scan:** Zero occurrences of `localStorage`, `sessionStorage`, `IndexedDB`, or `dangerouslySetInnerHTML` in `frontend/src/` code.

### Implemented but Not Browser-E2E Verified
- Live multi-tab browser rendering of real-time presence, comments, references, and review/merge panel updates (`reviewRefreshTick`).
- Inline PDF iframe preview rendering inside the browser modal.
- End-to-end click interaction for deleting an AI case instruction in `AIAssistantPanel`.
- Simulated browser offline/online transition UI workflow.

### Known Prototype Limitations
- **Deterministic local AI engine:** Rule-based Python prototype (`local_deterministic`), not a generative LLM.
- **Single-process `RealtimeHub`:** Does not broadcast across multiple backend workers/replicas.
- **Tab-lifetime offline buffer:** Pending unsaved edits are lost on tab closure or browser crash.
- **SQLite metadata file:** Sensitive text columns and file blobs are AES-256-GCM encrypted, while non-sensitive metadata (IDs, filenames, firm/matter names, emails, audit metadata) remains plaintext; SQLite itself is not full-database encrypted.
- **No auth rate limiting / account lockout** and **no TLS termination** in the local dev server.
- **No multithreaded DB lock stress tests:** Competing invitation and idempotency checks were verified sequentially via API tests.
- **Search scalability:** In-memory decryption of authorized extracted text per search query is O(N) over the caller's authorized documents.
- **Legacy M1 stub routes:** `edit-check`, `approve-check`, and `merge-check` remain in `backend/app/api/matters.py` as documented compatibility/auth-guard routes covered by `test_authorization.py`.
- **Unexposed backend AI helpers:** `patchAIInstruction`, `addAIFeedback`, and `getAIRequest` exist on the backend API without dedicated wrappers/UI controls in `frontend/src/lib/api.ts`.

### Future Improvements (Production Hardening)
- Replace SQLite with PostgreSQL (+ connection pooling, optional RLS, full-disk/DB encryption) and manage keys via KMS/HSM.
- Implement `RealtimeBroker` on Redis or PostgreSQL LISTEN/NOTIFY for multi-worker scaling.
- Add rate limiting, account lockout, TLS termination (`Secure=true` cookies), and optional CSRF tokens for cross-site deployments.
- Add automated Playwright browser E2E tests and multi-threaded concurrency stress tests.
- Optionally integrate a vetted generative LLM behind `AIServiceProtocol` while keeping existing guardrails, allowlists, encryption, and human-review requirements unchanged.
- Append ADRs for Milestone 5 (`RealtimeHub` & `InMemorySaveBuffer`) and Milestone 6 (local deterministic AI engine) to `docs/architecture/DECISIONS.md` if continuing long-term engineering records.
