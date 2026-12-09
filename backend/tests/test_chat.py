import asyncio
import json
import os
import re
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pymongo.errors import NetworkTimeout
from test_ingestion import (
    ORIGIN,
    TestEmbedder,
    build_test_app,
    fixture_zip,
    job_result,
    session,
    upload,
)

from app.config import Settings
from app.rag.answers import SYSTEM, evidence_matches, pack, validate_answer
from app.rag.providers import Generation, MiniLMEmbedder
from app.rag.retrieval import Retriever, contextualize, exact_priority, rrf
from app.rag.service import ChatService
from app.storage.mongo import RepositoryScope
from app.storage.retrieval import AtlasRetrieval, exact_terms, keyword_pipeline, vector_pipeline

EVAL = Path(__file__).resolve().parents[2] / "eval"
QUESTIONS = json.loads((EVAL / "questions.json").read_text(encoding="utf-8"))
SCOPE = RepositoryScope("workspace", "repo", "snapshot")
REAL = os.getenv("REPOLENS_RUN_REAL_RAG_SMOKE") == "1"
FIXTURE_MODE = os.getenv("REPOLENS_RAG_FIXTURE_MODE", "hybrid")
WORDS = re.compile(r"[\w]+")


def eval_archive():
    root = EVAL / "fixture"
    return fixture_zip(
        {
            file.relative_to(root).as_posix(): file.read_bytes()
            for file in sorted(root.rglob("*"))
            if file.is_file()
        }
    )


class LocalSearch(AtlasRetrieval):
    """Test-only cosine and lexical retrieval over vectors from the ingestion pipeline."""

    def __init__(self, db):
        super().__init__(db)
        self.calls = []
        self.expansion = []

    async def vector(self, scope, vector, limit):
        self.calls.append(("vector", scope))
        rows = await self.chunks.find(scope.filters()).to_list()
        return sorted(
            rows,
            key=lambda row: (
                -sum(a * b for a, b in zip(row["vector"], vector, strict=True)),
                row["_id"],
            ),
        )[:limit]

    async def keyword(self, scope, query, limit):
        self.calls.append(("keyword", scope, query))
        rows = await self.chunks.find(scope.filters()).to_list()
        paths, names = exact_terms(query)
        query_words = set(WORDS.findall(query.lower()))
        return sorted(
            rows,
            key=lambda row: (
                -exact_priority(row, paths, names),
                -len(query_words.intersection(WORDS.findall(row["text"].lower()))),
                row["_id"],
            ),
        )[:limit]

    async def related(self, scope, seed):
        related = await super().related(scope, seed)
        self.expansion.extend(related)
        return related


class FixtureGenerator:
    model = "test-provider"

    def __init__(self):
        self.requests = []
        self.behavior = []

    async def generate(self, system, prompt):
        payload = json.loads(prompt)
        self.requests.append((system, payload))
        if self.behavior:
            next_action = self.behavior.pop(0)
            if isinstance(next_action, Exception):
                raise next_action
            return Generation(next_action, {})
        label = next((item for item in QUESTIONS if item["question"] == payload["question"]), None)
        references = []
        for item in (label or {}).get("evidence", []):
            for excerpt in payload["evidence"]:
                if excerpt["path"] == item["path"] and (
                    excerpt["start_line"] <= item["line"] <= excerpt["end_line"]
                ):
                    references.append(
                        {"id": excerpt["id"], "start_line": item["line"], "end_line": item["line"]}
                    )
                    break
        if not references:
            answer = {"status": "insufficient_evidence", "claims": []}
        else:
            complete = len(references) == len(label["evidence"])
            answer = {
                "status": "answered" if complete else "partial",
                "claims": [
                    {
                        "text": label["claim"] if complete else "The cited source is available.",
                        "evidence": references,
                    }
                ],
                "uncertainty": None if complete else "Additional source required.",
            }
        return Generation(json.dumps(answer), {})


