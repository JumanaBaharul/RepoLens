from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from pymongo.errors import PyMongoError

from app.api.errors import APIError
from app.storage.sessions import Sessions, Workspace

router = APIRouter()
SESSION_COOKIE = "repolens_session"


class WorkspaceResponse(BaseModel):
    workspace_id: str


class Liveness(BaseModel):
    status: Literal["alive"] = "alive"


class Readiness(BaseModel):
    status: Literal["ready", "unavailable"]
    mongodb: Literal["connected", "unconfigured", "unreachable"]
    groq: Literal["configured", "unconfigured"]


def sessions(request: Request) -> Sessions:
    store = request.app.state.sessions
    if store is None:
        raise APIError(503, "storage_unavailable", "Session storage is unavailable.")
    return store


SessionStore = Annotated[Sessions, Depends(sessions)]


def require_origin(request: Request) -> None:
    settings = request.app.state.settings
    if request.headers.get("origin") not in settings.allowed_origins:
        raise APIError(403, "origin_denied", "Request origin is not allowed.")


async def require_workspace(request: Request, store: SessionStore) -> Workspace:
    workspace = await store.lookup(request.cookies.get(SESSION_COOKIE))
    if workspace is None:
        raise APIError(401, "session_required", "A workspace session is required.")
    return workspace


@router.get("/health/live")
async def live() -> Liveness:
    return Liveness()


@router.get("/health/ready", response_model=Readiness, responses={503: {"model": Readiness}})
async def ready(request: Request, response: Response) -> Readiness:
    client = request.app.state.mongo
    mongodb = "unconfigured"
    if client is not None:
        try:
            await client.admin.command("ping")
        except PyMongoError:
            mongodb = "unreachable"
        else:
            mongodb = "connected"
    groq = "configured" if request.app.state.generator is not None else "unconfigured"
    is_ready = mongodb == "connected" and groq == "configured"
    if not is_ready:
        response.status_code = 503
    return Readiness(status="ready" if is_ready else "unavailable", mongodb=mongodb, groq=groq)


@router.post(
    "/sessions",
    response_model=WorkspaceResponse,
    responses={201: {"model": WorkspaceResponse}},
    dependencies=[Depends(require_origin)],
)
async def open_session(request: Request, store: SessionStore) -> Response:
    workspace = await store.lookup(request.cookies.get(SESSION_COOKIE))
    if workspace:
        return JSONResponse({"workspace_id": workspace.id})
    workspace, token = await store.create()
    settings = request.app.state.settings
    response = JSONResponse({"workspace_id": workspace.id}, status_code=201)
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=settings.session_ttl_seconds,
        httponly=True,
        secure=settings.secure_cookie,
        samesite="lax",
    )
    return response
