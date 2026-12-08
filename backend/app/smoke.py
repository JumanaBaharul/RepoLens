"""Opt-in provider checks using synthetic inputs and a disposable Atlas collection."""

import argparse
import asyncio
import json
from pathlib import Path
from uuid import uuid4

from pymongo.operations import SearchIndexModel

from app.config import ROOT, Settings
from app.rag.providers import GroqGenerator, MiniLMEmbedder
from app.storage.mongo import RepositoryScope, create_client
from app.storage.repositories import provision

INDEX_ROOT = ROOT / "infra" / "mongodb"


def index_model(path: Path) -> SearchIndexModel:
    return SearchIndexModel(**json.loads(path.read_text(encoding="utf-8")))


async def atlas(settings: Settings) -> None:
    client = create_client(settings)
    if client is None:
        raise SystemExit("Set MONGODB_URI to run the Atlas check.")
    async with client:
        await client.admin.command("ping")
        print("MongoDB ping passed")
        collection = await client[settings.mongodb_database].create_collection(
            f"repolens_smoke_{uuid4().hex}"
        )
        scope = RepositoryScope("smoke", "demo", "v1").filters()
        vector = [1.0, *([0.0] * 383)]
        try:
            await collection.insert_many(
                [
                    {"_id": "expected", **scope, "text": "integration probe", "vector": vector},
                    {
                        "_id": "other",
                        **scope,
                        "workspace_id": "other",
                        "text": "integration probe",
                        "vector": vector,
                    },
                ]
            )
            await collection.create_search_indexes(
                [index_model(path) for path in sorted(INDEX_ROOT.glob("*.v1.json"))]
            )
            for _ in range(60):
                indexes = await (await collection.list_search_indexes()).to_list()
                if any(index.get("status") == "FAILED" for index in indexes):
                    raise RuntimeError("Atlas index creation failed")
                if len(indexes) == 2 and all(index.get("queryable") for index in indexes):
                    hits = await search_smoke(collection, scope, vector)
                    if hits == (["expected"], ["expected"]):
                        print("Atlas lexical and vector scoped retrieval passed")
                        return
                    if any("other" in branch for branch in hits):
                        raise RuntimeError("Atlas search returned an out-of-scope document")
                await asyncio.sleep(2)
            raise RuntimeError("Atlas search smoke check timed out")
        finally:
            await collection.drop()


async def search_smoke(collection, scope: dict[str, str], vector: list[float]) -> tuple:
    keyword = await collection.aggregate(
        [
            {
                "$search": {
                    "index": "chunks_lexical",
                    "compound": {
                        "must": [{"text": {"path": "text", "query": "probe"}}],
                        "filter": [
                            {"equals": {"path": key, "value": value}}
                            for key, value in scope.items()
                        ],
                    },
                }
            },
            {"$limit": 5},
            {"$project": {"_id": 1}},
        ]
    )
    semantic = await collection.aggregate(
        [
            {
                "$vectorSearch": {
                    "index": "chunks_vector",
                    "path": "vector",
                    "queryVector": vector,
                    "filter": scope,
                    "limit": 5,
                    "numCandidates": 100,
                }
            },
            {"$project": {"_id": 1}},
        ]
    )
    return [doc["_id"] async for doc in keyword], [doc["_id"] async for doc in semantic]


async def run(service: str) -> None:
    settings = Settings()
    if service == "atlas":
        await atlas(settings)
    elif service == "provision":
        client = create_client(settings)
        if client is None:
            raise SystemExit("Set MONGODB_URI to provision the configured database.")
        async with client:
            await client.admin.command("ping")
            await provision(client[settings.mongodb_database])
            print("Application indexes exist or have been requested")
    elif service == "embedding":
        vectors = await MiniLMEmbedder(settings).embed(["synthetic code snippet"])
        if len(vectors) != 1 or len(vectors[0]) != 384:
            raise RuntimeError("Unexpected embedding dimensions")
        print("MiniLM generated a 384-dimensional embedding")
    else:
        if settings.groq_api_key is None:
            raise SystemExit("Set GROQ_API_KEY to run the Groq check.")
        generator = GroqGenerator(settings)
        try:
            result = await generator.generate_json(
                'Return a JSON object containing only {"ok": true}.', "Integration smoke test."
            )
            if result != {"ok": True} or result["ok"] is not True:
                raise RuntimeError("Unexpected structured output")
            print("Groq JSON response matched the expected schema")
        finally:
            await generator.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("service", choices=["atlas", "provision", "embedding", "groq"])
    asyncio.run(run(parser.parse_args().service))
