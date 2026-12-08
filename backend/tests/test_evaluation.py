import io
import json
import os
from pathlib import Path
from time import perf_counter
from urllib.parse import parse_qs, urlsplit
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

import pytest
from eval.score import references, review_summary, score
from fastapi.testclient import TestClient
from test_chat import EVAL, configure_test_app, create_thread, submit
from test_ingestion import ORIGIN, build_test_app, job_result, session, upload

from app.config import Settings
from app.main import create_app
from app.rag import service
from app.rag.providers import Generation

LABELS = json.loads((EVAL / "questions-v2.json").read_text(encoding="utf-8"))


def snapshot_archive():
    files = {}
    for directory in ("fixture", "extended"):
        root = EVAL / directory
        for source in sorted(root.rglob("*")):
            if source.is_file():
                path = source.relative_to(root).as_posix()
                assert path not in files
                files[path] = source.read_bytes()
    output = io.BytesIO()
    with ZipFile(output, "w") as archive:
        for path, data in sorted(files.items()):
            archive.writestr(ZipInfo(path), data, compress_type=ZIP_DEFLATED)
    return files, output.getvalue()


def test_labels_and_scoring():
    files, _ = snapshot_archive()
    assert 25 <= len(LABELS) <= 40 and len({row["id"] for row in LABELS}) == len(LABELS)
    for label in LABELS:
        assert label["answerable"] == bool(label["evidence"])
        for path, line in references(label):
            assert 1 <= line <= len(files[path].splitlines())
    label = {"id": "one", "answerable": True, "evidence": [{"path": "a.py", "start": 2, "end": 3}]}
    row = {
        "id": "one",
        "status": "partial",
        "citation_valid": True,
        "citations": [["a.py", 2, 2], ["wrong.py", 1, 1]],
        "retrieved": [["wrong.py", 1, 1], ["a.py", 2, 2]],
        "evidence": [["a.py", 2, 2]],
        "timings": {"retrieval_ms": 12},
        "usage": {"prompt_tokens": 10},
    }
    result = score([label], [row], k=2)
    for key in (
        "line_recall_at_k",
        "chunk_precision_at_k",
        "mrr_at_k",
        "labeled_citation_precision",
        "labeled_citation_coverage",
    ):
        assert result[key] == 0.5
    assert result["file_recall_at_k"] == result["citation_validation_pass_rate"] == 1
    assert result["mean_latency_ms"] == {"retrieval_ms": 12}
    assert result["observed_token_totals"] == {"prompt_tokens": 10}
    with pytest.raises(ValueError, match="exactly one"):
        score([label], [])
    assert review_summary(
        [label],
        [
            {
                "id": "one",
                "correctness": 1,
                "faithfulness": 2,
                "notes": "One labeled fact was omitted.",
            }
        ],
    ) == {"reviewed": 1, "coverage": 1, "correctness": 1, "faithfulness": 2}


@pytest.mark.skipif(not os.getenv("REPOLENS_EVAL_OUTPUT"), reason="Opt-in MiniLM evaluation")
def test_real_minilm_comparison(monkeypatch, caplog):
    evaluate(monkeypatch, caplog, Path(os.environ["REPOLENS_EVAL_OUTPUT"]))


@pytest.mark.skipif(not os.getenv("REPOLENS_LIVE_EVAL_OUTPUT"), reason="Opt-in live evaluation")
def test_live_provider_comparison(monkeypatch, caplog):
    database = os.getenv("REPOLENS_LIVE_EVAL_DATABASE", "")
    if not database.endswith("_eval"):
        pytest.fail("Set REPOLENS_LIVE_EVAL_DATABASE to a dedicated database ending in _eval.")
    settings = Settings(
        mongodb_database=database,
        allowed_origins=["http://localhost:5173"],
        secure_cookie=False,
        mutation_limit_per_minute=150,
    )
    if not settings.mongodb_uri or not settings.groq_api_key:
        pytest.fail("Configure Atlas and Groq before starting the live run.")
    evaluate(monkeypatch, caplog, Path(os.environ["REPOLENS_LIVE_EVAL_OUTPUT"]), settings)


