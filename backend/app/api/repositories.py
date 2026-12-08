import asyncio
import re
from pathlib import PurePosixPath
from time import monotonic
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, Field
from pymongo.errors import PyMongoError
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser

from app.api.errors import APIError
from app.api.routes import SESSION_COOKIE, require_origin, require_workspace
from app.ingestion.archive import mask_secrets
from app.ingestion.github import parse_github
from app.ingestion.jobs import IngestionJobs
from app.storage.mongo import RepositoryScope
from app.storage.repositories import TERMINAL_STAGES
from app.storage.sessions import Workspace

router = APIRouter()
WorkspaceDep = Annotated[Workspace, Depends(require_workspace)]
Mutation = [Depends(require_origin)]


class GitHubImport(BaseModel):
    url: str = Field(max_length=300)
    ref: str | None = Field(default=None, max_length=200)


def ingestion(request: Request) -> IngestionJobs:
    jobs = request.app.state.ingestion
    if jobs is None:
        raise APIError(503, "storage_unavailable", "Repository storage is unavailable.")
    return jobs


JobsDep = Annotated[IngestionJobs, Depends(ingestion)]


def public_job(job: dict) -> dict:
    return {key: value for key, value in job.items() if key != "workspace_id"}


def missing() -> APIError:
    return APIError(404, "not_found", "The requested resource was not found.")


@router.post("/repositories/github", status_code=202, dependencies=Mutation)
async def github(
    payload: GitHubImport, request: Request, workspace: WorkspaceDep, jobs: JobsDep
) -> dict:
    source = parse_github(payload.url, payload.ref)
    return public_job(
        await jobs.submit(
            workspace.id,
            {
                "kind": "github",
                "url": source.url,
                "name": f"{source.owner}/{source.repo}",
                "ref": source.ref,
            },
            request_id=request.state.request_id,
        )
    )


@router.post("/repositories/zip", status_code=202, dependencies=Mutation)
async def zip_upload(request: Request, workspace: WorkspaceDep, jobs: JobsDep) -> dict:
    limit = jobs.settings.archive_max_bytes
    if request.headers.get("content-type", "").split(";")[0].strip() != "multipart/form-data":
        raise APIError(415, "invalid_upload", "Upload a ZIP using multipart form data.")

    async def body():
        count = 0
        async for block in request.stream():
            count += len(block)
            if count > limit + 16 * 1024:
                raise MultiPartException("Upload exceeds its limit.")
            yield block

    if jobs.uploads.locked():
        raise APIError(429, "upload_busy", "Another ZIP is uploading. Try again shortly.")
    async with jobs.uploads:
        try:
            async with asyncio.timeout(60):
                form = await MultiPartParser(
                    request.headers, body(), max_files=1, max_fields=0
                ).parse()
                try:
                    upload = form.get("file")
                    if not isinstance(upload, UploadFile):
                        raise APIError(422, "invalid_upload", "Choose a ZIP archive.")
                    name = PurePosixPath((upload.filename or "").replace("\\", "/")).name
                    if not name.lower().endswith(".zip"):
                        raise APIError(422, "invalid_upload", "Choose a ZIP archive.")
                    archive = await upload.read(limit + 1)
                finally:
                    await form.close()
        except (MultiPartException, TimeoutError, ValueError) as exc:
            raise APIError(
                422, "invalid_upload", "The ZIP upload was invalid or exceeded its limit."
            ) from exc
        if len(archive) > limit:
            raise APIError(413, "archive_too_large", "The ZIP exceeds its upload limit.")
        if not archive.startswith((b"PK\x03\x04", b"PK\x05\x06")):
            raise APIError(422, "invalid_zip", "The uploaded file is not a ZIP.")
        safe_name = "".join(char for char in name[:-4] if char.isprintable()).strip()[:120]
        safe_name = mask_secrets(safe_name)[0]
        return public_job(
            await jobs.submit(
                workspace.id,
                {
                    "kind": "zip",
                    "name": safe_name or "ZIP repository",
                },
                archive,
                request_id=request.state.request_id,
            )
        )


@router.get("/jobs/{job_id}")
async def get_job(job_id: str, workspace: WorkspaceDep, jobs: JobsDep) -> dict:
    job = await jobs.store.job(workspace.id, job_id)
    if job is None:
        raise missing()
    return public_job(job)


@router.post("/jobs/{job_id}/retry", status_code=202, dependencies=Mutation)
async def retry(job_id: str, request: Request, workspace: WorkspaceDep, jobs: JobsDep) -> dict:
    job = await jobs.store.job(workspace.id, job_id)
    if job is None:
        raise missing()
    if job["stage"] not in ("failed", "interrupted") or job["source"]["kind"] != "github":
        raise APIError(409, "retry_unavailable", "Only failed GitHub imports can be retried here.")
    return public_job(
        await jobs.submit(
            workspace.id,
            job["source"],
            request_id=request.state.request_id,
        )
    )


@router.websocket("/jobs/{job_id}/events")
async def job_events(socket: WebSocket, job_id: str) -> None:
    state = socket.app.state
    if socket.headers.get("origin") not in state.settings.allowed_origins:
        await socket.close(code=1008)
        return
    if state.sessions is None or state.ingestion is None:
        await socket.close(code=1013)
        return
    if state.progress_slots.locked():
        await socket.close(code=1013)
        return
    async with state.progress_slots:
        await stream_job(socket, job_id)


