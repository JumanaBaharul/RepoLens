from pathlib import Path
from typing import Annotated, Literal

from pydantic import BeforeValidator, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[2]
OptionalSecret = Annotated[SecretStr | None, BeforeValidator(lambda value: value or None)]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / ".env", extra="ignore")

    mongodb_uri: OptionalSecret = None
    mongodb_database: str = "repolens"
    mongodb_timeout_ms: int = Field(2500, gt=0)
    groq_api_key: OptionalSecret = None
    groq_model: str = "openai/gpt-oss-20b"
    embedding_model: str = "sentence-transformers/all-MiniLM-L6-v2"
    embedding_revision: str = "c9745ed1d9f207416be6d2e6f8de32d1f16199bf"
    allowed_origins: list[str] = ["http://localhost:5173", "http://127.0.0.1:5173"]
    secure_cookie: bool = False
    session_ttl_seconds: int = Field(60 * 60 * 24 * 30, gt=0)
    archive_max_bytes: int = Field(25 * 1024**2, gt=0, le=64 * 1024**2)
    archive_expanded_bytes: int = Field(100 * 1024**2, gt=0)
    archive_max_entries: int = Field(5000, gt=0)
    archive_max_ratio: int = Field(200, gt=0)
    source_max_bytes: int = Field(512 * 1024, gt=0, le=2 * 1024**2)
    ingestion_max_jobs: int = Field(4, gt=0, le=16)
    ingestion_timeout_seconds: int = Field(600, gt=0)
    ingestion_max_chunks: int = Field(30000, gt=0)
    indexing_timeout_seconds: int = Field(120, gt=0)
    embedding_batch_size: int = Field(32, gt=0, le=128)
    json_body_max_bytes: int = Field(16 * 1024, ge=4096, le=64 * 1024)
    mutation_limit_per_minute: int = Field(60, gt=0)
    import_limit_per_minute: int = Field(12, gt=0)
    progress_socket_limit: int = Field(48, gt=0, le=512)
    retrieval_mode: Literal["hybrid", "vector", "keyword"] = "hybrid"
    retrieval_limit: int = Field(25, ge=1, le=60)
    retrieval_rrf_k: int = Field(60, ge=1, le=200)
    retrieval_expansion_seeds: int = Field(4, ge=0, le=8)
    rag_context_budget: int = Field(12000, ge=3500, le=40000)
    rag_max_evidence: int = Field(12, ge=1, le=30)
    rag_history_turns: int = Field(4, ge=1, le=10)
    rag_timeout_seconds: int = Field(60, ge=5, le=180)
    rag_concurrency: int = Field(3, ge=1, le=12)
    groq_max_completion_tokens: int = Field(900, ge=128, le=4096)
    groq_temperature: float = Field(0.2, ge=0, le=1)
