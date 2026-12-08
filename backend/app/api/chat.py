from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, StringConstraints

from app.api.errors import APIError
from app.api.repositories import JobsDep, WorkspaceDep, missing
from app.api.routes import require_origin
from app.rag.service import ChatService
from app.storage.conversations import visible_turn
from app.storage.mongo import RepositoryScope

router = APIRouter()
Mutation = [Depends(require_origin)]


class ConversationInput(BaseModel):
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


class TurnInput(BaseModel):
    turn_id: UUID
    question: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1200)
    ]


def chat_service(request: Request) -> ChatService:
    service = request.app.state.chat
    if service is None:
        raise APIError(503, "storage_unavailable", "Conversation storage is unavailable.")
    return service


Chat = Annotated[ChatService, Depends(chat_service)]


def public_conversation(document: dict) -> dict:
    return {key: document[key] for key in ("_id", "repo_id", "snapshot_id", "title", "updated_at")}


@router.get("/repositories/{repo_id}/conversations")
async def list_conversations(
    repo_id: str,
    workspace: WorkspaceDep,
    jobs: JobsDep,
    chat: Chat,
    offset: int = Query(0, ge=0),
    limit: int = Query(30, ge=1, le=100),
):
    if not await jobs.store.repository(workspace.id, repo_id):
        raise missing()
    items = await chat.store.list_for_repository(workspace.id, repo_id, offset, limit + 1)
    return {
        "items": [public_conversation(item) for item in items[:limit]],
        "next_offset": offset + limit if len(items) > limit else None,
    }


@router.post("/repositories/{repo_id}/conversations", status_code=201, dependencies=Mutation)
async def create_conversation(
    repo_id: str, body: ConversationInput, workspace: WorkspaceDep, jobs: JobsDep, chat: Chat
):
    repo = await jobs.store.repository(workspace.id, repo_id)
    if repo is None:
        raise missing()
    scope = RepositoryScope(workspace.id, repo_id, repo.get("active_snapshot_id") or "")
    if not scope.snapshot_id or not await jobs.store.published(scope):
        raise APIError(409, "snapshot_unavailable", "Index a repository before creating a chat.")
    return public_conversation(await chat.store.create(scope, body.title))


@router.get("/repositories/{repo_id}/conversations/{conversation_id}")
async def get_conversation(repo_id: str, conversation_id: str, workspace: WorkspaceDep, chat: Chat):
    item = await chat.store.get(workspace.id, conversation_id)
    if not item or item["repo_id"] != repo_id:
        raise missing()
    return public_conversation(item)


async def conversation_scope(
    workspace_id: str, conversation: str, chat: ChatService, jobs
) -> RepositoryScope:
    item = await chat.store.get(workspace_id, conversation)
    if not item:
        raise missing()
    scope = RepositoryScope(workspace_id, item["repo_id"], item["snapshot_id"])
    if not await jobs.store.published(scope):
        raise missing()
    return scope


@router.get("/conversations/{conversation_id}/messages")
async def messages(
    conversation_id: str,
    workspace: WorkspaceDep,
    jobs: JobsDep,
    chat: Chat,
    offset: int = Query(0, ge=0),
    limit: int = Query(30, ge=1, le=100),
):
    scope = await conversation_scope(workspace.id, conversation_id, chat, jobs)
    items = await chat.store.history(scope, conversation_id, limit + 1, offset)
    return {
        "items": [visible_turn(item) for item in items[-limit:]],
        "next_offset": offset + limit if len(items) > limit else None,
    }


@router.post("/conversations/{conversation_id}/messages", dependencies=Mutation)
async def submit(
    conversation_id: str,
    body: TurnInput,
    request: Request,
    workspace: WorkspaceDep,
    jobs: JobsDep,
    chat: Chat,
):
    if len(body.question.encode()) > 1600:
        raise APIError(422, "question_too_long", "The question exceeds the input budget.")
    scope = await conversation_scope(workspace.id, conversation_id, chat, jobs)
    return await chat.submit(
        scope,
        conversation_id,
        str(body.turn_id),
        body.question,
        request.state.request_id,
    )
