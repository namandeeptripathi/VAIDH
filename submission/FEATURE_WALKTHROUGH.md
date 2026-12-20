# VAIDH — Feature Walkthrough (Six Evaluator Workflows)

This walkthrough guides an evaluator through VAIDH's six core workflows using the seeded fictional sample accounts and matters. All seeded accounts use `VAIDH_DEMO_PASSWORD` (default in `.env.example`: `vaidh-local-demo-pass`).

> **Note:** Sample agreements are fictional assessment data, not legal templates. For exact automated test evidence vs. browser-level verification status, see [TECHNICAL_DECISIONS_AND_LIMITATIONS.md](TECHNICAL_DECISIONS_AND_LIMITATIONS.md).

---

## Workflow 1 — Authentication & Workspace Access

- **Purpose:** Verify cookie-based authentication, matter visibility, RBAC enforcement, and cross-firm non-disclosure.
- **Users:** Maya Sen (`maya@mehtarao.example`, `partner` in `FIRM-A`), Nisha Verma (`nisha@mehtarao.example`, `editor` on `A-ACQ-001` only), Leena Shah (`leena@iyermenon.example`, `partner` in `FIRM-B`), Kabir Das (`kabir@reviewer.example`, `invited_reviewer` on `A-ACQ-001`).
- **Steps:**
  1. Open `http://localhost:3000/login` and sign in as **Maya Sen**. Confirm dashboard lists `A-ACQ-001` (*Sahyadri acquisition*) and `A-RESTRICTED-002` (*Restricted review*).
  2. Sign out and sign in as **Nisha Verma**. Confirm she sees `A-ACQ-001` and does **not** see `A-RESTRICTED-002`. Direct navigation or API request to `/api/v1/matters/A-RESTRICTED-002` returns `404 Resource not found.`.
  3. Sign in as **Leena Shah**. Confirm she sees only `B-MATTER-001` (*Separate supplier matter*) and cannot read or search `FIRM-A` documents.
  4. Sign in as **Kabir Das**. Confirm he can read/comment/search/download in `A-ACQ-001`, while write actions (upload/edit/branch/approve/merge) are disallowed (`403 Forbidden`).
- **Expected Outcome:** Strictly isolated workspaces with non-leaking `404` for cross-firm/unassigned access and `403` for role violations.
- **Caveat:** Local dev runs over HTTP (`Secure=false` cookie) and does not enforce login rate limiting.

---

## Workflow 2 — Source Document Upload, Preview & Editable Copy

- **Purpose:** Verify encrypted upload/storage, preview/download, authorized search, and non-destructive editable copy creation.
- **User Role Required:** `partner` or `editor` on `A-ACQ-001` (e.g., Maya Sen or Arjun Rao).
- **Steps:**
  1. Open `A-ACQ-001` (*Sahyadri acquisition*). Confirm imported source files appear, including `01_acquisition_agreement_v1.docx` (`active`) and `07_acquisition_agreement_v2.docx` (`staged_replacement`).
  2. Upload a valid `.pdf` or `.docx` (and optionally create/rename/move a nested folder). Confirm unsupported extensions or corrupt files are rejected.
  3. Preview a PDF (inline stream) or DOCX (structured JSON block preview — no unsafe HTML) and test download.
  4. Run a matter search query (including English and Hindi/Devanagari terms from `03_bilingual_client_note.docx`). Confirm results stay scoped strictly to authorized matters.
  5. Click **Create Editable Copy** on a source DOCX (e.g., `01_acquisition_agreement_v1.docx`).
- **Expected Outcome:** A separate `EditableDocument` is created with Revision 1 on the `main` branch; the original uploaded `Document` remains immutable and unchanged. Preview and download responses include `Cache-Control: no-store` and `X-Content-Type-Options: nosniff`.
- **Caveat:** `preview_document` records a metadata-only `document.previewed` audit event. Automated tests cover validation/encryption/preview APIs; browser PDF iframe rendering was not run under an automated browser suite.

---

## Workflow 3 — Editing, Saving & Immutable Revision History

- **Purpose:** Verify structured block editing, Hindi/UTF-8 preservation, immutable revision history, comments, source references, and optimistic concurrency.
- **User Role Required:** `partner` or `editor` to edit; `invited_reviewer` may only read and comment.
- **Steps:**
  1. Open the editable copy created in Workflow 2. Edit a paragraph block, enter a change summary, and save.
  2. Inspect the **Revision History** panel — confirm Revision 2 appears with author, timestamp, summary, and parent Revision 1.
  3. Add a block-anchored comment and a source reference linked to a source file in `A-ACQ-001` (e.g., `02_commercial_terms.pdf`). Resolve and reopen the comment.
  4. Open the same editable document in a second session (e.g., Arjun Rao) on Revision 1, edit, and attempt to save.
- **Expected Outcome:** Revisions are immutable and AES-256-GCM encrypted in SQLite; stale saves return `409 revision_conflict` with metadata about the newer head revision rather than silently overwriting changes.
- **Caveat:** Reviewers (`invited_reviewer`) can add/resolve comments but cannot edit blocks or create/delete source references.

