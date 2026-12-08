import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Event

import pytest
from fastapi.testclient import TestClient
from test_chat import configure_test_app, setup_chat, submit
from test_ingestion import ORIGIN, build_test_app, fixture_zip, job_result, session, upload

from app.config import Settings
from app.ingestion.archive import SourceArchive
from app.ingestion.errors import IngestionError
from app.ingestion.github import archive_redirect
from app.main import create_app


def test_chunked_body_budget_and_mutation_rate_limit():
    app = create_app(
        Settings(_env_file=None, json_body_max_bytes=4096, mutation_limit_per_minute=2)
    )
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/repositories/github",
            headers=ORIGIN,
            content=(b"x" * 2048 for _ in range(3)),
        )
        assert response.status_code == 413
        assert response.json()["error"]["code"] == "body_too_large"
        assert response.headers["X-Content-Type-Options"] == "nosniff"
        assert "request_id" in response.json()["error"]
        client.post("/api/v1/sessions", headers=ORIGIN)
        limited = client.post("/api/v1/sessions", headers=ORIGIN)
        assert limited.status_code == 429
        assert int(limited.headers["Retry-After"]) >= 1
        assert client.get("/api/v1/health/live").status_code == 200


def test_expired_session_loses_access_even_before_ttl_cleanup(monkeypatch):
    app, db = build_test_app(monkeypatch)
    with TestClient(app) as client:
        session(client)
        record = next(iter(db.sessions.docs.values()))
        record["expires_at"] = datetime.now(UTC) - timedelta(seconds=1)
        assert client.get("/api/v1/repositories").status_code == 401
        assert len(db.sessions.docs) == 1


def test_socket_capacity_and_snapshot_scope(monkeypatch):
    from starlette.websockets import WebSocketDisconnect

    app, _ = build_test_app(monkeypatch)
    with TestClient(app) as client:
        session(client)
        result = job_result(client, upload(client, fixture_zip({"x.py": "print('fixture')"})))
        path = f"/api/v1/jobs/{result['_id']}/events"
        assert client.portal is not None
        client.portal.call(app.state.progress_slots.acquire)
        slots = app.state.progress_slots
        for _ in range(47):
            client.portal.call(slots.acquire)
        try:
            with pytest.raises(WebSocketDisconnect):
                with client.websocket_connect(path, headers=ORIGIN):
                    pytest.fail("Socket exceeded configured admission capacity")
        finally:
            for _ in range(48):
                client.portal.call(slots.release)
        with client.websocket_connect(path, headers=ORIGIN) as socket:
            assert socket.receive_json()["stage"] == "ready"


def test_secret_named_member_and_malformed_archive():
    settings = Settings(_env_file=None)
    archive = SourceArchive(fixture_zip({"ghp_" + "x" * 25 + "/main.py": "hello"}), settings, False)
    assert list(archive) == []
    assert archive.skipped["sensitive"] == 1
    with pytest.raises(IngestionError, match="directory"):
        list(SourceArchive(b"PK\x03\x04", settings, False))


def test_malformed_redirect_has_safe_failure():
    with pytest.raises(IngestionError) as exc:
        archive_redirect("https://api.github.com/", "https://[")
    assert exc.value.code == "github_redirect"


def test_parallel_turn_lease_and_provider_input_redaction(monkeypatch, caplog):
    app, db = build_test_app(monkeypatch)
    provider, _ = configure_test_app(app, db)
    entered, release = Event(), Event()
    generate = provider.generate
    token = "ghp_" + "x" * 30
    caplog.set_level("INFO", logger="repolens")

    async def pause(instructions, prompt):
        entered.set()
        if not await asyncio.to_thread(release.wait, 10):
            raise TimeoutError("Test release deadline expired")
        return await generate(instructions, prompt)

    monkeypatch.setattr(provider, "generate", pause)
    with TestClient(app) as client, ThreadPoolExecutor(max_workers=1) as executor:
        _, thread = setup_chat(client)
        first = executor.submit(submit, client, thread, f"Check token {token}")
        try:
            assert entered.wait(10)
            concurrent = submit(client, thread, "A parallel request")
            assert concurrent.status_code == 409
            assert concurrent.json()["error"]["code"] == "turn_pending"
        finally:
            release.set()
        assert first.result(timeout=10).json()["state"] == "completed"
    assert token not in provider.requests[-1][1]["question"]
    assert token not in caplog.text
    assert len(db.messages.docs) == 1
