from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient
from pymongo.errors import ServerSelectionTimeoutError

from app import main
from app.config import Settings
from app.rag.providers import GroqGenerator
from app.smoke import INDEX_ROOT, index_model
from app.storage.mongo import RepositoryScope
from app.storage.sessions import Sessions


def settings(**overrides) -> Settings:
    return Settings(_env_file=None, mongodb_uri=None, groq_api_key=None, **overrides)


def test_configuration_loads_environment_without_exposing_secrets(
    monkeypatch, tmp_path: Path
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("MONGODB_URI=\nREPOLENS_GROQ_API_KEY=\n", encoding="utf-8")
    monkeypatch.delenv("MONGODB_URI", raising=False)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    assert Settings(_env_file=env_file).mongodb_uri is None
    monkeypatch.setenv("GROQ_API_KEY", "sensitive-test-value")
    config = Settings(_env_file=env_file)
    assert config.groq_api_key.get_secret_value() == "sensitive-test-value"
    assert "sensitive-test-value" not in repr(config)


def test_ready_reports_mongo_ping_and_groq_configuration() -> None:
    app = main.create_app(settings())
    with TestClient(app) as client:
        command = AsyncMock(return_value={"ok": 1})
        app.state.mongo = SimpleNamespace(admin=SimpleNamespace(command=command))
        app.state.generator = object()
        ready = client.get("/api/v1/health/ready")
        assert ready.status_code == 200
        assert ready.json() == {"status": "ready", "mongodb": "connected", "groq": "configured"}
        command.assert_awaited_once_with("ping")


def test_health_runs_without_provider_credentials() -> None:
    with TestClient(main.create_app(settings())) as client:
        live = client.get("/api/v1/health/live")
        assert live.status_code == 200
        assert live.json() == {"status": "alive"}
        assert len(live.headers["X-Request-ID"]) == 32
        assert live.headers["Cache-Control"] == "no-store"
        ready = client.get("/api/v1/health/ready")
        assert ready.status_code == 503
        assert ready.json() == {
            "status": "unavailable",
            "mongodb": "unconfigured",
            "groq": "unconfigured",
        }


def test_unreachable_mongo_returns_safe_status_and_client_closes(monkeypatch) -> None:
    client = SimpleNamespace(
        admin=SimpleNamespace(command=AsyncMock(side_effect=ServerSelectionTimeoutError("secret"))),
        close=AsyncMock(),
    )

    class MockClient:
        admin = client.admin
        close = client.close

        def __getitem__(self, _key):
            class Database(dict):
                chunks = files = conversations = messages = object()

            return Database(sessions=object())

    monkeypatch.setattr(main, "create_client", lambda _: MockClient())
    monkeypatch.setattr(
        main.Repositories, "recover", AsyncMock(side_effect=ServerSelectionTimeoutError("secret"))
    )
    with TestClient(main.create_app(settings())) as http:
        response = http.get("/api/v1/health/ready")
        assert response.status_code == 503
        assert response.json()["mongodb"] == "unreachable"
        assert "secret" not in response.text
    client.close.assert_awaited_once()


def test_sessions_enforce_origin_and_persist_only_hash() -> None:
    collection = SimpleNamespace(find_one=AsyncMock(), insert_one=AsyncMock())
    collection.find_one.return_value = None
    app = main.create_app(settings())
    with TestClient(app) as client:
        app.state.sessions = Sessions(collection, 300)
        denied = client.post("/api/v1/sessions", headers={"Origin": "https://invalid.example"})
        assert denied.status_code == 403
        assert denied.json()["error"]["request_id"] == denied.headers["x-request-id"]
        collection.insert_one.assert_not_awaited()

        headers = {"Origin": "http://localhost:5173"}
        created = client.post("/api/v1/sessions", headers=headers)
        assert created.status_code == 201
        token = created.cookies["repolens_session"]
        assert "HttpOnly" in created.headers["Set-Cookie"]
        assert "SameSite=lax" in created.headers["Set-Cookie"]
        saved = collection.insert_one.await_args.args[0]
        assert token not in str(saved)
        assert saved["expires_at"] > datetime.now(UTC)
        collection.find_one.return_value = saved
        restored = client.post("/api/v1/sessions", headers=headers)
        assert restored.status_code == 200
        assert restored.json() == created.json()
        query = collection.find_one.await_args.args[0]
        assert query["_id"] == saved["_id"]
        assert "$gt" in query["expires_at"]
        collection.insert_one.assert_awaited_once()


def test_scope_filters_include_workspace_repo_and_snapshot() -> None:
    assert RepositoryScope("a", "b", "c").filters() == {
        "workspace_id": "a",
        "repo_id": "b",
        "snapshot_id": "c",
    }


def test_error_contract_for_unknown_path_and_unconfigured_sessions() -> None:
    with TestClient(main.create_app(settings())) as client:
        missing = client.get("/api/v1/missing")
        assert missing.status_code == 404
        assert missing.json()["error"]["code"] == "http_error"
        response = client.post("/api/v1/sessions", headers={"Origin": "http://localhost:5173"})
        assert response.status_code == 503
        assert response.json()["error"]["code"] == "storage_unavailable"


def test_index_specs_use_the_same_scope_and_embedding_dimensions() -> None:
    vector = index_model(INDEX_ROOT / "chunks_vector.v1.json").document
    lexical = index_model(INDEX_ROOT / "chunks_lexical.v1.json").document
    fields = vector["definition"]["fields"]
    assert fields[0]["numDimensions"] == 384
    scope_fields = set(RepositoryScope("a", "b", "c").filters())
    assert {field["path"] for field in fields if field["type"] == "filter"} == scope_fields
    mapping = lexical["definition"]["mappings"]["fields"]
    assert all(mapping[field]["type"] == "token" for field in scope_fields)


def test_groq_interface_requests_json_using_configured_model(monkeypatch) -> None:
    import asyncio

    choice = SimpleNamespace(message=SimpleNamespace(content='{"ok": true}'))
    create = AsyncMock(return_value=SimpleNamespace(choices=[choice]))
    fake = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    monkeypatch.setattr("app.rag.providers.AsyncGroq", lambda **_: fake)
    provider = GroqGenerator(
        Settings(_env_file=None, groq_api_key="test-only", groq_model="configured-model")
    )
    assert asyncio.run(provider.generate_json("Return JSON", "Probe")) == {"ok": True}
    assert create.await_args.kwargs["model"] == "configured-model"
    assert create.await_args.kwargs["response_format"] == {"type": "json_object"}