def evaluate(monkeypatch, caplog, output, live_settings=None):
    questions = {case["question"]: case for case in LABELS}
    packed = []
    ranked = []

    async def scripted_provider(_instructions, prompt):
        payload = json.loads(prompt)
        excerpts = payload["evidence"]
        packed.extend([row["path"], row["start_line"], row["end_line"]] for row in excerpts)
        label = questions[payload["question"]]
        expected = references(label)
        emitted = []
        found = set()
        for row in excerpts:
            lines = sorted(
                line
                for path, line in expected - found
                if path == row["path"] and row["start_line"] <= line <= row["end_line"]
            )
            if lines:
                emitted.extend(
                    {"id": row["id"], "start_line": line, "end_line": line} for line in lines
                )
                found.update((row["path"], line) for line in lines)
        if not emitted:
            result = {"status": "insufficient_evidence", "claims": []}
        else:
            full = found == expected
            result = {
                "status": "answered" if full else "partial",
                "claims": [
                    {
                        "text": label["claim"] if full else "Some labeled lines were found.",
                        "evidence": emitted[:8],
                    }
                ],
                "uncertainty": None if full else "Some labeled evidence is absent.",
            }
        return Generation(json.dumps(result), {})

    if live_settings is None:
        app, db = build_test_app(monkeypatch)
        provider, _ = configure_test_app(app, db, real=True)
        monkeypatch.setattr(provider, "generate", scripted_provider)
    else:
        app = create_app(live_settings)
        pack = service.pack

        def record_evidence(*args):
            prompt, evidence, size = pack(*args)
            packed.extend(
                [row["path"], row["start_line"], row["end_line"]]
                for row in json.loads(prompt)["evidence"]
            )
            return prompt, evidence, size

        monkeypatch.setattr(service, "pack", record_evidence)
    caplog.set_level("INFO", logger="repolens.rag")
    runs = []
    with TestClient(app) as client:
        app.state.settings.mutation_limit_per_minute = 150
        _, archive = snapshot_archive()
        session(client)
        github_statistics = None
        if live_settings is not None:
            imported = client.post(
                "/api/v1/repositories/github",
                headers=ORIGIN,
                json={"url": "https://github.com/octocat/Spoon-Knife"},
            )
            assert imported.status_code == 202
            github_job = job_result(client, imported.json(), timeout=600)
            assert github_job["stage"] == "ready", github_job.get("error")
            github_statistics = github_job["statistics"]
        job = job_result(client, upload(client, archive), timeout=600 if live_settings else 150)
        assert job["stage"] == "ready", job
        chat = app.state.chat
        retrieve = chat.retriever.retrieve

        async def record_candidates(scope, query, metrics):
            assert scope.snapshot_id == job["snapshot_id"]
            rows = await retrieve(scope, query, metrics)
            ranked.extend([row["path"], row["start_line"], row["end_line"]] for row in rows)
            return rows

        monkeypatch.setattr(chat.retriever, "retrieve", record_candidates)
        for mode in ("vector", "keyword", "hybrid"):
            chat.retriever.settings = chat.settings = chat.settings.model_copy(
                update={
                    "retrieval_mode": mode,
                    "retrieval_limit": 8,
                    "rag_max_evidence": 8,
                    "retrieval_expansion_seeds": 4 if mode == "hybrid" else 0,
                }
            )
            thread = create_thread(client, job["repo_id"])
            rows = []
            for label in LABELS:
                packed.clear()
                ranked.clear()
                before = perf_counter()
                response = submit(client, thread, label["question"])
                http_ms = round((perf_counter() - before) * 1000, 2)
                assert response.status_code == 200, response.text
                turn = response.json()
                if live_settings is None:
                    assert turn["state"] == "completed", turn.get("error")
                answer = turn.get("answer") or {"status": "error", "claims": [], "citations": []}
                if live_settings is not None:
                    for citation in answer["citations"]:
                        query = parse_qs(urlsplit(citation["href"]).query)
                        assert query["repo"] == [job["repo_id"]]
                        assert query["snapshot"] == [job["snapshot_id"]]
                        source = client.get(
                            f"/api/v1/repositories/{job['repo_id']}/snapshots/"
                            f"{job['snapshot_id']}/files/{query['file'][0]}"
                        )
                        assert source.status_code == 200
                        file = source.json()
                        assert file["path"] == citation["path"]
                        assert (
                            1
                            <= citation["start_line"]
                            <= citation["end_line"]
                            <= file["line_count"]
                        )
                request_id = response.headers["x-request-id"]
                metrics = next(
                    json.loads(record.message)
                    for record in reversed(caplog.records)
                    if record.name == "repolens.rag" and request_id in record.message
                )
                rows.append(
                    {
                        "id": label["id"],
                        "status": answer["status"],
                        "evidence": list(packed),
                        "claims": [claim["text"] for claim in answer["claims"]],
                        "retrieved": list(ranked),
                        "citation_valid": (
                            True
                            if answer["citations"]
                            else False
                            if metrics.get("citation_validation") == "rejected"
                            else None
                        ),
                        "error_code": (turn.get("error") or {}).get("code"),
                        "citations": [
                            [item["path"], item["start_line"], item["end_line"]]
                            for item in answer["citations"]
                        ],
                        "timings": {
                            "http_ms": http_ms,
                            **{
                                key: metrics[key]
                                for key in (
                                    "retrieval_ms",
                                    "generation_ms",
                                    "duration_ms",
                                )
                                if key in metrics
                            },
                        },
                        "usage": metrics.get("usage", {}),
                    }
                )
            runs.append({"mode": mode, "results": rows, "summary": score(LABELS, rows)})
        report = {
            "kind": (
                "live Atlas and Groq with real MiniLM"
                if live_settings is not None
                else "real MiniLM with local ranked retrieval and scripted answers"
            ),
            "dataset": "questions-v2.json",
            "snapshot_revision": job["provenance"]["revision"],
            "model_revision": chat.settings.embedding_revision,
            "embedding_dimensions": 384,
            "zip_statistics": job["statistics"],
            "github_statistics": github_statistics,
            "settings": {
                "retrieval_limit": 8,
                "max_evidence": 8,
                "context_budget": chat.settings.rag_context_budget,
                "groq_model": chat.settings.groq_model if live_settings is not None else None,
            },
            "semantic_review": None,
            "runs": runs,
        }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2), encoding="utf-8")
