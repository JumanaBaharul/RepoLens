import asyncio
import json
import logging
from datetime import UTC, datetime
from hashlib import sha256
from time import perf_counter
from uuid import uuid4

from pymongo.errors import PyMongoError

from app.config import Settings
from app.ingestion.chunking import PARSER_VERSION
from app.ingestion.errors import IngestionError
from app.ingestion.github import fetch_github, parse_github
from app.ingestion.pipeline import index_archive
from app.rag.providers import MiniLMEmbedder
from app.storage.repositories import ACTIVE_STAGES, Repositories, job_scope

log = logging.getLogger("repolens.ingestion")


class IngestionJobs:
    def __init__(self, store: Repositories, settings: Settings, model: MiniLMEmbedder) -> None:
        self.store = store
        self.settings = settings
        self.model = model
        self.tasks: set[asyncio.Task] = set()
        self.lock = asyncio.Lock()
        self.worker = asyncio.Semaphore(1)
        self.uploads = asyncio.Semaphore(1)
        self.recovered = False

    async def submit(
        self,
        workspace: str,
        source: dict,
        archive: bytes | None = None,
        *,
        request_id: str | None = None,
    ) -> dict:
        key = source["url"] if archive is None else sha256(archive).hexdigest()
        repo_id = sha256(f"{workspace}:{source['kind']}:{key}".encode()).hexdigest()[:32]
        async with self.lock:
            if not self.recovered and not self.tasks:
                await self.store.recover()
                self.recovered = True
            repo = await self.store.repository(workspace, repo_id)
            if repo and repo.get("latest_job_id"):
                previous = await self.store.job(workspace, repo["latest_job_id"])
                if previous and previous["stage"] in ACTIVE_STAGES:
                    if previous["source"] == source or archive is not None:
                        return previous
                    raise IngestionError(
                        "import_running", "This repository already has an active import.", 409
                    )
                if previous and previous["stage"] == "ready" and archive is not None:
                    return previous
            if len(self.tasks) >= self.settings.ingestion_max_jobs:
                raise IngestionError(
                    "queue_full", "The indexing queue is full. Try again shortly.", 429
                )
            now = datetime.now(UTC)
            job = {
                "_id": uuid4().hex,
                "request_id": request_id,
                "workspace_id": workspace,
                "repo_id": repo_id,
                "snapshot_id": uuid4().hex,
                "stage": "queued",
                "sequence": 0,
                "completed": 0,
                "total": None,
                "skipped": {},
                "chunks": 0,
                "source": source,
                "created_at": now,
                "updated_at": now,
            }
            await self.store.db.repositories.update_one(
                {"_id": repo_id, "workspace_id": workspace},
                {
                    "$setOnInsert": {
                        "created_at": now,
                        "name": source["name"],
                        "kind": source["kind"],
                        "url": source.get("url"),
                        "active_snapshot_id": None,
                    }
                },
                upsert=True,
            )
            await self.store.db.ingestion_jobs.insert_one(job)
            try:
                await self.store.db.repositories.update_one(
                    {"_id": repo_id, "workspace_id": workspace},
                    {"$set": {"latest_job_id": job["_id"]}},
                )
            except PyMongoError:
                self.recovered = False
                raise
            task = asyncio.create_task(self.run(job, archive))
            self.tasks.add(task)
            task.add_done_callback(self.tasks.discard)
            return job

    async def run(self, job: dict, archive: bytes | None) -> None:
        scope = job_scope(job)
        started = perf_counter()
        try:
            async with self.worker, asyncio.timeout(self.settings.ingestion_timeout_seconds):
                started = perf_counter()
                source = job["source"]
                if archive is None:
                    await self.store.change_job(job, "fetching")
                    self.log_job(job, "fetching", started)
                    target = parse_github(source["url"], source.get("ref"))
                    try:
                        revision, archive, resolved_ref = await fetch_github(
                            target, self.settings.archive_max_bytes
                        )
                    except IngestionError as exc:
                        if exc.code != "github_unavailable":
                            raise
                        self.log_job(job, "fetch_retry", started, error_code=exc.code)
                        await asyncio.sleep(0.5)
                        revision, archive, resolved_ref = await fetch_github(
                            target, self.settings.archive_max_bytes
                        )
                else:
                    revision = sha256(archive).hexdigest()
                    resolved_ref = None
                provenance = {**source, "revision": revision, "resolved_ref": resolved_ref}
                existing = await self.store.repository(scope.workspace_id, scope.repo_id)
                if existing and existing.get("active_snapshot_id"):
                    active = await self.store.db.snapshots.find_one(
                        {
                            "workspace_id": scope.workspace_id,
                            "repo_id": scope.repo_id,
                            "snapshot_id": existing["active_snapshot_id"],
                            "status": "ready",
                            "provenance.revision": revision,
                            "parser_version": PARSER_VERSION,
                            "embedding_model": self.settings.embedding_model,
                            "embedding_revision": self.settings.embedding_revision,
                        }
                    )
                    if active:
                        stats = active["statistics"]
                        await self.store.change_job(
                            job,
                            "ready",
                            snapshot_id=active["_id"],
                            provenance=provenance,
                            statistics=stats,
                            completed=stats["discovered_files"],
                            total=stats["discovered_files"],
                            chunks=stats["chunks"],
                            skipped=stats["skipped"],
                            reused_snapshot=True,
                        )
                        self.log_job(job, "ready", started, reused_snapshot=True)
                        return
                await self.store.change_job(job, "parsing", provenance=provenance)
                self.log_job(job, "parsing", started)
                statistics = await index_archive(
                    self.store, job, archive, self.settings, self.model, started
                )
                await self.store.db.snapshots.insert_one(
                    {
                        "_id": scope.snapshot_id,
                        **scope.filters(),
                        "status": "ready",
                        "provenance": provenance,
                        "statistics": statistics,
                        "parser_version": PARSER_VERSION,
                        "embedding_model": self.settings.embedding_model,
                        "embedding_revision": self.settings.embedding_revision,
                        "created_at": datetime.now(UTC),
                    }
                )
                await self.store.activate(scope, job["_id"])
                await self.store.change_job(job, "ready", statistics=statistics)
                self.log_job(job, "ready", started, chunks=statistics["chunks"])
        except asyncio.CancelledError:
            await self.fail(job, "interrupted", "Indexing stopped. Retry the import.", started)
            raise
        except IngestionError as exc:
            await self.fail(job, exc.code, str(exc), started)
        except TimeoutError:
            await self.fail(job, "ingestion_timeout", "Indexing exceeded its time limit.", started)
        except Exception as exc:
            code = "database_error" if isinstance(exc, PyMongoError) else "indexing_failed"
            self.log_job(job, "error", started, error_type=type(exc).__name__)
            await self.fail(job, code, "Indexing failed. Check provider setup and retry.", started)

    async def fail(self, job: dict, code: str, detail: str, started: float) -> None:
        scope = job_scope(job)
        try:
            persisted = await self.store.job(job["workspace_id"], job["_id"])
            if persisted and persisted["stage"] == "ready":
                return
            snapshot = await self.store.published(scope)
            if snapshot:
                await self.store.activate(scope, job["_id"])
                await self.store.change_job(job, "ready", statistics=snapshot["statistics"])
                return
            await self.store.cleanup(scope)
            stage = "interrupted" if code == "interrupted" else "failed"
            await self.store.change_job(job, stage, error={"code": code, "message": detail})
            self.log_job(job, stage, started, error_code=code)
        except PyMongoError:
            self.log_job(job, "recovery_pending", started, error_code=code)
            self.recovered = False

    @staticmethod
    def log_job(job: dict, stage: str, started: float, **fields) -> None:
        log.info(
            json.dumps(
                {
                    "event": "ingestion_job",
                    "job_id": job["_id"],
                    "request_id": job.get("request_id"),
                    "stage": stage,
                    "duration_ms": round((perf_counter() - started) * 1000, 2),
                    **fields,
                }
            )
        )

    async def close(self) -> None:
        tasks = list(self.tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