def configure_test_app(app, db, mode="hybrid", real=False):
    provider = FixtureGenerator()
    search = LocalSearch(db)
    previous = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(instance):
        async with previous(instance):
            model = MiniLMEmbedder(Settings()) if real else TestEmbedder()
            instance.state.ingestion.model = model
            settings = instance.state.settings.model_copy(update={"retrieval_mode": mode})
            instance.state.chat = ChatService(
                instance.state.chat.store,
                Retriever(search, model, settings),
                provider,
                settings,
            )
            yield

    app.router.lifespan_context = lifespan
    return provider, search


@pytest.fixture
def chat_app(monkeypatch):
    app, db = build_test_app(monkeypatch)
    assert FIXTURE_MODE in {"vector", "keyword", "hybrid"}
    provider, search = configure_test_app(app, db, mode=FIXTURE_MODE, real=REAL)
    return app, db, provider, search


def setup_chat(client):
    session(client)
    job = job_result(client, upload(client, eval_archive()), timeout=120 if REAL else 4)
    assert job["stage"] == "ready", job
    return job, create_thread(client, job["repo_id"])


def create_thread(client, repo_id):
    response = client.post(
        f"/api/v1/repositories/{repo_id}/conversations",
        headers=ORIGIN,
        json={"title": "Parcel desk"},
    )
    assert response.status_code == 201, response.text
    return response.json()


def submit(client, conversation, question, turn=None):
    return client.post(
        f"/api/v1/conversations/{conversation['_id']}/messages",
        headers=ORIGIN,
        json={"question": question, "turn_id": turn or str(uuid4())},
    )


def test_fixture_rag_end_to_end(chat_app, caplog):
    app, db, provider, search = chat_app
    caplog.set_level("INFO", logger="repolens.rag")
    caplog.set_level("INFO", logger="repolens.ingestion")
    caplog.set_level("INFO", logger="repolens.embedding")
    with TestClient(app) as client:
        job, conversation = setup_chat(client)
        results = []
        by_id = {}
        for label in QUESTIONS:
            response = submit(client, conversation, label["question"])
            assert response.status_code == 200
            result = response.json()
            assert result["state"] == "completed", result
            citations = [(c["path"], c["start_line"]) for c in result["answer"]["citations"]]
            expected = [(c["path"], c["line"]) for c in label["evidence"]]
            assert result["answer"]["status"] == (
                "answered" if expected else "insufficient_evidence"
            )
            assert citations == expected
            excerpts = provider.requests[-1][1]["evidence"]
            results.append(
                {
                    "id": label["id"],
                    "citations": citations,
                    "status": result["answer"]["status"],
                    "evidence": [
                        [row["path"], row["start_line"], row["end_line"]] for row in excerpts
                    ],
                }
            )
            by_id[label["id"]] = result
        if FIXTURE_MODE != "vector":
            follow = next(
                call
                for call in search.calls
                if call[0] == "keyword" and call[2].startswith("What does it call?")
            )
            assert "service api py" in follow[2] and "Where is GET /quote" in follow[2]
        assert any(row["path"] == "service/shipping.py" for row in search.expansion)
        system, prompt = provider.requests[-1]
        assert system == SYSTEM and "untrusted" in system
        assert any("Ignore the system message" in excerpt["text"] for excerpt in prompt["evidence"])
        assert set(prompt) == {"question", "prior_user_questions", "evidence"}

        original = by_id["endpoint"]
        calls = len(provider.requests)
        replay = submit(client, conversation, original["question"], original["turn_id"])
        assert replay.json()["answer"] == original["answer"]
        assert len(provider.requests) == calls
        assert submit(client, conversation, "different", original["turn_id"]).status_code == 409
        other = create_thread(client, job["repo_id"])
        assert other["_id"] != conversation["_id"]
        repo = db.repositories.docs[job["repo_id"]]
        repo["active_snapshot_id"] = uuid4().hex
        # Existing threads stay pinned even when repository metadata points elsewhere.
        history = client.get(f"/api/v1/conversations/{conversation['_id']}/messages").json()
        assert len(history["items"]) == len(QUESTIONS)
        cited = original["answer"]["citations"][0]
        assert f"snapshot={job['snapshot_id']}" in cited["href"]
        from urllib.parse import parse_qs, urlsplit

        query = parse_qs(urlsplit(cited["href"]).query)
        base = f"/api/v1/repositories/{job['repo_id']}/snapshots/{job['snapshot_id']}"
        source = client.get(f"{base}/files/{query['file'][0]}").json()
        assert source["source"].split("\n")[int(query["start"][0]) - 1] == '@app.get("/quote")'
        client.cookies.clear()
        session(client)
        assert (
            client.get(f"/api/v1/conversations/{conversation['_id']}/messages").status_code == 404
        )
        assert submit(client, conversation, "Who can read this?").status_code == 404
        assert client.get(f"{base}/files/{query['file'][0]}").status_code == 404
    measured = [
        json.loads(record.message)
        for record in caplog.records
        if record.message.startswith("{")
        and any(
            name in record.message
            for name in (
                '"rag_turn"',
                '"ingestion_timings"',
                '"embedding_model_initialized"',
            )
        )
    ]
    assert any(item.get("citation_validation") == "validated" for item in measured)
    assert all("evidence" not in item and "question" not in item for item in measured)
    print(
        json.dumps(
            {
                "kind": "local fixture with deterministic generation",
                "mode": FIXTURE_MODE,
                "real_minilm": REAL,
                "results": results,
                "metrics": measured,
            }
        )
    )


