# Technical decisions

## 2026-12-08 · Phase 2

| Decision | Rationale and consequences |
| --- | --- |
| Python 3.11 and Node 22 | The approved adjustment favors Python 3.11. Portable Python 3.11.9 and Node 22.16.0 are available in the ignored workspace tools directory for verification. The backend uses `uv.lock` and the frontend uses `package-lock.json`. |
| One FastAPI process with lifecycle-owned async clients | A single Mongo client and optional Groq client close on shutdown. Liveness works without credentials. Readiness checks Atlas ping and whether Groq is configured. Search, model inference and paid provider checks are explicit smoke commands. |
| ML dependencies are an optional install extra | This keeps foundation startup and tests independent of PyTorch and model downloads. MiniLM inference is lazy, pinned to a model revision, CPU-bound and serialized off the event loop. Tree-sitter grammars are included for the next phase. |
| Cookie bootstrap backed by MongoDB | Workspace identity comes from an opaque HttpOnly token. The database stores its hash and expiry. Exact allowed origins protect session creation. Repository scope uses a shared workspace/repository/snapshot filter shape. The demo still requires access restriction before public exposure. |
| JSON object mode for the Groq interface | The provider adapter checks that output is a JSON object. The smoke command checks a specific object shape. Claim and citation validation belongs to the later RAG pipeline. |
| Same-origin frontend API calls | Vite proxies HTTP and is configured to proxy WebSockets. The UI reads real health responses, with empty states for product areas that depend on future phases. CodeMirror is reserved for the source viewer when indexed files exist. |
| Defer Docker and production infrastructure | The development server and scaffold can be exercised directly. The packaging phase still owns Docker and production deployment instructions. |

