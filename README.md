# RepoLens
An AI-powered codebase intelligence and developer onboarding platform that transforms GitHub repositories and local codebases into conversational knowledge bases using hybrid RAG, intelligent code parsing, and source-grounded responses with file-level citations.

**Understand any codebase, intelligently.** Built for the Newpage Solutions FDE technical assignment.

- Import immutable public GitHub revisions or local ZIP archives with live indexing progress.
- Inspect repository statistics, statically detected endpoints and dependencies, and read-only source.
- Ask follow-up questions in snapshot-pinned conversations and verify claims via line-level citations.

**Stack.** React, TypeScript, Vite, Tailwind, Zustand and CodeMirror on the frontend. FastAPI, PyMongo Async, Atlas Search and Vector Search, Tree-sitter and Python AST, local MiniLM embeddings, and Groq JSON generation on the backend.

```mermaid
flowchart LR
  UI["React workspace"] <-->|REST + progress WebSocket| API["FastAPI"]
  API --> Job["Bounded ingestion worker"]
  Job -->|Validate, parse, mask, chunk| Model["Pinned MiniLM"]
  Model -->|Files, chunks and vectors| Atlas["MongoDB Atlas"]
  API --> RAG["Scoped retrieval and evidence assembly"]
  RAG <-->|Search + Vector Search| Atlas
  RAG -->|Bounded evidence| Groq["Groq"]
  Groq -->|JSON claims and references| RAG
  RAG -->|Validated citations| UI
```

The chunker uses AST and Tree-sitter ranges, heading-aware documents and bounded fallback windows. Retrieval runs scoped lexical and semantic branches, fuses candidates with reciprocal rank fusion, and expands related source within a fixed budget. Follow-ups use bounded prior questions and source references to contextualize a fresh search. The generator receives separated instructions and untrusted evidence. RepoLens validates source ranges, attempts one repair for malformed output, and returns partial or insufficient-evidence states when appropriate.

## Native quick start