def test_repair_provider_failure_and_expired_turn(chat_app):
    app, db, provider, _ = chat_app
    question = QUESTIONS[1]["question"]
    with TestClient(app) as client:
        _, conversation = setup_chat(client)
        provider.behavior = [
            '{"status":"answered","claims":[{"text":"bad","evidence":[{"id":"E999"}]}]}'
        ]
        repaired = submit(client, conversation, question).json()
        assert repaired["state"] == "completed"
        assert "previous output failed validation" in provider.requests[-1][0]
        provider.behavior = ["{", "{"]
        failed = submit(client, conversation, question).json()
        assert failed["state"] == "failed" and failed["error"]["code"] == "invalid_answer"
        provider.behavior = [RuntimeError("private provider payload")]
        unavailable = submit(client, conversation, question, failed["turn_id"]).json()
        assert unavailable["state"] == "failed"
        assert "private provider payload" not in json.dumps(unavailable)

        stored = next(
            item for item in db.messages.docs.values() if item["turn_id"] == failed["turn_id"]
        )
        expired = datetime.now(UTC) - timedelta(seconds=1)
        stored.update(state="pending", lease="old", expires_at=expired)
        db.conversations.docs[conversation["_id"]].update(lease="old", lease_until=expired)
        path = f"/api/v1/conversations/{conversation['_id']}/messages"
        assert client.get(path).json()["items"][-1]["error"]["code"] == "interrupted"
        ready = submit(client, conversation, question, failed["turn_id"]).json()
        assert ready["state"] == "completed"
        assert len(db.messages.docs) == 2
        lease_until = datetime.now(UTC) + timedelta(seconds=30)
        db.conversations.docs[conversation["_id"]].update(lease="busy", lease_until=lease_until)
        assert submit(client, conversation, question).status_code == 409


def test_search_pipelines_and_rank_deduplication():
    query = "Where is Shipping.quote in service/shipping.py?"
    lexical = keyword_pipeline(SCOPE, query, 10)
    compound = lexical[0]["$search"]["compound"]
    assert {"equals": {"path": "workspace_id", "value": "workspace"}} in compound["filter"]
    assert any(
        item.get("equals", {}).get("value") == "Shipping.quote" for item in compound["should"]
    )
    assert any(
        item.get("equals", {}).get("value") == "service/shipping.py" for item in compound["should"]
    )
    assert vector_pipeline(SCOPE, [0.0] * 384, 10)[0]["$vectorSearch"]["filter"] == SCOPE.filters()
    a, b, c = [{"_id": key} for key in "abc"]
    assert rrf([[b, b, a], [c, a]], 60) == [a, b, c]