---

## Workflow 4 — Branching, Review, Partner Approval & Three-Way Merge

- **Purpose:** Verify branch-isolated editing, partner-only approval bound to exact content hash, and atomic three-way merge.
- **User Roles Required:** `editor` or `partner` creates branches/edits/requests review (e.g., Arjun Rao); **only `partner`** can approve/reject reviews or execute merges (Maya Sen). `invited_reviewer` cannot edit, branch, request review, approve, or merge.
- **Steps:**
  1. In the **Branches / Reviews / Merge** panel, create a branch (e.g., `amendment-draft`) from the current `main` revision.
  2. Switch to the branch, edit a block, and save (creates a new revision on that branch only).
  3. Create and submit a review request targeting `main`. Add a review comment.
  4. Sign in as **Maya Sen (`partner`)**, preview the merge (resolve any conflicts explicitly if both `main` and the branch edited the same block), and record **Approve** (binds `resolved_content_sha256`).
  5. Execute the merge into `main`.
- **Expected Outcome:** A new two-parent merge `DocumentRevision` advances `main`, the source branch transitions to `merged`, the review transitions to `merged`, and an immutable `MergeRecord` is persisted. Subsequent saves, merges, or AI acceptances on the merged branch are rejected (`409 branch_not_active`). Any edit to a branch after approval automatically supersedes that prior approval.
- **Caveat:** Merge conflict resolution is block-granular (not character-level diffing).

---

## Workflow 5 — Realtime Collaboration & Tab-Scoped Offline Recovery

- **Purpose:** Verify metadata-only WebSocket sync, presence, live revocation, gap recovery, and in-memory offline save buffering.
- **User Roles Required:** Any two authorized members on `A-ACQ-001` (e.g., Arjun Rao and Maya Sen, plus optionally Kabir Das as `invited_reviewer`).
- **Steps:**
  1. Open the same editable document in two separate sessions. Confirm both appear in presence indicators; confirm Kabir Das (`invited_reviewer`) is always shown as `viewing` (read-only presence).
  2. Have one user save a revision, create a branch, add/resolve a comment, add/delete a reference, or update a review. Confirm the second session receives metadata-only invalidation events (`revision_saved`, `branch_created`, `comment_updated`, `reference_updated`, `review_updated`, `branch_merged`) and refreshes affected panels without overwriting unsaved edits.
  3. Disconnect/go offline while editing, attempt a save (buffered in memory with its `base_revision_id` and `idempotency_key`), then reconnect.
  4. Retry the save (or save as a new recovery branch if the remote head advanced).
  5. Revoke a collaborator's matter membership (or log out) as Maya Sen and confirm their WebSocket closes immediately.
- **Expected Outcome:** Metadata-only sync with zero legal content sent over WebSockets; duplicate retries replay cleanly without creating duplicate revisions; live revocation terminates WebSocket access immediately.
- **Caveat:** The offline buffer is strictly **in-memory for the lifetime of the open browser tab** (zero `localStorage`/`sessionStorage`/`IndexedDB`). It does **not** survive tab closure or browser crash. Automated multi-tab browser E2E was not performed; backend WS/sync/revocation and frontend `SyncEventTracker`/`InMemorySaveBuffer` logic are verified via automated tests.

---

## Workflow 6 — AI-Assisted Document Intelligence (Deterministic Local Prototype)

- **Purpose:** Verify matter-scoped AI instructions, deterministic rule-based actions, guardrails, attempt fencing, and human-approved acceptance/undo.
- **User Roles Required:** `partner`/`editor` can manage case instructions, run all actions (including `rewrite_text`), accept/reject/undo suggestions. `invited_reviewer` can run read-only actions (`summarize_document`, `identify_issues`, `compare_versions`), but cannot create `rewrite_text` requests or accept/reject/undo suggestions.
- **Steps:**
  1. Open the **AI Assistant** panel inside an editable document on `A-ACQ-001`.
  2. Add a matter-scoped case instruction, then verify deleting it succeeds cleanly (HTTP `204 No Content`, no JSON parse error).
  3. Run `summarize_document`, `identify_issues`, and `compare_versions` (e.g., comparing v1 and staged v2). Confirm missing vs. unknown fields are preserved (notice periods are never fabricated as `0 days`) and citations stay within the authorized context allowlist.
  4. Run `rewrite_text` on selected block(s). Review the proposed diff and either **Reject** or **Accept** it.
  5. After accepting, confirm a normal immutable `DocumentRevision` was created (superseding any prior branch approval). Optionally click **Undo** to append a reverting immutable revision.
- **Expected Outcome:** AI outputs never silently modify documents; all sensitive AI fields are AES-256-GCM encrypted in SQLite; all AI endpoints (including errors) return `Cache-Control: no-store`.
- **Caveat:** The provider (`local_deterministic`) is a **zero-network rule-based Python prototype, not a generative LLM**. Simulated delivery fields on `/deliver` are restricted to `development` and `test` environments.
