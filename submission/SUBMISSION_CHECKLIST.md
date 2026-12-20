# VAIDH — Submission Checklist

> **Canonical Source Note:** Root `README.md` and `docs/*.md` are the **canonical** documentation sources. Files in `submission/` are exact curated copies prepared for evaluator convenience so both locations stay aligned. Do not edit `submission/` independently — edit the canonical files and re-copy.

## Package Contents

- [x] `submission/README.md` (copy of root `README.md`)
- [x] `submission/SETUP_AND_EVALUATION.md` (copy of `docs/SETUP_AND_EVALUATION.md`)
- [x] `submission/ARCHITECTURE_OVERVIEW.md` (copy of `docs/ARCHITECTURE_OVERVIEW.md`)
- [x] `submission/SECURITY_AND_ENGINEERING.md` (copy of `docs/SECURITY_AND_ENGINEERING.md`)
- [x] `submission/FEATURE_WALKTHROUGH.md` (copy of `docs/FEATURE_WALKTHROUGH.md`)
- [x] `submission/TECHNICAL_DECISIONS_AND_LIMITATIONS.md` (copy of `docs/TECHNICAL_DECISIONS_AND_LIMITATIONS.md`)
- [x] `submission/SUBMISSION_CHECKLIST.md`

## Evaluator Readiness Checklist

- [x] **Required source files present** in the repository (`backend/`, `frontend/`, `sample_data/`, `scripts/`, `docs/`).
- [x] **Setup instructions checked** against actual `backend/pyproject.toml`, `frontend/package.json`, `alembic.ini`, and CLI modules (`app.seed`, `app.import_sources`, `app.services.storage`).
- [x] **Environment example included** (`.env.example` at repo root; all variable names match `backend/app/config.py` and `frontend/src/lib/api.ts`).
- [x] **Migrations and seed instructions documented** (`alembic upgrade head`, `python -m app.seed`, `python -m app.seed --reset`, `python -m app.import_sources --import-db`).
- [x] **Demo credentials and roles documented** directly from `sample_data/seed_data.json` (`partner`, `editor`, `invited_reviewer`).
- [x] **Tests and build commands documented** (`pytest -v`, `npm test`, `npm run typecheck`, `npm run build` with dev-server stop rule).
- [x] **Architecture and security documentation included** with Mermaid diagrams grounded in implemented code.
- [x] **Known limitations disclosed** (deterministic local AI engine, single-process in-memory `RealtimeHub`, tab-lifetime offline buffer, no auth rate limiting, unencrypted SQLite metadata file, no browser E2E or multithreaded lock stress test runs).
- [x] **No secrets or private data included** in `submission/` (no `.env`, real passwords, API keys, or `~/.vaidh/` key material).
- [x] **No build/runtime artifacts or assignment ZIP included** in `submission/` (no `.db`, `.venv`, `node_modules`, `.next`, caches, or `Candidate_Pack(4).zip`).
- [x] **No unsupported claims or fabricated evidence** (automated results match actual test/build runs; unverified browser flows are clearly labeled).
