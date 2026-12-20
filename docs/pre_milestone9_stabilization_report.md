# VAIDH — Pre-Milestone 9 Stabilization Audit Report (Milestones 1–8)

## 1. Executive Summary & Overall Verdict

**Verdict: `CONDITIONAL`**

An evidence-based stabilization audit of the VAIDH codebase (Milestones 1–8) was executed before starting Milestone 9.

- **No Critical defects** were found in security, authorization, encryption, revision immutability, branching/merge, realtime, or AI guardrails.
- **1 High defect** and **3 Medium defects** were identified, fixed with minimal surgical edits, and verified with 5 new regression tests.
- **All automated backend and frontend suites pass** (`109` backend pytest passed, `16` frontend unit tests passed, `tsc --noEmit` passed, `next build` passed, clean base-to-head Alembic migration `0001`–`0008` verified, live DB integrity verified read-only).
- **Why `CONDITIONAL` (not `READY`):** Automated browser-level multi-tab E2E verification (Phase 6) could **not** be executed because Chrome DevTools remote debugging was unavailable in this environment (`ENOENT: /Users/apple/Library/Application Support/Google/Chrome/DevToolsActivePort`). Per audit constraints, no browser test results were fabricated. Once a manual or Chrome-enabled browser walkthrough of the 8 user-visible flows is completed, the project will be ready for Milestone 9.

No Milestone 9 work, UI/UX redesign, broad refactoring, or Git commits were performed. The user's live `backend/vaidh.db` and `~/.vaidh/storage` were never modified or reset.

---

## 2. Baseline Results (Before Fixes)

| Check | Result |
| --- | --- |
| Git status | Clean repo root with all files untracked (`??`); no existing commits modified. |
| Alembic head | Single head: `0008_ai_intelligence` (`0001` → `0008`, linear chain). |
| Live DB integrity (read-only) | `PRAGMA foreign_key_check = []`, `PRAGMA integrity_check = [('ok',)]`, `alembic_version = [('0008_ai_intelligence',)]`. |
| Encryption key file | `~/.vaidh/vaidh_storage.key` exists outside repo, mode `0600` (44 bytes base64). |
| Backend pytest | **104 passed**, 15 warnings (23.35s). |
| Frontend unit tests | **16 passed**, 0 failed (7 suites). |
| Frontend typecheck (`tsc --noEmit`) | Passed (exit 0). |
| Frontend production build (`next build`) | Passed (exit 0; verified no concurrent Next.js dev server on ports 3000/8000). |
| Clean migration + repeatable seed (isolated temp DB) | Passed (`0001` → `0008`, double `python -m app.seed` idempotent: 2 firms, 3 clients, 5 users, 3 matters, 5 firm memberships, 7 matter memberships, `fk_check = []`, `integrity = ok`). |
| Missing encryption key behavior | Passed — raises `StorageError` cleanly without leaking secrets. |
| Submission hygiene & docs | 14/14 `.env.example` vars documented in `docs/SETUP_AND_EVALUATION.md`; 17/17 internal markdown links valid; `submission/` matches canonical docs with 0 diffs and contains only 7 `.md` files. |

---

## 3. Findings by Severity

### High

- **`STAB-01` (Fixed) — Broken `IntegrityError` handlers referencing undefined variables in AI cancel/retry**
  - **Locations:** `backend/app/services/ai_workflow.py` — `cancel_ai_request()` and `retry_ai_request()`
  - **Issue:** Copy-pasted `except IntegrityError:` blocks referenced undefined local variables (`idempotency_key`, `matter_id`, `editable_doc`, `action`) and attempted to `return existing, True` (wrong return type for both functions).
  - **Impact:** If `db.commit()` raised `IntegrityError` during cancellation or retry, both endpoints would crash with an unhandled `NameError` (HTTP 500) instead of rolling back cleanly and returning `409 Conflict`.
  - **Fix:** Replaced both broken `except IntegrityError:` blocks with `db.rollback()` and `raise HTTPException(status_code=409, detail={"code": "ai_request_conflict", "message": "Concurrent request conflict; please retry."})`.

### Medium