References include [PyMongo Async release notes](https://www.mongodb.com/docs/languages/python/pymongo-driver/current/reference/release-notes/), [Vite runtime requirements](https://vite.dev/guide/), [Groq JSON output modes](https://console.groq.com/docs/structured-outputs) and the [pinned MiniLM revision](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2/commit/c9745ed1d9f207416be6d2e6f8de32d1f16199bf).

## 2026-12-08 · Phase 3

| Decision | Rationale and consequences |
| --- | --- |
| Single-worker bounded ingestion | MongoDB stores the stage and sequence. One process owns the worker and recovery. ZIP bytes are bounded in memory after multipart parsing. Restarts can require a re-upload. The API can return the persisted job by WebSocket or HTTP polling. |
| Fixed GitHub endpoints and immutable provenance | The fetcher resolves the submitted branch, tag or commit to a SHA before fetching the archive. It follows only validated HTTPS redirects to GitHub's archive host. It retries one transient fetch failure. The worker may reuse the active snapshot when the resolved SHA and indexing configuration match. |
| Directory validation before archive traversal | Validate directory counts and offsets before constructing ZIP entries, then validate paths, entry types and size limits. Read selected members directly. The configured demo limits allow ordinary single-volume ZIP files and reject unsupported directory layouts such as ZIP64. |
| Tokenizer-checked chunks | AST and Tree-sitter declarations and Markdown headings supply boundaries. The MiniLM tokenizer measures the complete snippet input with special tokens. Splitting favors line boundaries and uses character offsets for exceptionally long lines. File and chunk IDs are deterministic within a snapshot. |
| Snapshot publication after search probes | Both Atlas indexes must be queryable and scoped probes must find staged data. The probes sample visibility, so the full index can still converge after publication. A failed attempt cleans only its own scope. Recovery completes publication when a validated snapshot already exists. |
| Static metadata | Imports record candidate paths for later resolution. Route and dependency detection covers common patterns and manifests. Nonblank indexed lines include comments and documentation. Overview shows observed static evidence. |
| Preserve the approved embedding model | The unchanged MiniLM revision downloaded successfully to regular files. Its safetensors SHA-256 was verified against the published digest. The local ignored environment points to the pinned snapshot. The application still supports the model identifier on other machines. |

The provisioning commands follow the [PyMongo Search and Vector Search API](https://www.mongodb.com/docs/languages/python/pymongo-driver/current/atlas-search/) and operate on the explicitly configured database.

## 2026-12-08 · Phase 4

| Decision | Rationale and consequences |
| --- | --- |
| Scoped Atlas branches with application-side RRF | The same scope is applied in both search stages and during result hydration. Lexical retrieval boosts Atlas path and symbol equality and supplements the result window with scoped, case-sensitive identifier matches. Exact-priority ordering preserves RRF as a tie-breaker within each priority. |
| Bounded static expansion | Expand leading hits by one hop through nearby chunks, candidate import paths and referenced definitions. Static relationships guide selection. Only indexed source is packed as evidence. |
| One stored document per turn | The question and validated answer share an idempotent message document. An expiring conversation lease serializes submissions, and conditional writes fence stale generations. The conversation pins an immutable snapshot. |
| Deterministic conversational context | Carry forward the latest user question and previously resolved path and symbol references for likely follow-ups. Retrieve evidence again each time. Assistant prose stays out of authoritative context. |
| JSON object generation with source validation | Send separated instructions and bounded JSON data, then validate claim shape, evidence IDs and line ranges. Re-read referenced files and check exact source spans. Repair once after malformed output. Provenance checks establish where cited text came from. Semantic support remains an evaluation task. |
| Conservative input budget | Count UTF-8 bytes plus a framing reserve before sending the prompt and cap model output separately. Record actual usage only when a provider returns it. |
| Test-only provider substitutes | Production uses the existing Atlas and Groq adapters. The fixture uses local storage and ranking, real MiniLM in the opt-in run, and deterministic generation in tests. Browser verification uses the API through Vite. |

References include [Atlas compound search](https://www.mongodb.com/docs/search/query/operators-collectors/compound/) and [Groq JSON mode and usage](https://console.groq.com/docs/api-reference).

## 2026-12-08 · Phase 5

| Decision | Rationale and consequences |
| --- | --- |
| Shared light and dark tokens | A neutral violet palette, system typography, compact borders, and consistent spacing tie the import, overview, chat, and source views together. An explicit theme choice persists locally. The system preference sets the initial theme. |
| Entry and workspace routes | Overview opens the import experience for a first visit without a repository. A persistent import action remains available from the workspace. Recent repositories use the API creation order and stored job status. |
| Snapshot-specific source navigation | Desktop citations open a source pane beside chat. Small-screen citations open Explorer and retain the conversation ID. Exact path lookup supports indexed endpoint links, and the existing file shape now includes stored symbols. |
| Lightweight visualizations and language modules | Language distribution uses accessible data labels and CSS proportions. CodeMirror loads Python, JavaScript, TypeScript, and JSON language extensions on demand. Other file types retain the same read-only text viewer. |
| Fixture-backed browser review | Playwright runs against the real application routes with an isolated backend harness. It checks keyboard controls, navigation, clipboard, responsive overflow, accessibility with axe, and saves labeled browser captures. |

## Phase 6 decisions

- Apply process-local fixed-window admission to mutation and import requests, with separate body and progress socket bounds. This keeps demo deployment simple and retains existing job and turn concurrency guards. A distributed quota would require shared edge state. Public deployment should enforce authenticated per-identity limits at ingress.
- Retain the approved providers and the pinned MiniLM snapshot. Update advisory-affected libraries through the backend lockfile and share the Tree-sitter dependency group through a syntax extra. Default CI can exercise parsing and application contracts without loading Torch or downloading the model. Real MiniLM regression remains opt-in and passed locally.
- Report ranked retrieval, packed evidence and citation validation separately. The local comparison holds the snapshot and questions constant and only enables expansion for hybrid. Semantic correctness and faithfulness use separate human rubric scores. A valid cited line range establishes provenance and leaves semantic support to review.

## Submission decisions

- Serve the SPA and API on the same origin through Nginx, with only the local frontend port published. Keep the API single-worker so ingestion recovery and process-local admission retain their existing semantics. Separate liveness from provider diagnostics and keep MiniLM weights in a persistent mounted cache.
- Use the same labeled comparison harness for live evaluation, with an explicit dedicated Atlas database ending in _eval. The live branch uses production providers and verifies source URLs through the normal scoped API. Test-only instrumentation captures ranked spans and packed evidence, and the scorer counts failed turns separately from abstentions.
- Publish the fixture evidence as local verification and defer live metrics, live captures and human correctness and faithfulness scores until the corresponding checks can run. Candidate reflections remain for the candidate to write.

- The user selected native FastAPI and React/Vite for the assignment. Vite proxies API and progress WebSocket requests on the browser origin. The single-process ingestion architecture still applies. Containerization is reserved for the proposed AWS production path.

## Live retrieval follow-up

- Rank qualified member definitions from indexed source, preserve a contiguous source excerpt when the leading hit ends mid-definition, and favor code over tutorial prose for implementation questions. Resolve Python import candidates under bounded ancestor paths so package layouts below the repository root can contribute evidence. Earlier conversation paths remain search hints without claiming the same precedence as an explicit path in the current question.
- JavaScript and TypeScript function assignments have named symbol ranges in parser revision static-v2. Re-import to obtain the new metadata on an existing repository. Improved ranking also applies to existing snapshots.
- Bound retries for transient database reads, distinguish storage errors and provider throttling in chat, and report an unresolved GitHub reference separately from a download outage. Keep the existing Groq model and citation checks. No repository-specific ranking overrides or answers were added.

## Alternatives and trade-offs

| Layer | Selected approach | Alternative and trade-off |
| --- | --- | --- |
| Answer generation | Configurable Groq model with JSON output and server-side claim and citation validation | A local model would keep selected snippets on the machine but add hardware and packaging requirements. Another hosted generator could fit the adapter if it supports structured output. |
| Embeddings | Pinned MiniLM on CPU, with tokenizer-aware chunking | A code-specialized encoder could improve identifier and semantic matching. Switching would require measuring recall, changing the embedding schema if dimensions differ, and rebuilding vectors. |
| Storage and retrieval | Atlas persistence with lexical and vector search on the same scoped collection | A dedicated vector store would add an operational dependency and require synchronizing files, scope, and index readiness across systems. |
| Orchestration | Custom Python retrieval, evidence assembly and response validation | A framework such as LangChain could supply integrations, while pinning snapshots, checking evidence spans and handling workspace scope would still require application logic. |
