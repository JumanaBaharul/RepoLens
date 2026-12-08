from datetime import UTC, datetime, timedelta
from hashlib import sha256
from uuid import uuid4

from pymongo import ReturnDocument

from app.storage.mongo import RepositoryScope


class Conversations:
    def __init__(self, db) -> None:
        self.conversations = db.conversations
        self.messages = db.messages

    async def create(self, scope: RepositoryScope, title: str) -> dict:
        item = {
            "_id": uuid4().hex,
            **scope.filters(),
            "title": title,
            "updated_at": datetime.now(UTC),
        }
        await self.conversations.insert_one(item)
        return item

    async def list_for_repository(
        self,
        workspace: str,
        repo: str,
        offset: int,
        limit: int,
    ) -> list[dict]:
        return (
            await self.conversations.find({"workspace_id": workspace, "repo_id": repo})
            .sort([("updated_at", -1), ("_id", 1)])
            .skip(offset)
            .limit(limit)
            .to_list()
        )

    async def get(self, workspace: str, conversation: str) -> dict | None:
        return await self.conversations.find_one({"workspace_id": workspace, "_id": conversation})

    async def history(
        self,
        scope: RepositoryScope,
        conversation: str,
        limit: int,
        offset: int = 0,
        completed_only: bool = False,
    ) -> list[dict]:
        filters = {**scope.filters(), "conversation_id": conversation}
        if completed_only:
            filters["state"] = "completed"
        latest = (
            await self.messages.find(filters)
            .sort([("created_at", -1), ("_id", -1)])
            .skip(offset)
            .limit(limit)
            .to_list()
        )
        return list(reversed(latest))

    async def acquire(
        self, scope: RepositoryScope, conversation: str, lease: str, seconds: int
    ) -> datetime | None:
        now = datetime.now(UTC)
        expires = now + timedelta(seconds=seconds)
        claimed = await self.conversations.find_one_and_update(
            {
                **scope.filters(),
                "_id": conversation,
                "$or": [
                    {"lease_until": {"$exists": False}},
                    {"lease_until": {"$lte": now}},
                ],
            },
            {"$set": {"lease": lease, "lease_until": expires}},
            return_document=ReturnDocument.AFTER,
        )
        return expires if claimed else None

    async def release(self, scope: RepositoryScope, conversation: str, lease: str) -> None:
        await self.conversations.update_one(
            {**scope.filters(), "_id": conversation, "lease": lease},
            {"$unset": {"lease": "", "lease_until": ""}},
        )

    @staticmethod
    def turn_filter(scope: RepositoryScope, conversation: str, turn: str) -> dict:
        key = sha256(f"{conversation}:{turn}".encode()).hexdigest()
        return {**scope.filters(), "conversation_id": conversation, "_id": key}

    async def turn(self, query: dict) -> dict | None:
        return await self.messages.find_one(query)

    async def begin(
        self, query: dict, turn: str, question: str, lease: str, expires: datetime
    ) -> None:
        await self.messages.update_one(
            query,
            {
                "$setOnInsert": {
                    "created_at": datetime.now(UTC),
                    "turn_id": turn,
                    "question": question,
                },
                "$set": {"state": "pending", "lease": lease, "expires_at": expires},
                "$unset": {"error": ""},
            },
            upsert=True,
        )

    async def finish(self, query: dict, lease: str, **fields) -> bool:
        now = datetime.now(UTC)
        result = await self.messages.update_one(
            {**query, "lease": lease, "state": "pending", "expires_at": {"$gt": now}},
            {"$set": fields, "$unset": {"lease": "", "expires_at": ""}},
        )
        if result.matched_count:
            await self.conversations.update_one(
                {
                    "_id": query["conversation_id"],
                    "workspace_id": query["workspace_id"],
                    "lease": lease,
                },
                {"$set": {"updated_at": now}},
            )
        return bool(result.matched_count)


def visible_turn(turn: dict) -> dict:
    keys = ("turn_id", "question", "answer", "state", "created_at", "error")
    result = {key: turn[key] for key in keys if key in turn}
    if turn["state"] == "pending" and turn["expires_at"] <= datetime.now(UTC):
        result.update(
            state="failed",
            error={
                "code": "interrupted",
                "message": "This turn was interrupted. Retry the question.",
            },
        )
    return result