- **`STAB-02` (Fixed) — Non-atomic branch head update & missing active-branch guard in `undo_ai_suggestion`**
  - **Location:** `backend/app/services/ai_workflow.py` — `undo_ai_suggestion()`
  - **Issue:** Unlike `accept_ai_suggestion()` and `save_branch_revision()`, `undo_ai_suggestion()` did not check `branch.status == "active"`, updated `branch.head_revision_id` directly instead of using an atomic compare-and-swap (`UPDATE ... WHERE head_revision_id == sug.applied_revision_id AND status == 'active'`), and did not catch `IntegrityError` on `db.flush()` for duplicate `idempotency_key`.
  - **Impact:** Undoing an accepted AI suggestion on a merged/archived branch or during a concurrent write could corrupt branch head consistency or raise an unhandled `IntegrityError`.
  - **Fix:** Added explicit `branch.status != "active"` → `409 branch_not_active` guard, wrapped `db.flush()` in `except IntegrityError` → `409 ai_idempotency_conflict`, and replaced direct field mutation with an atomic CAS `UPDATE` on `DocumentBranch`.

- **`STAB-03` (Fixed) — `decide_review` idempotent replay omitted `resolved_content_sha256` validation and response field**
  - **Location:** `backend/app/api/branching.py` — `decide_review()`
  - **Issue:** On an idempotent replay matching `idempotency_key`, the handler did not verify `existing.resolved_content_sha256 != payload.expected_resolved_content_sha256` (when provided), and omitted `resolved_content_sha256=existing.resolved_content_sha256` when constructing the returned `ReviewApprovalItem`.
  - **Impact:** Retrying a review decision with the same `idempotency_key` and a different content hash returned `200 OK` instead of `409 idempotency_key_mismatch`, and legitimate replays dropped the bound content hash (`None`).
  - **Fix:** Added `resolved_content_sha256` comparison to the replay mismatch check and populated `resolved_content_sha256=existing.resolved_content_sha256` in the returned `ReviewApprovalItem`.

- **`STAB-04` (Fixed) — Missing `Cache-Control: no-store` on search endpoints returning decrypted text snippets**
  - **Location:** `backend/app/api/documents.py` — `search_matter_documents()` and `search_authorized_documents()`
  - **Evidence (live HTTP smoke check):** `GET /api/v1/matters/A-ACQ-001/search?q=Agreement` returned HTTP `200` with `cache-control: None`.
  - **Impact:** Decrypted snippets of confidential legal documents could be cached by intermediaries or browsers, inconsistent with `preview_document`, `download_document`, editor, branching, and AI endpoints.
  - **Fix:** Set `response.headers["Cache-Control"] = "no-store"` on both search endpoints.

### Low / Informational (Not Modified)

- **`INFO-01`:** `backend/app/main.py` exception handlers set `Cache-Control: no-store` only on AI paths (`/ai/`), not on all sensitive API error responses.
- **`INFO-02`:** `backend/app/api/editor.py` (`create_comment` / `_set_comment_status`) calls `decrypt_revision_content()` without a local `try/except (StorageError, StorageIntegrityError, ValueError)`. Unhandled errors still return a sanitized 500 JSON response via `main.py`.
- **`INFO-03`:** `backend/app/api/documents.py` (`list_matter_workspace` / `get_document_metadata`) do not set `Cache-Control: no-store`.
- **`INFO-04`:** Legacy Milestone 1 `501` auth-guard routes (`edit-check`, `approve-check`, `merge-check`) remain in `backend/app/api/matters.py` as compatibility/test guards (documented in Milestone 8).
- **`INFO-05`:** `docs/security/SECURITY_BASELINE.md` and `docs/architecture/DECISIONS.md` remain historical records superseded by Milestone 8 canonical evaluator documentation.

---

## 4. Files Changed & Exact Fixes

1. `backend/app/services/ai_workflow.py` (`STAB-01`, `STAB-02`)
   - Fixed `IntegrityError` handling in `cancel_ai_request()` and `retry_ai_request()`.
   - Added active-branch guard, `IntegrityError` handling on `db.flush()`, and atomic CAS `UPDATE` on `DocumentBranch` in `undo_ai_suggestion()`.
2. `backend/app/api/branching.py` (`STAB-03`)
   - Added `resolved_content_sha256` validation and response field on `decide_review()` idempotent replay.
3. `backend/app/api/documents.py` (`STAB-04`)
   - Added `Cache-Control: no-store` to `search_matter_documents()` and `search_authorized_documents()`.