Use Python 3.11 with [uv](https://docs.astral.sh/uv/getting-started/installation/) and Node.js 22.12 or later in the Node 22 line. The app shell and liveness endpoint run locally without external credentials. On PowerShell, use `npm.cmd` if execution policy blocks `npm.ps1`.

Create a root `.env` from `.env.example` if one does not already exist. Start both servers on loopback. Vite serves the browser origin and proxies API and progress WebSocket requests to FastAPI. For Atlas, configure `MONGODB_URI` and restrict the development database credentials and network access. For Groq, set `GROQ_API_KEY` and optionally override `GROQ_MODEL` with a model that supports JSON object mode.

Backend terminal

```powershell
cd backend
uv sync --locked --python 3.11 --extra dev --extra ml
uv run --locked --extra dev --extra ml python main.py
```

Frontend terminal

```powershell
cd frontend
npm ci
npm run dev
```

After the initial install, activate the backend virtual environment and run `python main.py` from `backend/`. Run `npm run dev` from `frontend/`. On Windows, `npm.cmd run dev` invokes the same npm script if PowerShell blocks the npm script launcher.

Open [RepoLens](http://localhost:5173). Provision the selected Atlas development database before importing. Use the Overview form to import a public GitHub repository or upload a ZIP. Explorer reads source from the active published snapshot. RepoLens processes archives as data and never runs their contents. The ingestion worker runs in one backend process. A restart can interrupt a job, and an interrupted ZIP can be retried by uploading it again.

`GET /api/v1/health/live` reports process availability. `GET /api/v1/health/ready` returns 503 if Atlas ping fails or Groq credentials are missing. Groq is needed for the full application readiness contract. Repository ingestion uses Atlas and MiniLM. Use the smoke checks below to verify individual integrations.

Chat conversations pin the active repository snapshot at creation. Questions use scoped Atlas Search and Vector Search by default, with `RETRIEVAL_MODE` accepting `hybrid`, `vector`, or `keyword`. Answers appear after citation validation. Source links open the pinned file and highlight the cited lines. The repository includes separate opt-in integration checks for live Atlas and Groq. The [reproducible local fixture](eval/README.md) exercises the API without either service.

See the [AWS productionization strategy](docs/DEPLOYMENT.md). Containerization is a future production enhancement.

## Checks

From `backend/`

```powershell
uv run --locked --extra dev ruff check .
uv run --locked --extra dev ruff format --check .
uv run --locked --extra dev --extra ml pytest
uv run --locked --extra dev python -m app.smoke provision
uv run --locked --extra dev python -m app.smoke atlas
uv run --locked --extra dev python -m app.smoke groq
uv run --locked --extra dev --extra ml python -m app.smoke embedding
```

The Atlas and Groq checks require configured credentials. The MiniLM check downloads Python ML packages and public model weights on first run. See [Atlas provisioning](infra/mongodb/README.md) before testing search.

The controlled ZIP API smoke runs in the default test suite with explicit test providers. To exercise the public GitHub network path with the same test providers, run `$env:REPOLENS_RUN_PUBLIC_SMOKE='1'` followed by `uv run --locked --extra dev --extra ml pytest -q -s -k public_github_smoke` from `backend/`.

To run both API smokes with real MiniLM and test storage, set `REPOLENS_RUN_PUBLIC_SMOKE=1`, `REPOLENS_RUN_REAL_EMBEDDING_SMOKE=1`, and `EMBEDDING_MODEL` to the local snapshot path in the shell. Then run `uv run --locked --extra dev --extra ml pytest -q -s -k 'zip_api_smoke or public_github_smoke'`.

If Windows cannot materialize the Hugging Face cache links, download the pinned revision as regular files and set `EMBEDDING_MODEL` to that local directory before rerunning the embedding check.

```powershell
uv run --locked --extra ml hf download sentence-transformers/all-MiniLM-L6-v2 --revision c9745ed1d9f207416be6d2e6f8de32d1f16199bf --include "*.json" "vocab.txt" "model.safetensors" --local-dir ../.tools/minilm-snapshot
```

From `frontend/`

```powershell
npm run lint
npm run typecheck
npm run build
npm run test:e2e
```

Playwright starts the frontend and an isolated instance of the real API with test-only providers. The default browser channel is installed Microsoft Edge. Set `REPOLENS_E2E_CHANNEL` to select a different installed Chromium channel. Set `REPOLENS_E2E_PYTHON` to use an existing backend virtual-environment interpreter if `uv` is unavailable on PATH. The suite checks accessibility and writes fixture screenshots to the ignored Playwright test output without Atlas or Groq.

## Engineering and verification

Locked dependencies and CI cover backend lint and coverage, frontend lint and type checking, the production build, and browser regression. Live verification with Atlas, MiniLM, and Groq exercised GitHub and ZIP imports, cited answers, follow-ups, and source navigation. After targeted fixes, live rechecks answered the previously missed Express and Flask questions with validated citations. The full three-mode evaluation recorded in this repository uses real MiniLM with fixture storage and generation. Live comparative scores and human faithfulness review are still pending. See the [technical decisions](docs/TECHNICAL_DECISIONS.md), [security and diagnostics](docs/SECURITY.md), and [evaluation commands and local results](eval/README.md).

## Screenshots

Live local run against the public Flask repository. [Import](docs/demo/repository-import.png) · [Repository overview](docs/demo/repository-overview.png)

![RepoLens Chat with a Flask SQLite citation and the highlighted source lines](docs/demo/chat-and-source.png)

## Project choices and AI-assisted development

I chose the Code Documentation Assistant and kept the reviewer setup native with FastAPI and Vite. The project puts source navigation next to chat so a reviewer can check the exact lines behind an answer. Container packaging is part of the proposed production path.

Codex assisted with implementation, documentation, and debugging. Verification used diff review, regression tests, browser runs, and checks against the real Atlas and Groq providers. The live pass exposed retrieval misses on cross-file questions. The fixes were checked with the same questions and with a separate fixture evaluation. Candidate-specific answers and repository overrides are excluded from production logic.

The next evaluation priority is to label more cross-file flows and manually review whether each cited span supports its claim. The small fixture comparison measures retrieval and citation coverage, while the live smoke tests verify the integrated path. Broader semantic review would clarify which ranking changes help across repositories.
