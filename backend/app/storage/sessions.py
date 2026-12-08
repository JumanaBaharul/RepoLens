import hashlib
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from pymongo.asynchronous.collection import AsyncCollection


@dataclass(frozen=True)
class Workspace:
    id: str


class Sessions:
    def __init__(self, collection: AsyncCollection, ttl_seconds: int) -> None:
        self.collection = collection
        self.ttl_seconds = ttl_seconds

    async def lookup(self, token: str | None) -> Workspace | None:
        if not token or len(token) != 43 or not token.isascii():
            return None
        record = await self.collection.find_one(
            {"_id": token_hash(token), "expires_at": {"$gt": datetime.now(UTC)}}
        )
        return Workspace(record["workspace_id"]) if record else None

    async def create(self) -> tuple[Workspace, str]:
        token = secrets.token_urlsafe(32)
        workspace = Workspace(uuid4().hex)
        await self.collection.insert_one(
            {
                "_id": token_hash(token),
                "workspace_id": workspace.id,
                "expires_at": datetime.now(UTC) + timedelta(seconds=self.ttl_seconds),
            }
        )
        return workspace, token


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("ascii")).hexdigest()
