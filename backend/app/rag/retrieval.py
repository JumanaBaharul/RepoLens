import asyncio
import re
from collections import defaultdict
from pathlib import PurePosixPath
from time import perf_counter

from pymongo.errors import AutoReconnect, ExecutionTimeout

from app.config import Settings
from app.rag.providers import MiniLMEmbedder
from app.storage.mongo import RepositoryScope
from app.storage.retrieval import PATH, AtlasRetrieval, exact_terms, qualified_names

FOLLOWUP = re.compile(r"\b(it|its|that|those|there|they|this|earlier|same|above)\b", re.I)
IMPLEMENTATION = re.compile(
    r"\b(?:implement\w*|defin\w*|creat\w*|sav\w*|initializ\w*|call\w*)\b", re.I
)
CODE_LANGUAGES = {"python", "javascript", "typescript"}


def contextualize(question: str, history: list[dict]) -> str:
    if not history or (not FOLLOWUP.search(question) and len(question.split()) > 5):
        return question
    previous = history[-1]
    references = list(
        dict.fromkeys(
            value
            for citation in previous.get("answer", {}).get("citations", [])
            for value in (citation["path"], citation.get("symbol"))
            if value
        )
    )[:4]
    # Earlier paths inform similarity without acting as explicitly requested paths.
    hints = [
        PATH.sub(lambda match: match[0].replace("/", " ").replace(".", " "), value)
        for value in (*references, previous["question"][:220])
    ]
    return " ".join((question, *hints))


def rrf(branches: list[list[dict]], k: int) -> list[dict]:
    scores: dict[str, float] = defaultdict(float)
    documents = {}
    for results in branches:
        seen = set()
        for chunk in results:
            key = chunk["_id"]
            if key in seen:
                continue
            seen.add(key)
            scores[key] += 1 / (k + len(seen))
            documents[key] = chunk
    return [documents[key] for key in sorted(scores, key=lambda key: (-scores[key], key))]


def exact_priority(chunk: dict, paths: list[str], names: list[str]) -> int:
    name = chunk.get("symbol", "")
    qualified = qualified_names(paths, names)
    members = {term.rsplit(".", 1)[-1] for term in qualified}
    identifiers = set(chunk.get("identifiers", []))
    source = chunk.get("text", "")
    concrete = 0
    for term in qualified:
        pattern = r"(?<![\w$.])" + re.escape(term) + r"(?![\w$])"
        if re.search(pattern + r"\s*=(?!=|>)", source):
            concrete = 16
            break
        if re.search(pattern, source):
            concrete = 8
    return (
        concrete
        + 24 * (chunk["path"] in paths)
        + 4 * (bool(name) and (name in names or name.rsplit(".", 1)[-1] in names))
        + 4 * bool(identifiers & members)
        + int(bool(identifiers.intersection(names)))
    )


class Retriever:
    def __init__(self, store: AtlasRetrieval, embedder: MiniLMEmbedder, settings: Settings) -> None:
        self.store = store
        self.embedder = embedder
        self.settings = settings

    async def retrieve(self, scope: RepositoryScope, query: str, metrics: dict) -> list[dict]:
        settings = self.settings
        limit = settings.retrieval_limit

        async def search(branch, operation, *args):
            try:
                return await operation(*args)
            except (AutoReconnect, ExecutionTimeout):
                metrics[f"{branch}_retry"] = True
                return await operation(*args)

        async def vector():
            started = perf_counter()
            # Put the user question and carried references first in the model's input window.
            (embedding,) = await self.embedder.embed([query[:1800]])
            metrics["query_embedding_ms"] = elapsed(started)
            started = perf_counter()
            rows = await search("vector", self.store.vector, scope, embedding, limit)
            metrics.update(vector_ms=elapsed(started), vector_hits=len(rows))
            return rows

        async def keyword():
            started = perf_counter()
            rows = await search("keyword", self.store.keyword, scope, query[:2000], limit)
            metrics.update(keyword_ms=elapsed(started), keyword_hits=len(rows))
            return rows

        tasks = []
        if settings.retrieval_mode != "keyword":
            tasks.append(asyncio.create_task(vector()))
        if settings.retrieval_mode != "vector":
            tasks.append(asyncio.create_task(keyword()))
        try:
            branches = await asyncio.gather(*tasks)
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        started = perf_counter()
        ranked = rrf(branches, settings.retrieval_rrf_k)
        if settings.retrieval_mode != "vector":
            paths, names = exact_terms(query)
            terms = {name.lower() for name in names}
            implementation = bool(IMPLEMENTATION.search(query))

            def priority(chunk):
                code = implementation and chunk.get("language") in CODE_LANGUAGES
                named_file = PurePosixPath(chunk["path"]).stem.lower() in terms
                return exact_priority(chunk, paths, names) + (2 + 2 * named_file if code else 0)

            ranked.sort(key=priority, reverse=True)
        ranked = ranked[:limit]
        metrics.update(ranking_ms=elapsed(started), ranked_chunks=len(ranked))
        started = perf_counter()
        related = []
        continuations = []
        for seed in ranked[: settings.retrieval_expansion_seeds]:
            neighbors = await self.store.related(scope, seed)
            related.extend(neighbors)
            if seed is ranked[0]:
                continuations = [
                    chunk
                    for chunk in neighbors
                    if chunk["file_id"] == seed["file_id"]
                    and seed["end_line"] <= chunk["start_line"] <= seed["end_line"] + 2
                ][:1]
        # Keep top direct hits, then reserve room for the strongest one-hop neighbors.
        pool = [*ranked[:1], *continuations, *ranked[1:4], *related, *ranked[4:]]
        deduplicated = list({item["_id"]: item for item in pool}.values())
        # Prefer one chunk per related file early without removing additional source excerpts.
        first = {item["file_id"]: item["_id"] for item in reversed(deduplicated[4:])}
        tail = sorted(deduplicated[4:], key=lambda item: item["_id"] != first[item["file_id"]])
        metrics.update(expansion_ms=elapsed(started), candidate_chunks=len(deduplicated))
        return [*deduplicated[:4], *tail]


def elapsed(started: float) -> float:
    return round((perf_counter() - started) * 1000, 2)