4. `backend/tests/test_pre_m9_stabilization.py` (New regression tests)
   - Added 5 tests covering all 4 fixed defects.

---

## 5. Regression Tests Added

File: `backend/tests/test_pre_m9_stabilization.py`

1. `test_stab01_cancel_and_retry_handle_integrity_error_without_name_error` — Simulates `IntegrityError` on commit for both `cancel_ai_request` and `retry_ai_request` and asserts `409 ai_request_conflict` (no `NameError`).
2. `test_stab02_undo_ai_suggestion_rejects_inactive_branch` — Marks a branch `merged` and asserts `undo_ai_suggestion` returns `409 branch_not_active` without altering `main`.
3. `test_stab02_undo_ai_suggestion_handles_duplicate_idempotency_key` — Reuses an existing accept `idempotency_key` for undo and asserts clean `409 ai_idempotency_conflict`.
4. `test_stab03_decide_review_replay_preserves_and_validates_content_hash` — Verifies idempotent replay preserves `resolved_content_sha256` and rejects a mismatched hash with `409 idempotency_key_mismatch`.
5. `test_stab04_search_endpoints_set_no_store_cache_control` — Asserts both matter-scoped and global search return `Cache-Control: no-store`.

---

## 6. Post-Fix Verification Results

| Check | Result |
| --- | --- |
| Backend pytest (full suite) | **109 passed**, 15 warnings (25.37s) — up from 104 baseline (+5 new regression tests). |
| Frontend unit tests (`npm test`) | **16 passed**, 0 failed (7 suites, 154.9ms). |
| Frontend typecheck (`npm run typecheck`) | Passed (exit 0). |
| Frontend production build (`npm run build`) | Passed (exit 0). |
| Live HTTP smoke check (isolated DB copy) | Passed before fix verification: FE `/login` `200`, FE `/dashboard` `200`, `/api/v1/health` `200`, login `200` (`HttpOnly` cookie set), `/api/v1/matters` isolated to `['A-RESTRICTED-002', 'A-ACQ-001']`, cross-firm matter `404`, logout `200`, `/api/v1/auth/me` after logout `401`. |

*Note on AI prototype:* Confirmed `local_deterministic` in `backend/app/ai/providers/local_deterministic.py` is a deterministic local rule-based Python prototype, not a generative LLM.

---

## 7. Browser-Level Verification & Limitations

Automated browser-level verification (Phase 6) was attempted via the browser subagent against an isolated copy of the database (`localhost:3000` / `127.0.0.1:8000`).

**Result:** **Blocked / Not Executed.**  
Exact error:
```
Could not connect to Chrome. Check if Chrome is running and remote debugging is enabled by going to chrome://inspect/#remote-debugging.
Cause: Could not find DevToolsActivePort for chrome at /Users/apple/Library/Application Support/Google/Chrome/DevToolsActivePort
Cause: ENOENT: no such file or directory, open '/Users/apple/Library/Application Support/Google/Chrome/DevToolsActivePort'
```

Therefore, **no claims are made** regarding live browser rendering, PDF/DOCX modal interaction in Chrome, two-tab live WebSocket synchronization in a real browser, or offline/reconnect UI recovery in a real browser. Offline save recovery remains **strictly in-memory for the lifetime of an open tab** (does not survive tab closure or browser crash).

---

## 8. Remaining Known Risks

- **No automated browser E2E run** yet (see Section 7).
- **`RealtimeHub` is single-process in-memory** (not synchronized across multiple workers).
- **In-memory offline buffer** does not survive tab closure, reload, or browser crash.
- **SQLite file is not full-database encrypted** (sensitive text columns and uploaded file blobs are AES-256-GCM encrypted with purpose-bound AAD).
- **No auth endpoint rate limiting** or local TLS termination.
- **Warnings (non-blocking):** `StarletteDeprecationWarning` (`httpx` vs `httpx2`) and Alembic `path_separator` deprecation warning.

---

## 9. Readiness for Milestone 9

- **Backend, security, data integrity, merge, realtime protocol, AI guardrails, migrations, and documentation:** Verified and stabilized with no known Critical/High/Medium defects remaining.
- **Overall readiness:** **`CONDITIONAL`** pending one live browser-level walkthrough (with Chrome remote debugging enabled or manual QA) of the 8 UI flows listed in Phase 6 before beginning Milestone 9.
