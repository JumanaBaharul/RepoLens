import asyncio
import json
from datetime import UTC, datetime

from pymongo import ReplaceOne
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.operations import SearchIndexModel

from app.config import ROOT
from app.ingestion.errors import IngestionError
from app.storage.mongo import RepositoryScope

ACTIVE_STAGES = ("queued", "fetching", "parsing", "embedding", "indexing")
TERMINAL_STAGES = ("ready", "failed", "interrupted")


class Repositories:
    def __init__(self, db: AsyncDatabase) -> None:
        self.db = db

    async def repository(self, workspace: str, repo: str) -> dict | None:
        return await self.db.repositories.find_one({"workspace_id": workspace, "_id": repo})

    async def job(self, workspace: str, job: str) -> dict | None:
        return await self.db.ingestion_jobs.find_one({"workspace_id": workspace, "_id": job})

    async def published(self, scope: RepositoryScope) -> dict | None:
        return await self.db.snapshots.find_one({**scope.filters(), "status": "ready"})

    async def change_job(self, job: dict, stage: str, **fields) -> None:
        await self.db.ingestion_jobs.update_one(
            {"_id": job["_id"], "workspace_id": job["workspace_id"]},
            {
                "$set": {"stage": stage, "updated_at": datetime.now(UTC), **fields},
                "$inc": {"sequence": 1},
            },
        )

    async def cleanup(self, scope: RepositoryScope) -> None:
        for name in ("chunks", "files", "tree_entries", "snapshots"):
            await self.db[name].delete_many(scope.filters())

    async def recover(self) -> None:
        async for job in self.db.ingestion_jobs.find({"stage": {"$in": ACTIVE_STAGES}}):
            scope = job_scope(job)
            snapshot = await self.published(scope)
            if snapshot:
                await self.activate(scope, job["_id"])
                await self.change_job(
                    job,
                    "ready",
                    completed=snapshot["statistics"]["discovered_files"],
                    statistics=snapshot["statistics"],
                )
            else:
                await self.cleanup(scope)
                await self.change_job(
                    job,
                    "interrupted",
                    error={"code": "interrupted", "message": "Indexing stopped. Retry the import."},
                )

    async def activate(self, scope: RepositoryScope, job_id: str) -> None:
        await self.db.repositories.update_one(
            {"workspace_id": scope.workspace_id, "_id": scope.repo_id},
            {"$set": {"active_snapshot_id": scope.snapshot_id, "latest_job_id": job_id}},
        )

    async def write_batch(self, name: str, documents: list[dict]) -> None:
        if documents:
            await self.db[name].bulk_write(
                [ReplaceOne({"_id": item["_id"]}, item, upsert=True) for item in documents],
                ordered=False,
            )

    async def wait_for_search(
        self,
        scope: RepositoryScope,
        sample: dict,
        timeout: int,
    ) -> None:
        filters = scope.filters()
        try:
            async with asyncio.timeout(timeout):
                while True:
                    indexes = await (await self.db.chunks.list_search_indexes()).to_list()
                    ready = {index["name"] for index in indexes if index.get("queryable")}
                    if {"chunks_vector", "chunks_lexical"} <= ready:
                        filters_keyword = [
                            {"equals": {"path": key, "value": value}}
                            for key, value in filters.items()
                        ]
                        keyword = [
                            {
                                "$search": {
                                    "index": "chunks_lexical",
                                    "compound": {
                                        "filter": [
                                            *filters_keyword,
                                            {"equals": {"path": "path", "value": sample["path"]}},
                                        ]
                                    },
                                }
                            },
                            {"$limit": 1},
                            {"$project": {"_id": 1}},
                        ]
                        vector = [
                            {
                                "$vectorSearch": {
                                    "index": "chunks_vector",
                                    "path": "vector",
                                    "queryVector": sample["vector"],
                                    "filter": filters,
                                    "limit": 5,
                                    "numCandidates": 100,
                                }
                            },
                            {"$project": {"_id": 1}},
                        ]
                        lexical_hits = await (await self.db.chunks.aggregate(keyword)).to_list(1)
                        vector_hits = await (await self.db.chunks.aggregate(vector)).to_list(1)
                        if lexical_hits and vector_hits:
                            return
                    await asyncio.sleep(2)
        except TimeoutError as exc:
            raise IngestionError(
                "search_not_ready", "Atlas search indexes did not expose this snapshot in time."
            ) from exc


def job_scope(job: dict) -> RepositoryScope:
    return RepositoryScope(job["workspace_id"], job["repo_id"], job["snapshot_id"])


async def provision(db: AsyncDatabase) -> None:
    indexes = {
        "sessions": [([("expires_at", 1)], {"expireAfterSeconds": 0})],
        "repositories": [
            ([("workspace_id", 1), ("_id", 1)], {}),
            ([("workspace_id", 1), ("created_at", -1), ("_id", 1)], {}),
        ],
        "ingestion_jobs": [([("stage", 1)], {})],
    }
    scope = [("workspace_id", 1), ("repo_id", 1), ("snapshot_id", 1)]
    indexes.update({name: [(scope, {})] for name in ("snapshots", "files", "chunks")})
    indexes["tree_entries"] = [([*scope, ("parent", 1), ("path", 1)], {"unique": True})]
    indexes["conversations"] = [
        ([("workspace_id", 1), ("repo_id", 1), ("updated_at", -1), ("_id", 1)], {})
    ]
    indexes["messages"] = [([*scope, ("conversation_id", 1), ("created_at", -1), ("_id", -1)], {})]
    indexes["chunks"].extend(
        [([*scope, (key, 1)], {}) for key in ("file_id", "path", "symbol", "identifiers")]
    )
    for name, definitions in indexes.items():
        for fields, options in definitions:
            await db[name].create_index(fields, **options)
    existing = {index["name"] for index in await (await db.chunks.list_search_indexes()).to_list()}
    for path in sorted((ROOT / "infra" / "mongodb").glob("*.v1.json")):
        definition = json.loads(path.read_text(encoding="utf-8"))
        if definition["name"] not in existing:
            await db.chunks.create_search_index(SearchIndexModel(**definition))
