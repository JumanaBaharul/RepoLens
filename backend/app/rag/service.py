import asyncio
import json
import logging
from time import perf_counter
from uuid import uuid4

from pymongo.errors import PyMongoError

from app.config import Settings
from app.ingestion.archive import mask_secrets
from app.rag.answers import SYSTEM, evidence_matches, insufficient, pack, validate_answer
from app.rag.providers import GroqGenerator
from app.rag.retrieval import Retriever, contextualize, elapsed
from app.storage.conversations import Conversations, visible_turn
from app.storage.mongo import RepositoryScope

log = logging.getLogger("repolens.rag")


class ChatError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code


class ChatService:
    def __init__(
        self,
        store: Conversations,
        retriever: Retriever,
        generator: GroqGenerator | None,
        settings: Settings,
    ) -> None:
        self.store = store
        self.retriever = retriever
        self.generator = generator
        self.settings = settings
        self.capacity = asyncio.Semaphore(settings.rag_concurrency)

    async def submit(
        self, scope: RepositoryScope, conversation: str, turn: str, question: str, request_id: str
    ) -> dict:
        query = self.store.turn_filter(scope, conversation, turn)
        if previous := await self.store.turn(query):
            if result := self.replay(previous, question):
                return result
        if self.generator is None:
            raise ChatError(
                503, "generation_unconfigured", "Groq configuration is required for chat."
            )
        if self.capacity.locked():
            raise ChatError(429, "chat_busy", "Chat is busy. Retry shortly.")
        async with self.capacity:
            lease = uuid4().hex
            expires = await self.store.acquire(
                scope,
                conversation,
                lease,
                self.settings.rag_timeout_seconds + 15,
            )
            if expires is None:
                raise ChatError(
                    409, "turn_pending", "A question is already processing. Retry shortly."
                )
            try:
                if previous := await self.store.turn(query):
                    if result := self.replay(previous, question):
                        return result
                await self.store.begin(query, turn, question, lease, expires)
                started = perf_counter()
                metrics = {
                    "request_id": request_id,
                    "mode": self.settings.retrieval_mode,
                    "model": self.generator.model,
                    "repair_attempts": 0,
                }
                try:
                    async with asyncio.timeout(self.settings.rag_timeout_seconds):
                        answer = await self.answer(scope, conversation, question, metrics)
                    fields = {
                        "state": "completed",
                        "answer": answer,
                        "usage": metrics.get("usage", {}),
                        "model": metrics["model"],
                    }
                except Exception as exc:
                    metrics["error_type"] = type(exc).__name__
                    code = (
                        exc.code
                        if isinstance(exc, ChatError)
                        else "chat_timeout"
                        if isinstance(exc, TimeoutError)
                        else "chat_provider_error"
                    )
                    metrics["error_code"] = code
                    message = (
                        str(exc)
                        if isinstance(exc, ChatError)
                        else ("Chat could not complete this turn. Retry shortly.")
                    )
                    fields = {"state": "failed", "error": {"code": code, "message": message}}
                finally:
                    log.info(
                        json.dumps(
                            {
                                "event": "rag_turn",
                                "duration_ms": elapsed(started),
                                **metrics,
                            }
                        )
                    )
                if not await self.store.finish(query, lease, **fields):
                    raise ChatError(409, "turn_expired", "This turn expired. Retry the question.")
                return visible_turn({"turn_id": turn, "question": question, **fields})
            finally:
                try:
                    await self.store.release(scope, conversation, lease)
                except PyMongoError:
                    log.warning('{"event":"chat_lease_release_failed"}')

    @staticmethod
    def replay(previous: dict, question: str) -> dict | None:
        if previous["question"] != question:
            raise ChatError(
                409, "turn_conflict", "The turn ID already belongs to another question."
            )
        return visible_turn(previous) if previous["state"] == "completed" else None

    async def answer(
        self, scope: RepositoryScope, conversation: str, question: str, metrics: dict
    ) -> dict:
        settings = self.settings
        history = await self.store.history(
            scope,
            conversation,
            settings.rag_history_turns,
            completed_only=True,
        )
        question = mask_secrets(question)[0]
        history = [{**turn, "question": mask_secrets(turn["question"])[0]} for turn in history]
        before = perf_counter()
        try:
            candidates = await self.retriever.retrieve(
                scope,
                contextualize(question, history),
                metrics,
            )
        finally:
            metrics["retrieval_ms"] = elapsed(before)
        # Limit full-file hydration to the leading candidates and check the actual stored spans.
        candidates = candidates[: settings.rag_max_evidence * 2]
        ids = list(dict.fromkeys(chunk["file_id"] for chunk in candidates))
        files = await self.retriever.store.source_files(scope, ids)
        safe = [
            chunk
            for chunk in candidates
            if all(chunk.get(key) == value for key, value in scope.filters().items())
            and evidence_matches(chunk, files.get(chunk["file_id"]))
        ]
        prompt, evidence, size = pack(
            question,
            history,
            safe,
            settings.rag_context_budget,
            settings.rag_max_evidence,
        )
        metrics.update(
            selected_chunks=len(evidence),
            context_bytes=size,
            context_budget_bytes=settings.rag_context_budget,
            context_utilization=round(size / settings.rag_context_budget, 3),
        )
        if not evidence:
            metrics["citation_validation"] = "no_evidence"
            return insufficient()
        if self.generator is None:
            raise ChatError(
                503, "generation_unconfigured", "Groq configuration is required for chat."
            )
        for attempt in range(2):
            started = perf_counter()
            instruction = (
                SYSTEM
                if attempt == 0
                else (
                    SYSTEM + "\nYour previous output failed validation. Return valid JSON using "
                    "only the evidence IDs and ranges in this prompt."
                )
            )
            try:
                generated = await self.generator.generate(instruction, prompt)
            finally:
                metrics["generation_ms"] = metrics.get("generation_ms", 0) + elapsed(started)
            if generated.usage:
                usage = metrics.setdefault("usage", {})
                for key, count in generated.usage.items():
                    usage[key] = usage.get(key, 0) + count
            try:
                answer = validate_answer(generated.content, evidence, scope)
            except ValueError:
                metrics["citation_validation"] = "rejected"
                metrics["repair_attempts"] = 1
            else:
                metrics["citation_validation"] = "validated"
                metrics["answer_status"] = answer["status"]
                return answer
        raise ChatError(
            502, "invalid_answer", "The answer could not be validated. Retry the question."
        )
