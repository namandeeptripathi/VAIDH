# Assumptions and Open Decisions

Updated after auditing against the authoritative assignment pack (`assignment/Candidate_Pack(4).zip`).

## 1. Authoritative Assignment Source Files

All supplied files have been extracted and copied unchanged into `sample_data/`:
- `sample_data/README.md`
- `sample_data/seed_data.json`
- `sample_data/ai_cases.json`
- `sample_data/source_manifest.json`
- `sample_data/sources/` (9 original DOCX/PDF files — all SHA-256 hashes verified against `source_manifest.json`)

Reference documents from the pack remain in `assignment/extracted/Workspace_Assignment/` (`START_HERE.txt`, `Workspace_Assignment.pdf`).

## 2. Resolved Assumptions (From Authoritative Pack)

| Area | Resolution |
| --- | --- |
| Firms & Clients | `FIRM-A` = `Mehta & Rao Legal` (`CLIENT-SAHYADRI`, `CLIENT-ARAVALI`); `FIRM-B` = `Iyer & Menon Associates` (`CLIENT-MALABAR`). |
| Matter IDs | Exact IDs preserved: `A-ACQ-001` (`Sahyadri acquisition`), `A-RESTRICTED-002` (`Restricted review`), `B-MATTER-001` (`Separate supplier matter`). |
| User Emails & Roles | Exact emails (`maya@mehtarao.example`, `arjun@mehtarao.example`, `nisha@mehtarao.example`, `kabir@reviewer.example`, `leena@iyermenon.example`) and role names (`partner`, `editor`, `invited_reviewer`). |
| Source Replacement Rule | `SRC-AGREEMENT` v2 (`07_acquisition_agreement_v2.docx`) is staged as a replacement source (`import_stage = "staged_replacement"`) and must **not** silently overwrite v1 or redirect existing citations. |
| AI Demo Mode | `ai_cases.json` defines 8 behavioural cases (`NORMAL`, `DELAYED_RESULT`, `DUPLICATE_RESULT`, `CANCELLED`, `RETRY_OLD_REPLY`, `ACCESS_REMOVED`, `CONTEXT_REMOVED`, `FAILED`) for a single selected-text rewrite action. |
| Cross-Firm Error Non-Leakage | Cross-firm and unassigned access attempts return `404 Not Found` (`"Resource not found."`) so private matter/document existence and names are never leaked. |

## 3. Remaining Engineering Assumptions & Open Decisions

| ID | Area | Assumption / Open Choice |
| --- | --- | --- |
| A-01 | Local demo credentials | The assignment asks us to generate our own local passwords and document them in `README.md`. Local dev accounts use `VAIDH_DEMO_PASSWORD` (default in `.env.example` and `README.md`), hashed with Argon2id. Never reuse for real accounts. |
| A-02 | `invited_reviewer` firm membership | Kabir Das is seeded with `firm_id: "FIRM-A"` and `role: "invited_reviewer"` in `seed_data.json`. Derived into both `firm_memberships` and `matter_memberships` (scoped strictly to `A-ACQ-001`). |
| A-03 | Encryption at rest & key protection | **Not yet implemented in Milestone 1.** Task 01 requires encrypting stored private files and protecting keys with established libraries; this is planned for Milestone 2 when file upload/storage is implemented (do **not** claim encryption at rest until implemented and tested). |
| A-04 | Collaboration method (Task 03) | Choose between version-checked optimistic concurrency with explicit conflict resolution vs. a CRDT library (e.g., Yjs) before Milestone 3. |
| A-05 | SQLite vs. PostgreSQL | SQLite (`PRAGMA foreign_keys = ON`, WAL mode) is used for local evaluation with transactional merges in Milestone 4; verify atomic multi-table merge rollback/crash-recovery behaviour explicitly. |
| A-06 | Deliverable packaging | Remember to record the 3–4 minute demo video, handwrite the 10 scenario answers into one PDF, and exclude `.venv`, `node_modules`, `.next`, and real credentials from the submission ZIP. |
