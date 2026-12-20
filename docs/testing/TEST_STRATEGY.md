# Test Strategy

## Milestone 1 Automated Tests (`backend/tests/`)

Run with `pytest` from `backend/` using an isolated temporary SQLite database per test suite run so developer state is never corrupted.

| Area | Coverage |
| --- | --- |
| Health | `GET /api/v1/health` returns `200` and DB connectivity status |
| Authentication | Valid login, invalid password, unknown user, logout revokes session, `/me` rejects unauthenticated |
| Matter visibility | Seeded users see strictly their authorized matters (`Maya`/`Arjun`: Sahyadri & Aravali; `Nisha`/`Kabir`: Sahyadri; `Leena`: Malabar) |
| Cross-firm isolation | `Leena` (`FIRM-B`) denied access to `FIRM-A` matters; `FIRM-A` users denied `Malabar` |
| Same-firm isolation | `Nisha` and `Kabir` denied `Aravali` |
| Role enforcement | Reviewer denied edit/approve/merge; Editor denied approve/merge/member management; Partner allowed |
| Live revocation | Removing a matter membership immediately revokes access on the next request |
| Invitations | Expired invitation rejected; single-use enforced; cross-firm invitation acceptance rejected |
| Seed/reset | Repeated seeding is idempotent; reset cleanly restores seeded state |

## Milestone 2 Automated Tests (Added)

| Area | Coverage |
| --- | --- |
| Encrypted storage (`test_storage.py`) | AES-256-GCM round-trip, ciphertext != plaintext, no plaintext on disk, wrong key rejected, tampered ciphertext/AAD rejected, checksum mismatch rejected, path traversal rejected |
| Source import (`test_import_sources.py`) | Manifest SHA-256 validation, tampered hash rejected, encrypted DB import (8 active + 1 staged v2), idempotent re-run |
| Files & folders (`test_documents.py`) | Valid PDF/DOCX upload, collision-safe naming, invalid/empty/corrupt/oversized rejection, nested folders, rename, move, cycle prevention, cross-matter move denial, non-empty delete protection |
| Document-level security (`test_document_security.py`) | Actual imported docs across Maya, Arjun, Nisha, Kabir, Leena by ID, preview, download, search, folder/rename mutation, and post-revocation denial |

## Planned Test Suites
- **Milestone 3**: Rich document editing, DOCX round-trip export, comments, review table, WebSocket/SSE authorization, offline recovery.
- **Milestone 4**: Immutable versions, 3-way merge, atomic transactions, and AI `ai_cases.json` evaluation.
