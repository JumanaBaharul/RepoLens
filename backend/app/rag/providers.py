import json
import logging
from dataclasses import dataclass
from time import perf_counter

from anyio import CapacityLimiter, to_thread
from groq import AsyncGroq, BadRequestError

from app.config import Settings


@dataclass(frozen=True)
class Generation:
    content: str
    usage: dict[str, int]


class GroqGenerator:
    def __init__(self, settings: Settings) -> None:
        if settings.groq_api_key is None:
            raise ValueError("Groq credentials are required")
        self.client = AsyncGroq(
            api_key=settings.groq_api_key.get_secret_value(), timeout=20, max_retries=1
        )
        self.model = settings.groq_model
        self.max_tokens = settings.groq_max_completion_tokens
        self.temperature = settings.groq_temperature

    async def generate_json(self, system: str, prompt: str) -> dict:
        content = json.loads((await self.generate(system, prompt)).content)
        if not isinstance(content, dict):
            raise ValueError("Expected a JSON object")
        return content

    async def generate(self, system: str, prompt: str) -> Generation:
        try:
            result = await self.client.chat.completions.create(
                model=self.model,
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": prompt},
                ],
                response_format={"type": "json_object"},
                max_completion_tokens=self.max_tokens,
                temperature=self.temperature,
            )
        except BadRequestError as exc:
            if exc.code == "json_validate_failed":
                return Generation("", {})
            raise
        usage = getattr(result, "usage", None)
        counts = {
            key: count
            for key in ("prompt_tokens", "completion_tokens")
            if isinstance(count := getattr(usage, key, None), int)
        }
        return Generation(result.choices[0].message.content or "", counts)

    async def close(self) -> None:
        await self.client.close()


class MiniLMEmbedder:
    dimensions = 384

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._model = None
        self._limiter = CapacityLimiter(1)

    async def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        return await to_thread.run_sync(self._embed, texts, limiter=self._limiter)

    def _embed(self, texts: list[str]) -> list[list[float]]:
        return self._load().encode(texts, normalize_embeddings=True).tolist()

    async def token_lengths(self, texts: list[str]) -> list[int]:
        return await to_thread.run_sync(self._token_lengths, texts, limiter=self._limiter)

    def _token_lengths(self, texts: list[str]) -> list[int]:
        tokens = self._load().tokenizer(
            texts, add_special_tokens=True, truncation=False, verbose=False
        )
        return [len(ids) for ids in tokens["input_ids"]]

    def _load(self):
        from sentence_transformers import SentenceTransformer

        if self._model is None:
            started = perf_counter()
            model = SentenceTransformer(
                self.settings.embedding_model,
                revision=self.settings.embedding_revision,
                device="cpu",
                trust_remote_code=False,
            )
            if model.get_sentence_embedding_dimension() != self.dimensions:
                raise ValueError("Embedding dimension does not match the Atlas index")
            if model.max_seq_length < 256:
                raise ValueError("Embedding model cannot accommodate the chunk token budget")
            self._model = model
            logging.getLogger("repolens.embedding").info(
                json.dumps(
                    {
                        "event": "embedding_model_initialized",
                        "revision": self.settings.embedding_revision,
                        "duration_ms": round((perf_counter() - started) * 1000, 2),
                    }
                )
            )
        return self._model
