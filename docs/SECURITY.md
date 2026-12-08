# Security and diagnostics

## Verified safeguards

| Boundary | Controls and verification |
| --- | --- |
| GitHub and egress | Strict HTTPS repository shape, fixed API and archive hosts, validated manual redirects, no ambient HTTP proxy, bounded time and size, and immutable commit resolution. Tests exercise URL and redirect rejection. Deployment should enforce DNS and outbound allowlists independently. |
| Archive processing | Validate the central directory before entry reads, enforce compressed and expanded budgets, reject unsafe paths, duplicates, links, special files and encrypted entries. Read entries without extracting them. RepoLens never runs indexed code. Tests cover malformed archives, traversal, links, expansion and file filtering. Parser resource budgets and upload limits still apply at the ingress. |
| Secrets | Exclude sensitive paths and files. Mask recognized tokens, private key blocks, credentialed URLs and common assignments while preserving source coordinates. Apply recognizable-secret masking to chat input and history before provider calls, and exclude recognizable secrets in new source path names. Heuristic matching can miss secrets. Authorized workspace chat retains submitted text. Define retention and deletion before production use. |
| Session and authorization | HttpOnly and SameSite Lax cookies, configurable Secure attribute, hashed tokens, database expiry checks, and exact allowed origins for mutations and progress sockets. Scoped repository, snapshot, conversation and file lookups. Tests cover cross-workspace routes and sockets, expired sessions, and pinned snapshots. |
| Resource admission | The single process caps streamed JSON bodies, applies per-peer request and import budgets, and bounds progress sockets. Existing upload, ingestion and generation concurrency controls remain in place. The fixed-window limiter resets on restart. Enforce additional per-identity limits at production ingress and trust forwarding headers only from known proxies. |
| Rendering and responses | Source is rendered by read-only CodeMirror. Markdown disables raw HTML, external links and images. The highlighter formats escaped code. The API returns safe errors with request IDs, marks responses no-store and sets nosniff and no-referrer headers. |
| RAG and permissions | The application supplies no tools to the model. Untrusted snippets and history remain data in the prompt envelope. Evidence is checked against the requested scope and the persisted file span. The response schema, evidence IDs and citation line ranges are validated before display. One repair attempt is allowed. Tests cover invalid citation IDs and ranges, parallel turns, retries, insufficient evidence and provider errors. |

Citation validation establishes provenance. A model can still misinterpret a legitimate excerpt or make an unsupported assertion alongside a valid citation. Use the live Groq review rubric to assess semantic support, abstention and adversarial instructions. The deterministic fixture generator exercises the application contract.

Before public deployment, use TLS and Secure cookies, authenticated accounts and explicit tenant authorization, ingress-level budgets and egress controls, a frontend content security policy compatible with the build, documented retention and deletion, and restricted Atlas permissions. The demo workspace cookie is a bearer credential. Keep model revisions and dependency versions locked and recheck advisories when releasing.

## Operational diagnosis

| Symptom | Inspect |
| --- | --- |
| Upload rejected | API `error.code`, `X-Request-ID`, HTTP status and admission settings. For 429, observe `Retry-After` and distinguish route budgets from ingestion queue errors. |
| Import stalled or failed | Start with the job ID and persisted stage and sequence. Correlate `ingestion_job` and `ingestion_timings` by job and request IDs. Check fetch retries, tokenizer and embedding durations, persistence and index readiness. A ready snapshot also depends on scoped Atlas visibility. |
| Slow or empty retrieval | Compare `query_embedding_ms`, branch latency and hit counts, ranking, expansion, and context utilization in `rag_turn`. Inspect mode and pinned snapshot. Live search diagnostics require configured Atlas indexes. |
| Generation or citation failed | Follow the request ID to `rag_turn`, its safe error code or exception type, generation latency, repair attempts and citation validation outcome. Usage appears when the provider supplies it. Check API `latency_ms` for total request time. |

Application logs exclude source, full prompts, submitted conversation text, credentials and raw provider error responses. HTTP library request logging is suppressed. Use `--no-access-log` for the app server and configure reverse proxies to omit sensitive headers, request bodies and full URLs. Structured log shipping and dashboards can be added later.

Run the native frontend and API on loopback for the demo. Keep the local environment file ignored and out of screenshots and evaluation artifacts. Before an internet-facing deployment, provision TLS at ingress, use Secure session cookies and exact allowed origins, add tenant authentication and retention, and scope Atlas privileges independently from the provisioning identity.
