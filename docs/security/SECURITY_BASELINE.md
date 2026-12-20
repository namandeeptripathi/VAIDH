# Security Baseline

## Implemented in Milestone 1
- **Password hashing**: Argon2id via `argon2-cffi`.
- **Session tokens**: 256-bit random tokens (`secrets.token_urlsafe(32)`); only SHA-256 hashes stored in `sessions`.
- **Cookies**: `HttpOnly`, `SameSite=Lax`, configurable `Secure` flag for HTTPS deployments.
- **Authorization**: Centralized `AuthorizationService` checking live `firm_memberships`, `matter_memberships`, and role permissions (`partner`, `editor`, `invited_reviewer`) on every protected request (deny by default).
- **Non-leaking error responses**: Callers without active firm + matter membership receive `404 Not Found` (`"Resource not found."`) so private matter/document existence and names are not leaked.
- **Invitations**: Firm- and matter-scoped, time-limited, single-use, hashed token storage; cannot grant cross-firm access.
- **CORS**: Restricted to explicit `VAIDH_FRONTEND_ORIGIN` (`http://localhost:3000` by default).
- **Audit logging**: Records auth events, membership changes, invitation usage, and denied access attempts without logging passwords, tokens, or document text.
- **Browser storage**: No session tokens or legal content stored in `localStorage` or `sessionStorage`.
- **Source integrity**: `backend/app/import_sources.py` validates `sample_data/source_manifest.json` SHA-256 hashes and blocks path traversal.

## Complete Role Permission Matrix (Authoritative Backend Policy)

| Action | `partner` | `editor` | `invited_reviewer` | Unassigned / Cross-Firm |
| --- | :---: | :---: | :---: | :---: |
| `matter.read` (view matter, docs, preview) | Allow | Allow | Allow | Deny (`404`) |
| `matter.comment` | Allow | Allow | Allow | Deny (`404`) |
| `matter.download` | Allow | Allow | Allow | Deny (`404`) |
| `matter.search` (case-scoped only) | Allow | Allow | Allow | Deny (`404`) |
| `matter.upload` (upload / folders / move / rename) | Allow | Allow | Deny (`403`) | Deny (`404`) |
| `matter.edit` | Allow | Allow | Deny (`403`) | Deny (`404`) |
| `matter.branch.create` | Allow | Allow | Deny (`403`) | Deny (`404`) |
| `matter.review.request` | Allow | Allow | Deny (`403`) | Deny (`404`) |
| `matter.approve` (partner with current access only) | Allow | Deny (`403`) | Deny (`403`) | Deny (`404`) |
| `matter.merge` | Allow | Deny (`403`) | Deny (`403`) | Deny (`404`) |
| `matter.members.manage` (roles, remove, invite) | Allow | Deny (`403`) | Deny (`403`) | Deny (`404`) |

> Note: Removing access cannot erase a file that a user has already downloaded locally.

## Implemented in Milestone 2
- **Encrypted private file storage**: AES-256-GCM via `cryptography` with fresh 96-bit random nonces, random UUID storage keys, and AAD bound to `{document_id}:{matter_id}:{firm_id}`.
- **Key management**: Encryption key lives outside the repository (`VAIDH_STORAGE_KEY_B64` or `~/.vaidh/vaidh_storage.key` with mode `0600`). Never logged or stored in SQLite.
- **Upload validation**: Extension allowlist (`.pdf`, `.docx`), magic-byte/structure verification (never trusts browser MIME type), max size check (10 MiB default), empty/corrupt rejection, filename normalization, and collision-safe display names.
- **Authorized preview & download**: Recheck permissions on every request; no public static URLs; safe `Content-Disposition`, `X-Content-Type-Options: nosniff`, and `Cache-Control: no-store` headers. DOCX preview returns structured JSON blocks (no unsafe inline HTML).
- **Authorized search**: Pre-filters by active firm + matter memberships BEFORE matching document names or extracted text.
- **Document-level non-leakage**: Cross-firm/unassigned access to document IDs, preview URLs, download URLs, folders, and search returns non-leaking `404` / empty results.

## Not Yet Implemented / Limitations
- **Encrypted extracted text index (migration `0003_encrypt_extracted_text`)**: Plaintext `extracted_text` column removed. Upgrading an existing revision-`0002` database encrypts existing non-empty `extracted_text` rows in memory with AES-256-GCM (`extracted_text_ciphertext_b64`, `extracted_text_nonce_b64`, `extracted_text_key_id`, AAD `extracted_text:{document_id}:{matter_id}:{firm_id}`), fails closed if no key is configured, and then runs `PRAGMA secure_delete = ON`, `VACUUM`, and `PRAGMA wal_checkpoint(TRUNCATE)` via `alembic/env.py` outside the transaction to zero freed pages and truncate WAL files.
- **SQLite migration limitations**: `VACUUM` uses a temporary copy during rebuild; SQLite cannot erase pre-existing backups, OS swap files, APFS/CoW filesystem snapshots, or SSD wear-leveling remnants. Remove any manual pre-migration plaintext backups separately.
- **SQLite database file encryption**: The SQLite metadata file (`vaidh.db`) itself is **not** full-database encrypted (filenames, firm/client/matter names, user emails, and audit metadata remain plaintext). Private file blobs and extracted document body text **are** AES-256-GCM encrypted at rest. (In production, add full-disk/DB encryption + KMS/HSM for key management.)
- **Live session/WS revocation & pending offline writes**: Scheduled for Milestone 3 alongside WebSocket/SSE implementation.
- **Rate limiting / account lockout**: Not yet implemented.
- **TLS termination**: Not configured in local dev server.
