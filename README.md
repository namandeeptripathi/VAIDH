# VAIDH

### Secure legal document collaboration and review

[![Backend](https://img.shields.io/badge/backend-FastAPI-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![Frontend](https://img.shields.io/badge/frontend-Next.js-000000?logo=nextdotjs&logoColor=white)](https://nextjs.org/)
[![Language](https://img.shields.io/badge/language-TypeScript%20%7C%20Python-blue)](#technology-stack)

VAIDH is a secure, multi-firm workspace for managing confidential legal documents and collaborating on matter-specific drafts. It brings document management, structured editing, revision history, review and approval, controlled merging, and realtime activity into one application.

**Live application:** [vaidh-kappa.vercel.app](https://vaidh-kappa.vercel.app)  
**API service:** [vaidh.onrender.com](https://vaidh.onrender.com)  
**API readiness:** [Check service health](https://vaidh.onrender.com/api/v1/health/ready)

---

## Why VAIDH

Legal work often moves between partners, editors, clients, and external reviewers. Email attachments and generic file-sharing workflows make it difficult to maintain clear access boundaries, preserve source documents, understand changes, and ensure that only approved wording reaches a final draft.

VAIDH is designed around those requirements:

- Keep firms and matters isolated through server-side authorization.
- Preserve uploaded source documents and immutable revision history.
- Make edits reviewable before they are merged into a shared document.
- Protect sensitive document content at rest.
- Support collaboration without broadcasting legal document contents over realtime channels.
- Keep AI-assisted actions reviewable and under human control.

## Features

### Firm, client, and matter workspaces
- Organize work by firm and matter.
- Manage partner, editor, and invited-reviewer access.
- Enforce role and matter membership checks on the backend.
- Return non-disclosing responses for resources outside a user's access.

### Secure document management
- Upload PDF and DOCX files with file-type and structure validation.
- Encrypt document blobs and sensitive extracted content at rest using AES-256-GCM.
- Preview supported documents and download authorized originals.
- Search extracted text within the caller's authorized scope.
- Link references to source revisions and document blocks.

### Structured editing and revision history
- Edit structured document content using stable block identifiers.
- Keep uploaded originals separate from working documents.
- Store immutable revisions.
- Use optimistic concurrency checks and idempotency keys to prevent accidental overwrites and duplicate saves.

### Branches, reviews, and controlled merges
- Create named branches for independent drafting.
- Submit changes for review against specific revisions.
- Bind partner approval to the exact reviewed content.
- Merge using block-level three-way comparison and explicit conflict resolution.
- Retain immutable merge records.

### Realtime collaboration
- Use authenticated, Origin-checked WebSocket connections.
- Broadcast metadata and activity events rather than legal document contents.
- Check access and membership during realtime operations.
- Support presence and updates for matter collaborators.

### Offline edit recovery
- Keep pending edits in an in-memory buffer while the browser tab remains open.
- Preserve the base revision and idempotency information for safe retry.
- Do not persist legal document content in localStorage, sessionStorage, or IndexedDB.

### AI-assisted document tools
- Provide rewrite, summary, issue-identification, and version-comparison actions through a deterministic local rule engine.
- Apply context allowlists and prompt-injection warnings.
- Require explicit human acceptance or rejection of suggested changes.

> **AI implementation note:** The current implementation is a deterministic, local Python prototype. It does not call a generative LLM or an external AI API.

## Application preview

The production application is available at **[vaidh-kappa.vercel.app](https://vaidh-kappa.vercel.app)**. The frontend is hosted on Vercel and the API is hosted on Render.

For a local walkthrough, use the seeded demo users described below. The password is configured through the `VAIDH_DEMO_PASSWORD` environment variable; it is not published in this repository.

## Screenshots

<table align="center" width="100%">
  <tr>
    <td width="50%" align="center" valign="top">
      <img src="docs/images/login.png" alt="VAIDH login page for entering a firm workspace" width="100%" />
      <br />
      <em>Sign-in screen with HttpOnly session authentication.</em>
    </td>
    <td width="50%" align="center" valign="top">
      <img src="docs/images/dashboard.jpg" alt="VAIDH dashboard showing authorized legal matters" width="100%" />
      <br />
      <em>Workspace dashboard with matter access and role summary.</em>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center" valign="top">
      <img src="docs/images/matter-overview.jpg" alt="VAIDH matter overview with drafting, document repository, and members sections" width="100%" />
      <br />
      <em>Matter overview uniting drafting, documents, and team access.</em>
    </td>
    <td width="50%" align="center" valign="top">
      <img src="docs/images/matter-documents.jpg" alt="VAIDH encrypted matter document repository" width="100%" />
      <br />
      <em>Encrypted document repository with preview and download actions.</em>
    </td>
  </tr>
</table>

## User roles

| Role | Capabilities |
| --- | --- |
| **Partner** | Matter access, member and invitation management, editing, review approval, and merge execution |
| **Editor** | Upload documents, create and edit drafts and branches, submit reviews, and use drafting assistance |
| **Invited reviewer** | Read, search, comment, and download within assigned matters; use permitted read-only AI actions |

Permissions are enforced by the backend. Hiding a frontend control is not treated as an authorization boundary.

## Technology stack

| Area | Technologies |
| --- | --- |
| Frontend | Next.js App Router, React, TypeScript |
| Backend | Python, FastAPI, SQLAlchemy, Pydantic |
| Database and migrations | SQLite for local development; PostgreSQL for production, Alembic |
| Authentication | Argon2id password hashing, opaque hashed session tokens, secure HTTP-only cookies |
| Encryption | AES-256-GCM with purpose-bound associated data and key-ring support |
| Document processing | pypdf, python-docx |
| Realtime | WebSockets with authenticated, metadata-only events |
| Testing | pytest, HTTPX, Node test runner, Playwright |
| Deployment | Vercel frontend, Render backend; Docker/Compose and Nginx deployment configuration |

## Architecture

The repository is organized into the following main areas:

```text
.
├── backend/                 # FastAPI application, models, services, migrations, tests
├── frontend/                # Next.js application and browser tests
├── docs/                    # Architecture, setup, security, and operations documentation
├── deploy/                  # Deployment and reverse-proxy configuration
├── sample_data/             # Seed data and sample source documents
├── scripts/                 # Developer utility scripts
└── docker-compose.prod.yml  # Reference production Compose configuration
```

The backend exposes the versioned REST API under `/api/v1` and provides authenticated WebSocket endpoints for collaboration. In production, the frontend routes API requests through its same-origin proxy to the backend.

For diagrams and component-level details, see [Architecture Overview](docs/ARCHITECTURE_OVERVIEW.md).

## Run locally

### Prerequisites

- Python 3.11 or later
- [uv](https://docs.astral.sh/uv/)
- Node.js 20 or later
- npm

### 1. Configure the environment

From the repository root:

```bash
cp .env.example .env
```

Review the values in `.env.example`. For local development, the example configuration provides SQLite defaults. Do not use development credentials or keys in a public deployment.

### 2. Set up the backend

```bash
cd backend

uv venv .venv
uv pip install --python .venv/bin/python -e ".[dev]"

# Generate a local storage-encryption key
.venv/bin/python -m app.services.storage --generate-key

# Create/update the database schema and load sample data
.venv/bin/alembic upgrade head
.venv/bin/python -m app.seed
.venv/bin/python -m app.import_sources --import-db

# Start the API
.venv/bin/uvicorn app.main:app --reload --port 8000
```

The API is available at [http://localhost:8000](http://localhost:8000).

### 3. Set up the frontend

In a second terminal:

```bash
cd frontend
npm install
npm run dev
```

The web application is available at [http://localhost:3000](http://localhost:3000).

### Environment configuration

The main configuration variables include:

| Variable | Purpose |
| --- | --- |
| `VAIDH_DATABASE_URL` | Database connection string |
| `VAIDH_FRONTEND_ORIGIN` | Allowed frontend origin |
| `VAIDH_DEMO_PASSWORD` | Password used by seeded demo accounts |
| `VAIDH_STORAGE_ROOT` | Encrypted document storage directory |
| `VAIDH_STORAGE_KEY_FILE` | Local storage-key file path |
| `VAIDH_STORAGE_KEY_ID` / `VAIDH_STORAGE_KEY_B64` | Storage encryption key configuration |
| `NEXT_PUBLIC_API_BASE_URL` | Backend API base URL used by the frontend |

Use the full configuration reference in [.env.example](.env.example) and the [Setup and Evaluation Guide](docs/SETUP_AND_EVALUATION.md). Keep production secrets outside source control.

## Demo users

The seed data creates sample users across two firms and multiple matter roles.

| Email | Role | Firm |
| --- | --- | --- |
| `maya@mehtarao.example` | Partner | Mehta & Rao Legal |
| `arjun@mehtarao.example` | Editor | Mehta & Rao Legal |
| `nisha@mehtarao.example` | Editor | Mehta & Rao Legal |
| `kabir@reviewer.example` | Invited reviewer | Mehta & Rao Legal |
| `leena@iyermenon.example` | Partner | Iyer & Menon Associates |

All seeded users use the local `VAIDH_DEMO_PASSWORD` value. Configure a strong, private password for any shared or deployed demo environment. Never commit the password to the repository.

## Tests and quality checks

### Backend

```bash
cd backend
.venv/bin/pytest
```

PostgreSQL integration tests can be run against a disposable PostgreSQL test database by setting `VAIDH_TEST_POSTGRES_URL`, as described in the test configuration and setup documentation.

### Frontend

```bash
cd frontend
npm test
npm run typecheck
npm run build
```

The browser-based end-to-end suite is available through the frontend Playwright test script.

### CI

GitHub Actions runs backend tests, frontend tests and build checks, and container/Compose validation. See the [Actions workflows](.github/workflows) for the current pipeline. The live application uses Vercel and Render; the Docker, Compose, and Nginx files provide an alternative self-hosted deployment configuration.

## Security

Security is a core design requirement, not an optional frontend feature.

- **Authorization:** Deny-by-default, backend-enforced firm and matter membership checks.
- **Password storage:** Argon2id password hashing.
- **Sessions:** Opaque session tokens stored as hashes; cookies are HTTP-only and secure in production.
- **Encryption at rest:** AES-256-GCM for document blobs and sensitive content, with purpose-bound associated data.
- **Key management:** Encryption keys are configured outside the repository and support key rotation through a key ring.
- **Revision integrity:** Immutable revision, approval, and merge records with concurrency controls.
- **Realtime protection:** Authenticated WebSockets with Origin checks and metadata-only events.
- **Browser storage:** Legal document content and session tokens are not stored in browser local or session storage.
- **Operational controls:** Health/readiness endpoints, structured request logging, request correlation, and protected metrics.

Read [Security and Engineering](docs/SECURITY_AND_ENGINEERING.md) for implementation details and [Operations Runbook](docs/OPERATIONS_RUNBOOK.md) for operational guidance.

## Known limitations

- The AI functionality is deterministic and local; it is not a generative LLM integration.
- The realtime hub is in-process. Multi-worker deployments need a shared broker to distribute events across processes.
- Offline recovery is limited to the lifetime of the open browser tab; closing the tab discards the in-memory pending buffer.
- SQLite is intended for local development. Sensitive content is encrypted at the application layer, but ordinary database metadata is not full-database encrypted.
- Production deployments should use managed secrets and encryption-key handling, durable backups, and an operationally appropriate multi-worker architecture.

## Documentation

| Guide | Description |
| --- | --- |
| [Setup and Evaluation](docs/SETUP_AND_EVALUATION.md) | Local setup, configuration, seeding, tests, and troubleshooting |
| [Architecture Overview](docs/ARCHITECTURE_OVERVIEW.md) | Components, architecture diagrams, and data flows |
| [Security and Engineering](docs/SECURITY_AND_ENGINEERING.md) | Authentication, authorization, encryption, and security controls |
| [Feature Walkthrough](docs/FEATURE_WALKTHROUGH.md) | Guided walkthrough of the main application workflows |
| [Technical Decisions and Limitations](docs/TECHNICAL_DECISIONS_AND_LIMITATIONS.md) | Design trade-offs and known limitations |
| [Operations Runbook](docs/OPERATIONS_RUNBOOK.md) | Operational procedures and service checks |
| [Production Deployment](docs/PRODUCTION_DEPLOYMENT.md) | Deployment configuration and guidance |
| [AI documentation](docs/ai/) | AI service design, context, actions, and guardrails |

## Contributing

1. Fork the repository.
2. Create a focused feature branch.
3. Add or update tests for your change.
4. Run the relevant backend and frontend checks.
5. Open a pull request describing the change and its impact.

Please do not include real client documents, credentials, encryption keys, session tokens, or other confidential data in issues, commits, or pull requests.
