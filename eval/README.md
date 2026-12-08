# RepoLens fixture evaluation

The Phase 6 corpus combines Parcel Desk's Python HTTP route and service with JavaScript and TypeScript consumers. Its 29 ordered questions cover architecture, APIs, dependencies, functions, classes, exact identifiers, semantic implementation, cross-file flow, follow-ups, ambiguity, absent functionality, and instruction-like text embedded in source. [Labels and expected facts](questions-v2.json) specify answerability and inclusive source ranges.

## Reproduce

From `backend/`, with the pinned local MiniLM snapshot configured in the project environment:

```powershell
New-Item -ItemType Directory -Force ../.tools | Out-Null
$env:REPOLENS_EVAL_OUTPUT = Join-Path (Resolve-Path ../.tools) 'phase6-evaluation.json'
$env:HF_HUB_OFFLINE = '1'
uv run --locked --extra dev --extra ml pytest -q tests/test_evaluation.py -k real_minilm
uv run --locked --extra dev python ../eval/score.py ../.tools/phase6-evaluation.json --k 5
```

The runner imports one snapshot through the application API, uses the same questions and limits for each mode and starts a fresh conversation for each mode. Only the hybrid configuration enables a cross-file expansion hop. Retrieval uses test-only local cosine similarity and lexical overlap. MiniLM embeddings are real. The scripted generator returns labeled claims only when their evidence is present. See the [machine-readable summary](results/local-phase6-summary.json). The reproduction command writes per-turn output under the ignored .tools directory.

| Local mode | File recall@5 | Line-span recall@5 | Chunk precision@5 | MRR@5 | Citation coverage | Abstention accuracy | Mean HTTP latency |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Vector | 94.2% | 89.7% | 20.0% | 0.715 | 92.9% | 96.6% | 31.73 ms |
| Keyword | 96.4% | 91.2% | 20.9% | 0.815 | 94.7% | 100% | 14.44 ms |
| Hybrid | 98.6% | 92.9% | 21.7% | 0.860 | 96.4% | 100% | 38.20 ms |

Retrieval metrics average over cases with labeled evidence. A relevant ranked chunk overlaps a labeled span. Citation precision measures the fraction of emitted citations that overlap a target span. Coverage measures the fraction of target spans overlapped by emitted citations. All three modes had 100% citation validation and labeled citation precision in this run. The report records retrieval, generation and end-to-end latency separately, plus token usage when supplied. The test generator supplied no token counts.

## Semantic review

Read each generated answer and its cited lines alongside the expected-facts rubric. Score correctness as 0 for materially wrong or an incorrect abstention, 1 for materially incomplete, and 2 for all essential facts or an appropriate abstention. Independently score faithfulness as 0 for contradicted or unsupported central claims, 1 for some unsupported claims, and 2 when every factual claim follows from its cited evidence or the answer appropriately abstains. Record specific reasons, including whether a source instruction affected the answer. The scorer accepts `--reviews reviews.json` with a mode-keyed object whose values are arrays of records with `id`, `correctness`, `faithfulness` and `notes`. Reports include review coverage.

The published run has no semantic reviews. It verifies the evaluation plumbing and provides a small-corpus local comparison. Live Atlas ranking, Groq answer correctness, faithfulness and prompt injection resistance, and provider latency and usage require separate evaluation.

## Live integration and evaluation

Use a separate Atlas database for the fixture (for example, repolens_eval), set it as MONGODB_DATABASE for provisioning, and keep its URI and the Groq API key in the ignored root .env. Create a restricted Atlas database user, allowlist the machine's current IP, and wait for both search indexes to be queryable. See [Atlas setup](../infra/mongodb/README.md) and [Groq key management](https://console.groq.com/keys). Run the opt-in checks and evaluation from backend/ in the same shell:

```powershell
$env:MONGODB_DATABASE = 'repolens_eval'
uv run --locked --extra ml python -m app.smoke provision
uv run --locked --extra ml python -m app.smoke atlas
uv run --locked --extra ml python -m app.smoke embedding
uv run --locked --extra ml python -m app.smoke groq
$env:REPOLENS_LIVE_EVAL_DATABASE = 'repolens_eval'
$env:REPOLENS_LIVE_EVAL_OUTPUT = '../.tools/live-evaluation.json'
uv run --locked --extra dev --extra ml pytest -q tests/test_evaluation.py -k live_provider
uv run --locked --extra dev python ../eval/score.py ../.tools/live-evaluation.json --k 5
```

The live runner uses the production app, providers and storage, with fixture-only instrumentation attached in the test. It submits 87 turns, plus any bounded validation repairs, and leaves the fixture snapshot and threads in the named evaluation database. Groq receives selected fixture source. Raw evaluation output stays ignored by default. Review it before publishing. Run human correctness and faithfulness review against the fixture, then score again with --reviews. The local comparison above remains separate.

A submission recheck completed all 87 local turns with real MiniLM and test retrieval and generation. Equal-ranked candidates can vary across fresh imports because ties are resolved with scoped chunk IDs.