async def stream_job(socket: WebSocket, job_id: str) -> None:
    state = socket.app.state
    token = socket.cookies.get(SESSION_COOKIE)
    try:
        workspace = await state.sessions.lookup(token)
        job = await state.ingestion.store.job(workspace.id, job_id) if workspace else None
        if job is None:
            await socket.close(code=1008)
            return
        await socket.accept()
        sequence = -1
        recheck_at = monotonic() + 15
        while job:
            if monotonic() >= recheck_at:
                if await state.sessions.lookup(token) != workspace:
                    await socket.close(code=1008)
                    return
                recheck_at = monotonic() + 15
            if sequence != job["sequence"]:
                await socket.send_json(jsonable_encoder(public_job(job)))
                sequence = job["sequence"]
            if job["stage"] in TERMINAL_STAGES:
                await socket.close()
                return
            try:
                async with asyncio.timeout(1):
                    message = await socket.receive()
                    if message["type"] == "websocket.disconnect":
                        return
                    await socket.close(code=1008)
                    return
            except TimeoutError:
                pass
            job = await state.ingestion.store.job(workspace.id, job_id)
        await socket.close(code=1008)
    except WebSocketDisconnect:
        return
    except PyMongoError:
        await socket.close(code=1013)


@router.get("/repositories")
async def repositories(
    workspace: WorkspaceDep,
    jobs: JobsDep,
    offset: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=100),
) -> dict:
    items = (
        await jobs.store.db.repositories.find(
            {"workspace_id": workspace.id},
            {"workspace_id": 0},
        )
        .sort([("created_at", -1), ("_id", 1)])
        .skip(offset)
        .limit(limit + 1)
        .to_list()
    )
    page = items[:limit]
    job_ids = [item["latest_job_id"] for item in page if item.get("latest_job_id")]
    stages = {
        job["_id"]: job["stage"]
        async for job in jobs.store.db.ingestion_jobs.find(
            {"workspace_id": workspace.id, "_id": {"$in": job_ids}},
            {"stage": 1},
        )
    }
    for item in page:
        item["latest_stage"] = stages.get(item.get("latest_job_id"))
    return {"items": page, "next_offset": offset + limit if len(items) > limit else None}


@router.get("/repositories/import-limits")
async def import_limits(request: Request) -> dict:
    return {"archive_max_bytes": request.app.state.settings.archive_max_bytes}


@router.get("/repositories/{repo_id}")
async def repository(repo_id: str, workspace: WorkspaceDep, jobs: JobsDep) -> dict:
    repo = await jobs.store.repository(workspace.id, repo_id)
    if repo is None:
        raise missing()
    if job_id := repo.get("latest_job_id"):
        job = await jobs.store.job(workspace.id, job_id)
        repo["latest_stage"] = job["stage"] if job else None
    return {key: value for key, value in repo.items() if key != "workspace_id"}


async def snapshot_access(
    repo_id: str,
    snapshot_id: str,
    workspace: WorkspaceDep,
    jobs: JobsDep,
) -> dict:
    snapshot = await jobs.store.published(RepositoryScope(workspace.id, repo_id, snapshot_id))
    if snapshot is None:
        raise missing()
    return snapshot


Snapshot = Annotated[dict, Depends(snapshot_access)]


@router.get("/repositories/{repo_id}/snapshots/{snapshot_id}/overview")
async def overview(snapshot: Snapshot) -> dict:
    return {
        key: value
        for key, value in snapshot.items()
        if key not in {"workspace_id", "embedding_model"}
    }


@router.get("/repositories/{repo_id}/snapshots/{snapshot_id}/tree")
async def tree(
    snapshot: Snapshot,
    workspace: WorkspaceDep,
    jobs: JobsDep,
    parent: str = Query("", max_length=512),
    q: str = Query("", max_length=120),
    path: str = Query("", max_length=512),
    offset: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=200),
) -> dict:
    scope = RepositoryScope(workspace.id, snapshot["repo_id"], snapshot["_id"])
    query: dict = scope.filters()
    if path:
        query.update(kind="file", path=path)
    elif q.strip():
        query.update(kind="file", path={"$regex": re.escape(q.strip()), "$options": "i"})
    else:
        query["parent"] = parent
    items = (
        await jobs.store.db.tree_entries.find(
            query,
            {"_id": 0, "path": 1, "name": 1, "kind": 1, "file_id": 1},
        )
        .sort("path", 1)
        .skip(offset)
        .limit(limit + 1)
        .to_list()
    )
    return {"items": items[:limit], "next_offset": offset + limit if len(items) > limit else None}


@router.get("/repositories/{repo_id}/snapshots/{snapshot_id}/files/{file_id}")
async def file_source(
    file_id: str, snapshot: Snapshot, workspace: WorkspaceDep, jobs: JobsDep
) -> dict:
    scope = RepositoryScope(workspace.id, snapshot["repo_id"], snapshot["_id"])
    result = await jobs.store.db.files.find_one(
        {**scope.filters(), "_id": file_id},
        {"path": 1, "language": 1, "source": 1, "line_count": 1, "redactions": 1, "symbols": 1},
    )
    if result is None:
        raise missing()
    return result
