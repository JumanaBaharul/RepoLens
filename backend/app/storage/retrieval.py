import re
from pathlib import PurePosixPath

from app.storage.mongo import RepositoryScope

PATH = re.compile(r"(?<![\w.])[\w.-]+(?:/[\w.-]+)*\.[A-Za-z0-9]{1,12}\b")
NAME = re.compile(r"[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*")
STOP = frozenset(
    "what where which how why when who the are was were have does did can could this that "
    "with from into show explain describe about and or for its their there use used function "
    "class file repository code module request response return implement implementation is "
    "it of to in on a an by as do be me you".split()
)
EXCERPT = {"vector": 0}


def qualified_names(paths: list[str], names: list[str]) -> list[str]:
    # A bare dotted name can be either a filename or a member. Rank both interpretations.
    filenames = {path.rsplit("/", 1)[-1] for path in paths if "/" in path}
    return [name for name in names if "." in name and name not in filenames]


def exact_terms(query: str) -> tuple[list[str], list[str]]:
    matches = [
        match for match in PATH.finditer(query) if not query[match.end() :].lstrip().startswith("(")
    ]
    paths = list(dict.fromkeys(match[0] for match in matches))[:8]
    qualified = []
    plain = []
    for term in NAME.findall(query):
        if term.lower() in STOP:
            continue
        if "." in term:
            qualified.extend((term, term.rsplit(".", 1)[-1]))
        else:
            plain.append(term)
    return paths, list(dict.fromkeys([*qualified, *plain]))[:20]


def keyword_pipeline(scope: RepositoryScope, query: str, limit: int) -> list[dict]:
    paths, names = exact_terms(query)
    should = [
        {"text": {"query": query, "path": ["text", "identifiers", "symbol", "path"]}},
        *(
            {"equals": {"path": "path", "value": path, "score": {"boost": {"value": 12}}}}
            for path in paths
        ),
        *(
            {"equals": {"path": "symbol", "value": name, "score": {"boost": {"value": 8}}}}
            for name in names
        ),
        *(
            {"phrase": {"path": "identifiers", "query": name, "score": {"boost": {"value": 3}}}}
            for name in names
        ),
    ]
    return [
        {
            "$search": {
                "index": "chunks_lexical",
                "compound": {
                    "filter": [
                        {"equals": {"path": key, "value": value}}
                        for key, value in scope.filters().items()
                    ],
                    "should": should,
                    "minimumShouldMatch": 1,
                },
            }
        },
        {"$limit": limit},
        {"$project": {"_id": 1}},
    ]


def vector_pipeline(scope: RepositoryScope, vector: list[float], limit: int) -> list[dict]:
    return [
        {
            "$vectorSearch": {
                "index": "chunks_vector",
                "path": "vector",
                "queryVector": vector,
                "filter": scope.filters(),
                "limit": limit,
                "numCandidates": limit * 20,
            }
        },
        {"$project": {"_id": 1}},
    ]


class AtlasRetrieval:
    def __init__(self, db) -> None:
        self.chunks = db.chunks
        self.files = db.files

    async def vector(self, scope: RepositoryScope, vector: list[float], limit: int) -> list[dict]:
        hits = await (await self.chunks.aggregate(vector_pipeline(scope, vector, limit))).to_list()
        return await self.hydrate(scope, hits)

    async def keyword(self, scope: RepositoryScope, query: str, limit: int) -> list[dict]:
        hits = await (await self.chunks.aggregate(keyword_pipeline(scope, query, limit))).to_list()
        paths, names = exact_terms(query)
        if not names:
            return await self.hydrate(scope, hits)
        filters = {**scope.filters(), "identifiers": {"$in": names}}
        if paths:
            filters["path"] = {"$in": paths}
        # Direct matches in a named file must survive the Atlas candidate window.
        members = qualified_names(paths, names)
        if paths and members:
            filters["text"] = {
                "$regex": r"(?<![\w$.])(?:" + "|".join(map(re.escape, members)) + r")(?![\w$])"
            }
        exact = (
            await self.chunks.find(
                filters,
                {"_id": 1},
            )
            .sort("_id", 1)
            .limit(limit)
            .to_list()
        )
        # Preserve Atlas rank and admit exact case-sensitive identifiers from outside its window.
        lead = hits[: max(1, limit - max(1, limit // 4))] if exact else hits
        unique = list({row["_id"]: row for row in [*lead, *exact, *hits]}.values())[:limit]
        return await self.hydrate(scope, unique)

    async def hydrate(self, scope: RepositoryScope, hits: list[dict]) -> list[dict]:
        ids = [hit["_id"] for hit in hits]
        if not ids:
            return []
        cursor = self.chunks.find({**scope.filters(), "_id": {"$in": ids}}, EXCERPT)
        by_id = {item["_id"]: item async for item in cursor}
        return [by_id[key] for key in ids if key in by_id]

    async def related(self, scope: RepositoryScope, seed: dict) -> list[dict]:
        refs = seed.get("references", [])[:12]
        direct = list(dict.fromkeys(path for ref in refs for path in ref["candidate_paths"]))[:24]
        # A Python package can be rooted below the snapshot root (examples, src, monorepos).
        # Existing chunks retain the absolute import name and its repository-root candidates.
        roots = [
            parent
            for parent in list(PurePosixPath(seed["path"]).parents)[:4]
            if parent != PurePosixPath(".")
        ]
        nested = [
            str(root / path)
            for ref in refs
            if seed.get("language") == "python" and not ref["import"].startswith(".")
            for path in ref["candidate_paths"]
            for root in roots
        ]
        paths = list(dict.fromkeys([*direct, *nested]))[:64]
        names = list(dict.fromkeys(re.split(r"[./]", ref["import"])[-1] for ref in refs))[:12]
        base = scope.filters()
        nearby = (
            await self.chunks.find(
                {
                    **base,
                    "file_id": seed["file_id"],
                    "_id": {"$ne": seed["_id"]},
                    "start_line": {"$lte": seed["end_line"] + 12},
                    "end_line": {"$gte": max(1, seed["start_line"] - 12)},
                },
                EXCERPT,
            )
            .sort([("start_line", 1), ("_id", 1)])
            .limit(2)
            .to_list()
        )
        links = (
            await self.chunks.find(
                {
                    **base,
                    "file_id": {"$ne": seed["file_id"]},
                    "$or": [{"path": {"$in": paths}}, {"symbol": {"$in": names}}],
                },
                EXCERPT,
            )
            .sort([("path", 1), ("start_line", 1), ("_id", 1)])
            .limit(12)
            .to_list()
        )
        return [*links[:4], *nearby]

    async def source_files(self, scope: RepositoryScope, ids: list[str]) -> dict[str, dict]:
        cursor = self.files.find(
            {**scope.filters(), "_id": {"$in": ids}}, {"path": 1, "line_count": 1, "source": 1}
        )
        return {file["_id"]: file async for file in cursor}
