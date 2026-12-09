import asyncio
import io
import os
import re
import stat
import time
from copy import deepcopy
from types import SimpleNamespace
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

import httpx
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app import main
from app.config import Settings
from app.ingestion import github
from app.ingestion import jobs as job_service
from app.ingestion.archive import SourceArchive
from app.ingestion.chunking import fit_spans, input_text, planned_spans
from app.ingestion.errors import IngestionError
from app.ingestion.github import archive_redirect, parse_github
from app.ingestion.parsing import analyze
from app.storage.repositories import Repositories

ORIGIN = {"Origin": "http://localhost:5173"}
REAL_EMBEDDING = bool(os.getenv("REPOLENS_RUN_REAL_EMBEDDING_SMOKE"))
SMOKE_PROVIDERS = "real MiniLM and test storage/search" if REAL_EMBEDDING else "simulated providers"


def fixture_zip(entries) -> bytes:
    output = io.BytesIO()
    with ZipFile(output, "w", compression=ZIP_DEFLATED) as archive:
        for path, text in entries.items():
            archive.writestr(path, text)
    return output.getvalue()


def test_github_unresolved_ref_is_actionable(monkeypatch):
    class Metadata(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'{"default_branch":"main"}'

    def respond(request):
        if "/commits/" in request.url.path:
            return httpx.Response(422)
        return httpx.Response(200, stream=Metadata())

    client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    monkeypatch.setattr(github.httpx, "AsyncClient", lambda **_: client)
    source = parse_github("https://github.com/example/project", "retired-branch")
    with pytest.raises(IngestionError, match="Check the reference") as exc:
        asyncio.run(github.fetch_github(source, 1024))
    assert exc.value.code == "github_ref_not_found"


def test_member_function_assignment_has_a_qualified_symbol():
    source = "module.exports.publish = function (value) {\n  return value;\n};\n"
    analysis = analyze("lib/channel.js", source)
    assert [(s.name, s.kind, s.start_line, s.end_line) for s in analysis.symbols] == [
        ("module.exports.publish", "function", 1, 3),
    ]


@pytest.mark.parametrize(
    "url",
    [
        "http://github.com/o/r",
        "https://github.com.evil.example/o/r",
        "https://user@github.com/o/r",
        "https://github.com:443/o/r",
        "https://github.com/o/r?ref=test",
        "https://github.com/o/..",
        "https://github.com/o/r/tree/main",
        "https://github.com/o/%2e%2e",
    ],
)
def test_github_url_allowlist(url):
    with pytest.raises(IngestionError, match="public GitHub"):
        parse_github(url, None)


def test_github_refs_and_redirects():
    result = parse_github("https://GitHub.com/Octocat/Spoon-Knife.git", "release/stable")
    assert result.url == "https://github.com/octocat/spoon-knife"
    assert result.ref == "release/stable"
    with pytest.raises(IngestionError) as rejected:
        parse_github(result.url, "../other")
    assert rejected.value.code == "invalid_ref"
    origin = "https://api.github.com/repos/octocat/spoon-knife/zipball/123"
    assert archive_redirect(origin, "https://codeload.github.com/a/b/zip/123").startswith(
        "https://codeload.github.com/"
    )
    for location in (
        "http://codeload.github.com/a",
        "https://127.0.0.1/archive",
        "//codeload.github.com@evil.example/a",
        "/other",
    ):
        with pytest.raises(IngestionError, match="redirect"):
            archive_redirect(origin, location)


@pytest.mark.parametrize(
    "entries",
    [
        {"../out": "x"},
        {"/absolute": "x"},
        {"C:/outside": "x"},
        {"a.py": "x", "A.py": "duplicate"},
        {"dir": "x", "dir/a.py": "collision"},
    ],
)
def test_unsafe_archives(entries):
    with pytest.raises(IngestionError) as exc:
        list(SourceArchive(fixture_zip(entries), Settings(_env_file=None), False))
    assert exc.value.code == "unsafe_archive"


def test_symlink_and_expansion_limits():
    symlink = ZipInfo("link")
    symlink.create_system = 3
    symlink.external_attr = (stat.S_IFLNK | 0o777) << 16
    backslash = fixture_zip({"a/outside": "x"}).replace(b"a/outside", b"a\\outside")
    with pytest.raises(IngestionError, match="unsafe path"):
        list(SourceArchive(backslash, Settings(_env_file=None), False))
    with pytest.raises(IngestionError, match="linked"):
        list(SourceArchive(fixture_zip({symlink: "target"}), Settings(_env_file=None), False))
    for config in (
        {"archive_max_ratio": 2},
        {"archive_expanded_bytes": 10},
        {"archive_max_entries": 1},
    ):
        with pytest.raises(IngestionError) as exc:
            list(
                SourceArchive(
                    fixture_zip({"main.py": "a" * 2000, "test.py": "x"}),
                    Settings(_env_file=None, **config),
                    False,
                )
            )
        assert exc.value.code == "archive_limit"


def test_filtering_secret_masking_and_line_coordinates():
    original = 'password = "synthetic-private-value"\r\n\r\ndef okay():\r\n    return 1\r\n'
    archive = SourceArchive(
        fixture_zip(
            {
                "root/main.py": original,
                "root/.env": "secret=value",
                "root/node_modules/dep.js": "code",
                "root/blob.bin": b"foo\x00",
            }
        ),
        Settings(_env_file=None),
        True,
    )
    (source,) = list(archive)
    assert archive.discovered == 4
    assert archive.skipped == {"sensitive": 1, "generated_or_vendor": 1, "binary": 1}
    assert source.path == "main.py"
    assert "synthetic-private-value" not in source.source
    assert len(source.source) == len(original.replace("\r\n", "\n"))
    assert analyze(source.path, source.source).symbols[0].start_line == 3


@pytest.mark.parametrize(
    ("path", "source", "parser", "kind"),
    [
        (
            "routes.py",
            'from .logic import greet\n@app.get("/hello")\ndef route():\n    return greet()\n',
            "ast",
            "function",
        ),
        (
            "routes.js",
            'import { greet } from "./logic";\n'
            'app.get("/hello", greet);\nexport function route() {}\n',
            "tree-sitter",
            "function",
        ),
        (
            "routes.ts",
            'import { greet } from "./logic";\n'
            'app.get("/hello", greet);\nexport const route = (): string => "ok";\n',
            "tree-sitter",
            "function",
        ),
        ("guide.md", "# Intro\nText\n\n## Next\nMore\n", "headings", "heading"),
    ],
)
def test_language_parsers(path, source, parser, kind):
    result = analyze(path, source)
    assert result.parser == parser
    assert result.symbols[0].kind == kind
    if parser != "headings":
        assert result.imports
        assert result.routes[0] == {"method": "GET", "path": "/hello", "line": 2}


def test_python_methods_and_fallback():
    assert [
        symbol.kind for symbol in analyze("x.py", "class Foo:\n def x(self): pass").symbols
    ] == [
        "class",
        "method",
    ]
    assert analyze("x.py", "def broken(").parser == "lines"
    assert analyze("x.ts", "const = ;").parser == "lines"


class TestEmbedder:
    __test__ = False
    dimensions = 384

    async def token_lengths(self, texts):
        return [len(re.findall(r"\w+|[^\w\s]", text)) + 2 for text in texts]

    async def embed(self, texts):
        assert all(length <= 256 for length in await self.token_lengths(texts))
        return [[1.0, *([0.0] * 383)] for _ in texts]


def test_long_line_is_split_without_losing_source_coordinates():
    source = "# Header\n" + "x + " * 1000 + "\nend"
    analysis = analyze("long.md", source)
    offsets, spans = planned_spans(source, analysis.symbols)
    model = TestEmbedder()
    result = asyncio.run(fit_spans("long.md", source, offsets, spans, model))
    assert len(result) > 4
    assert "".join(source[span.start : span.end] for span in result) == source
    assert all(span.symbol.name == "Header" for span in result)
    lengths = asyncio.run(
        model.token_lengths([input_text("long.md", source, span) for span in result])
    )
    assert max(lengths) <= 256


def matches(doc, query):
    for key, value in query.items():
        if key == "$or":
            if not any(matches(doc, branch) for branch in value):
                return False
            continue
        actual = doc
        for field in key.split("."):
            actual = actual.get(field) if isinstance(actual, dict) else None
        if isinstance(value, dict):
            if "$regex" in value and not re.search(
                value["$regex"],
                actual or "",
                re.I if value.get("$options") == "i" else 0,
            ):
                return False
            if "$in" in value and not any(
                candidate in value["$in"]
                for candidate in (actual if isinstance(actual, list) else [actual])
            ):
                return False
            if "$gt" in value and (actual is None or not actual > value["$gt"]):
                return False
            if "$gte" in value and (actual is None or actual < value["$gte"]):
                return False
            if "$lte" in value and (actual is None or actual > value["$lte"]):
                return False
            if "$ne" in value and actual == value["$ne"]:
                return False
            if "$exists" in value and (key in doc) != value["$exists"]:
                return False
        elif actual != value:
            return False
    return True


class Cursor:
    def __init__(self, docs):
        self.docs = docs

    async def __aiter__(self):
        for doc in self.docs:
            yield doc

    def sort(self, key, direction=1):
        for field, order in reversed(key if isinstance(key, list) else [(key, direction)]):
            self.docs.sort(key=lambda doc: doc[field], reverse=order < 0)
        return self

    def skip(self, offset):
        self.docs = self.docs[offset:]
        return self

    def limit(self, limit):
        self.docs = self.docs[:limit]
        return self

    async def to_list(self):
        return self.docs


class Collection:
    def __init__(self):
        self.docs = {}

    def find(self, query, fields=None):
        docs = [deepcopy(doc) for doc in self.docs.values() if matches(doc, query)]
        if fields:
            includes = {key for key, include in fields.items() if include} | {"_id"}
            docs = [
                {
                    key: value
                    for key, value in doc.items()
                    if (not any(fields.values()) or key in includes) and fields.get(key, 1)
                }
                for doc in docs
            ]
        return Cursor(docs)

    async def find_one(self, query, fields=None):
        return next(iter(self.find(query, fields).docs), None)

    async def insert_one(self, doc):
        assert doc["_id"] not in self.docs
        self.docs[doc["_id"]] = deepcopy(doc)

    async def update_one(self, query, updates, upsert=False):
        doc = self.docs.get(query["_id"])
        if doc is None and upsert:
            doc = {**query, **updates.get("$setOnInsert", {})}
            self.docs[doc["_id"]] = doc
        if doc and matches(doc, query):
            doc.update(updates.get("$set", {}))
            for key in updates.get("$unset", {}):
                doc.pop(key, None)
            for key, value in updates.get("$inc", {}).items():
                doc[key] += value
            return SimpleNamespace(matched_count=1)
        return SimpleNamespace(matched_count=0)

    async def find_one_and_update(self, query, updates, return_document):
        assert return_document
        result = await self.update_one(query, updates)
        return deepcopy(self.docs[query["_id"]]) if result.matched_count else None

    async def bulk_write(self, requests, ordered):
        assert not ordered
        for request in requests:
            self.docs[request._doc["_id"]] = deepcopy(request._doc)

    async def delete_many(self, query):
        for key in [key for key, doc in self.docs.items() if matches(doc, query)]:
            del self.docs[key]


class MemoryDB:
    def __init__(self):
        self.collections = {}

    def __getitem__(self, name):
        return self.collections.setdefault(name, Collection())

    __getattr__ = __getitem__


@pytest.fixture
def application(monkeypatch):
    return build_test_app(monkeypatch)


def build_test_app(monkeypatch):
    db = MemoryDB()

    class Client:
        def __getitem__(self, _database):
            return db

        async def close(self):
            pass

    async def search(_store, scope, sample, _timeout):
        assert sample["snapshot_id"] == scope.snapshot_id
        assert len(sample["vector"]) == 384
        assert sample["_id"] in db.chunks.docs
        await asyncio.sleep(0.05)

    monkeypatch.setattr(main, "create_client", lambda _: Client())
    if not REAL_EMBEDDING:
        monkeypatch.setattr(main, "MiniLMEmbedder", lambda _: TestEmbedder())
    monkeypatch.setattr(Repositories, "wait_for_search", search)
    app = main.create_app(Settings(_env_file=None, mongodb_uri=None, groq_api_key=None))
    return app, db


def job_result(client, job, timeout=4):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = client.get(f"/api/v1/jobs/{job['_id']}")
        assert result.status_code == 200
        state = result.json()
        if state["stage"] in {"ready", "failed", "interrupted"}:
            return state
        time.sleep(0.02 if timeout <= 4 else 0.25)
    pytest.fail("Ingestion job failed to reach a terminal stage")


def session(client):
    response = client.post("/api/v1/sessions", headers=ORIGIN)
    assert response.status_code == 201
    return response.cookies["repolens_session"]


def upload(client, archive):
    response = client.post(
        "/api/v1/repositories/zip",
        headers=ORIGIN,
        files={"file": ("sample.zip", archive, "application/zip")},
    )
    assert response.status_code == 202, response.text
    return response.json()


def test_zip_api_smoke_and_workspace_snapshot_isolation(application):
    app, db = application
    archive = fixture_zip(
        {
            "service/api.py": 'from .logic import greet\n@app.get("/greet")\n'
            "def handler():\n    return greet()\n",
            "service/logic.py": 'def greet():\n    return "hello"\n',
            "web/index.ts": 'import { client } from "./client";\n'
            "export const run = () => client();\n",
            "web/client.ts": 'export const client = () => "/greet";\n',
            "docs.md": "# Demo\nControlled repository\n",
            "package.json": '{"dependencies":{"express":"^5"}}',
            ".env": "private=excluded",
        }
    )
    with TestClient(app) as client:
        first_token = session(client)
        job = upload(client, archive)
        with client.websocket_connect(
            f"/api/v1/jobs/{job['_id']}/events", headers=ORIGIN
        ) as socket:
            event = socket.receive_json()
            assert event["_id"] == job["_id"]
            assert event["sequence"] >= 0
        result = job_result(client, job, timeout=120 if REAL_EMBEDDING else 4)
        assert result["stage"] == "ready", result
        assert result["sequence"] >= 5
        stats = result["statistics"]
        assert stats["discovered_files"] == 7
        assert stats["indexed_files"] == 6
        assert stats["functions"] == 4
        assert stats["endpoint_count"] == 1
        assert stats["dependencies"] == ["express"]
        assert stats["skipped"] == {"sensitive": 1}
        assert stats["chunks"] == len(db.chunks.docs)
        handler = next(chunk for chunk in db.chunks.docs.values() if chunk["symbol"] == "handler")
        assert (handler["start_line"], handler["end_line"]) == (2, 4)
        assert any("service/logic.py" in hint["candidate_paths"] for hint in handler["references"])
        assert all(len(chunk["vector"]) == 384 for chunk in db.chunks.docs.values())
        assert stats["duration_ms"] > 0
        if REAL_EMBEDDING:
            vectors = [chunk["vector"] for chunk in db.chunks.docs.values()]
            assert vectors[0] != vectors[-1]
            assert sum(value * value for value in vectors[0]) == pytest.approx(1.0, abs=1e-5)
        print(f"Controlled ZIP, {SMOKE_PROVIDERS}: {stats}")
        assert upload(client, archive)["_id"] == job["_id"]

        root = f"/api/v1/repositories/{job['repo_id']}/snapshots/{job['snapshot_id']}"
        assert client.get(root + "/overview").json()["statistics"] == stats
        children = client.get(root + "/tree", params={"parent": "service"}).json()["items"]
        file_id = children[0]["file_id"]
        assert "def handler" in client.get(root + "/files/" + file_id).json()["source"]
        assert (
            client.get(root.replace(job["snapshot_id"], "wrong") + "/files/" + file_id).status_code
            == 404
        )
        client.cookies.clear()
        session(client)
        assert client.get(root + "/tree").status_code == 404
        assert client.get(f"/api/v1/jobs/{job['_id']}").status_code == 404
        assert client.get("/api/v1/repositories").json()["items"] == []
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect(f"/api/v1/jobs/{job['_id']}/events", headers=ORIGIN):
                pytest.fail("Cross-workspace WebSocket was accepted")
        client.cookies.clear()
        client.cookies.set("repolens_session", first_token)
        assert client.get(root + "/tree").status_code == 200


def test_failed_zip_is_unpublished_and_retries_with_new_snapshot(application):
    app, db = application
    archive = fixture_zip({"../outside": "unsafe"})
    with TestClient(app) as client:
        session(client)
        first = job_result(client, upload(client, archive))
        second = job_result(client, upload(client, archive))
        assert first["stage"] == second["stage"] == "failed"
        assert first["error"]["code"] == "unsafe_archive"
        assert first["repo_id"] == second["repo_id"]
        assert first["snapshot_id"] != second["snapshot_id"]
        assert not db.files.docs and not db.chunks.docs and not db.snapshots.docs


def test_github_retry_reuses_identity_and_partial_failure_cleans_staging(application, monkeypatch):
    app, db = application
    archive = fixture_zip({"owner-repo-sha/main.py": "def inspect_me():\n    return 1\n"})
    requests = []

    async def fetch(target, _limit):
        requests.append(target.ref)
        return "a" * 40, archive, target.ref

    async def indexing_failed(_store, _scope, _sample, _timeout):
        raise IngestionError("search_not_ready", "Atlas visibility timeout.")

    original = Repositories.wait_for_search
    monkeypatch.setattr(job_service, "fetch_github", fetch)
    monkeypatch.setattr(Repositories, "wait_for_search", indexing_failed)
    with TestClient(app) as client:
        session(client)
        body = {"url": "https://github.com/octocat/Spoon-Knife", "ref": "release/test"}
        first = client.post("/api/v1/repositories/github", json=body, headers=ORIGIN).json()
        assert job_result(client, first)["error"]["code"] == "search_not_ready"
        assert not db.files.docs and not db.chunks.docs and not db.snapshots.docs

        monkeypatch.setattr(Repositories, "wait_for_search", original)
        retry = client.post(f"/api/v1/jobs/{first['_id']}/retry", headers=ORIGIN)
        assert retry.status_code == 202
        second = job_result(client, retry.json())
        assert second["repo_id"] == first["repo_id"]
        assert second["snapshot_id"] != first["snapshot_id"]
        assert second["stage"] == "ready"

        repeat = client.post("/api/v1/repositories/github", json=body, headers=ORIGIN).json()
        third = job_result(client, repeat)
        assert third["snapshot_id"] == second["snapshot_id"]
        assert third["reused_snapshot"] and len(db.snapshots.docs) == 1
        assert requests == ["release/test"] * 3


@pytest.mark.skipif(not os.getenv("REPOLENS_RUN_PUBLIC_SMOKE"), reason="Requires GitHub network")
def test_public_github_smoke(application):
    app, db = application
    with TestClient(app) as client:
        session(client)
        creation = client.post(
            "/api/v1/repositories/github",
            headers=ORIGIN,
            json={"url": "https://github.com/octocat/Spoon-Knife"},
        )
        assert creation.status_code == 202
        job = job_result(client, creation.json(), timeout=100)
        assert job["stage"] == "ready", job
        snapshot = next(iter(db.snapshots.docs.values()))
        assert re.fullmatch(r"[a-f0-9]{40}", snapshot["provenance"]["revision"])
        assert any(file["path"].startswith("README") for file in db.files.docs.values())
        print(
            f"Public GitHub, {SMOKE_PROVIDERS}:",
            snapshot["provenance"]["revision"],
            job["statistics"],
        )