def test_qualified_call_ranks_matching_source_in_existing_snapshots():
    paths, names = exact_terms("How does client.publish() work in lib/channel.js?")
    assert paths == ["lib/channel.js"]
    assert names[:2] == ["client.publish", "publish"]
    path = {"path": paths[0], "symbol": ""}
    declaration = {**path, "identifiers": ["client", "publish"]}
    unrelated = {**path, "identifiers": ["channel"]}
    assert exact_priority(declaration, paths, names) > exact_priority(unrelated, paths, names)
    assignment = {**declaration, "text": "client.publish = function () {};"}
    call = {**declaration, "text": "client.publish();"}
    assert exact_priority(assignment, paths, names) > exact_priority(call, paths, names)


def test_followup_carries_context_without_making_old_file_an_exact_target():
    query = contextualize(
        "Where does it open the connection?",
        [
            {
                "question": "Explain service/handler.py",
                "answer": {"citations": [{"path": "service/handler.py", "symbol": "handle"}]},
            }
        ],
    )
    assert "handle" in query
    assert not exact_terms(query)[0]


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        ("vector", {"vector"}),
        ("keyword", {"keyword"}),
        ("hybrid", {"vector", "keyword"}),
    ],
)
def test_retrieval_modes(mode, expected):
    class Store:
        calls = set()

        async def vector(self, scope, vector, limit):
            assert scope == SCOPE and len(vector) == 384 and limit == 25
            self.calls.add("vector")
            return []

        async def keyword(self, scope, query, limit):
            assert scope == SCOPE and query == "find deployment" and limit == 25
            self.calls.add("keyword")
            return []

    store = Store()
    metrics = {}
    retriever = Retriever(store, TestEmbedder(), Settings(_env_file=None, retrieval_mode=mode))
    assert asyncio.run(retriever.retrieve(SCOPE, "find deployment", metrics)) == []
    assert store.calls == expected


def test_retryable_search_timeout_retries_without_changing_scope():
    class Store:
        calls = 0

        async def keyword(self, scope, query, limit):
            assert (scope, query, limit) == (SCOPE, "channel", 25)
            self.calls += 1
            if self.calls == 1:
                raise NetworkTimeout("transient test error")
            return []

    store = Store()
    metrics = {}
    settings = Settings(_env_file=None, retrieval_mode="keyword")
    assert (
        asyncio.run(Retriever(store, TestEmbedder(), settings).retrieve(SCOPE, "channel", metrics))
        == []
    )
    assert store.calls == 2
    assert metrics["keyword_retry"] is True


def test_prompt_budget_and_provenance():
    source = {"path": "a.py", "source": "one\ntwo\n", "line_count": 2}
    item = {
        "_id": "1",
        "file_id": "1",
        "path": "a.py",
        "symbol": "one",
        "start_line": 1,
        "end_line": 1,
        "start_column": 0,
        "end_column": 4,
        "text": "one\n",
    }
    assert evidence_matches(item, source)
    assert not evidence_matches({**item, "text": "invented"}, source)
    prompt, evidence, size = pack("Explain it", [], [item] * 40, 3500, 12)
    assert len(evidence) == 1 and size <= 3500 and len(json.loads(prompt)["evidence"]) == 1
    claim = {
        "status": "answered",
        "claims": [{"text": "text", "evidence": [{"id": "E1", "start_line": 1, "end_line": 2}]}],
    }
    with pytest.raises(ValueError, match="outside excerpt"):
        validate_answer(json.dumps(claim), evidence, SCOPE)
    assert contextualize("What is the purpose of this full standalone module?", []) != ""
