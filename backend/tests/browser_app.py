"""Launch the actual API with isolated test providers for Playwright."""

import asyncio
import io
import json
from pathlib import Path
from zipfile import ZipFile

import pytest
import uvicorn
from test_chat import configure_test_app, eval_archive
from test_ingestion import build_test_app, fixture_zip

from app.ingestion import jobs
from app.storage.repositories import Repositories


def main() -> None:
    monkeypatch = pytest.MonkeyPatch()
    app, db = build_test_app(monkeypatch)
    provider, _ = configure_test_app(app, db)
    fixtures = Path(__file__).resolve().parents[2] / ".tools" / "phase5-fixtures"
    fixtures.mkdir(parents=True, exist_ok=True)
    archive = eval_archive()
    (fixtures / "parcel-desk.zip").write_bytes(archive)
    with ZipFile(io.BytesIO(archive)) as source:
        github_zip = fixture_zip(
            {f"payload/{name}": source.read(name) for name in source.namelist()}
        )

    async def resolve_github(target, _limit):
        return "a1b2c3d4e5f6" + "0" * 28, github_zip, target.ref or "main"

    async def wait_for_fixture_search(_store, _scope, _sample, _timeout):
        await asyncio.sleep(1.25)

    failed_once = False
    generate = provider.generate

    async def generate_with_recoverable_error(instructions: str, prompt: str):
        nonlocal failed_once
        if json.loads(prompt)["question"] == "Retry the connection check." and not failed_once:
            failed_once = True
            raise RuntimeError("Temporary fixture failure")
        return await generate(instructions, prompt)

    monkeypatch.setattr(jobs, "fetch_github", resolve_github)
    monkeypatch.setattr(Repositories, "wait_for_search", wait_for_fixture_search)
    monkeypatch.setattr(provider, "generate", generate_with_recoverable_error)
    uvicorn.run(app, host="127.0.0.1", port=8000)


if __name__ == "__main__":
    main()
