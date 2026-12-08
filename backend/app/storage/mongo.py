from dataclasses import dataclass

from pymongo import AsyncMongoClient

from app.config import Settings


@dataclass(frozen=True)
class RepositoryScope:
    workspace_id: str
    repo_id: str
    snapshot_id: str

    def filters(self) -> dict[str, str]:
        return {
            "workspace_id": self.workspace_id,
            "repo_id": self.repo_id,
            "snapshot_id": self.snapshot_id,
        }


def create_client(settings: Settings) -> AsyncMongoClient | None:
    if settings.mongodb_uri is None:
        return None
    return AsyncMongoClient(
        settings.mongodb_uri.get_secret_value(),
        timeoutMS=settings.mongodb_timeout_ms,
        serverSelectionTimeoutMS=settings.mongodb_timeout_ms,
        tz_aware=True,
    )
