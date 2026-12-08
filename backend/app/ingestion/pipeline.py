import json
import logging
from collections import Counter
from dataclasses import asdict
from hashlib import sha256
from math import isfinite
from pathlib import PurePosixPath
from time import perf_counter

from anyio import to_thread

from app.config import Settings
from app.ingestion.archive import SourceArchive
from app.ingestion.chunking import (
    chunk_document,
    fit_spans,
    input_text,
    planned_spans,
    reference_hints,
)
from app.ingestion.errors import IngestionError
from app.ingestion.parsing import analyze
from app.rag.providers import MiniLMEmbedder
from app.storage.repositories import Repositories, job_scope

log = logging.getLogger("repolens.ingestion")


def tree_nodes(path: str, file_id: str) -> list[dict]:
    parts = PurePosixPath(path).parts
    return [
        {
            "path": "/".join(parts[:i]),
            "parent": "/".join(parts[: i - 1]),
            "name": parts[i - 1],
            "kind": "file" if i == len(parts) else "directory",
            "file_id": file_id if i == len(parts) else None,
        }
        for i in range(1, len(parts) + 1)
    ]


async def index_archive(
    store: Repositories,
    job: dict,
    archive: bytes,
    settings: Settings,
    model: MiniLMEmbedder,
    started: float,
) -> dict:
    scope = job_scope(job)
    filters = scope.filters()
    source = SourceArchive(archive, settings, strip_root=job["source"]["kind"] == "github")
    iterator = iter(source)
    languages: Counter[str] = Counter()
    dependencies = set()
    routes = []
    tree: dict[str, dict] = {}
    files = lines = functions = classes = methods = chunks = redactions = endpoint_count = 0
    sample = None
    timings: Counter[str] = Counter()

    async def persist(name: str, rows: list[dict]) -> None:
        before = perf_counter()
        await store.write_batch(name, rows)
        timings["persistence_ms"] += (perf_counter() - before) * 1000

    await store.change_job(job, "parsing", completed=0)
    try:
        while item := await to_thread.run_sync(next, iterator, None):
            before = perf_counter()
            analysis = await to_thread.run_sync(analyze, item.path, item.source)
            offsets, candidates = planned_spans(item.source, analysis.symbols)
            timings["parsing_ms"] += (perf_counter() - before) * 1000
            before = perf_counter()
            spans = await fit_spans(item.path, item.source, offsets, candidates, model)
            timings["tokenization_ms"] += (perf_counter() - before) * 1000
            if chunks + len(spans) > settings.ingestion_max_chunks:
                raise IngestionError("chunk_limit", "This repository exceeds the chunk limit.")
            file_id = sha256(f"{scope.snapshot_id}:{item.path}".encode()).hexdigest()
            references = reference_hints(item.path, analysis)
            await persist(
                "files",
                [
                    {
                        "_id": file_id,
                        **filters,
                        "path": item.path,
                        "language": analysis.language,
                        "parent": str(PurePosixPath(item.path).parent).removeprefix("./")
                        if "/" in item.path
                        else "",
                        "line_count": len(offsets) - 1,
                        "source": item.source,
                        "sha256": sha256(item.source.encode()).hexdigest(),
                        "parser": analysis.parser,
                        "symbols": [asdict(symbol) for symbol in analysis.symbols[:2000]],
                        "symbol_count": len(analysis.symbols),
                        "redactions": item.redactions,
                        "references": references,
                    }
                ],
            )
            for entry in tree_nodes(item.path, file_id):
                tree.setdefault(entry["path"], entry)
            await store.change_job(
                job,
                "embedding",
                completed=files + sum(source.skipped.values()),
                total=source.discovered,
                skipped=dict(source.skipped),
                chunks=chunks,
            )
            for index in range(0, len(spans), settings.embedding_batch_size):
                batch = spans[index : index + settings.embedding_batch_size]
                before = perf_counter()
                vectors = await model.embed(
                    [input_text(item.path, item.source, span) for span in batch]
                )
                timings["embedding_ms"] += (perf_counter() - before) * 1000
                if len(vectors) != len(batch) or any(
                    len(vector) != model.dimensions or not all(map(isfinite, vector))
                    for vector in vectors
                ):
                    raise IngestionError(
                        "embedding_invalid", "The embedding model returned invalid vectors."
                    )
                documents = [
                    chunk_document(
                        scope, file_id, item.path, item.source, analysis, offsets, span, vector
                    )
                    for span, vector in zip(batch, vectors, strict=True)
                ]
                await persist("chunks", documents)
                sample = sample or documents[0]
                chunks += len(documents)
            files += 1
            lines += sum(bool(line.strip()) for line in item.source.split("\n"))
            functions += sum(symbol.kind == "function" for symbol in analysis.symbols)
            classes += sum(symbol.kind == "class" for symbol in analysis.symbols)
            methods += sum(symbol.kind == "method" for symbol in analysis.symbols)
            redactions += item.redactions
            languages[analysis.language] += 1
            dependencies.update(analysis.dependencies)
            endpoint_count += len(analysis.routes)
            routes.extend(
                {"file": item.path, **route} for route in analysis.routes[: 1000 - len(routes)]
            )
    finally:
        await to_thread.run_sync(iterator.close)
    if sample is None:
        raise IngestionError("empty_repository", "No indexable source files were found.")
    nodes = list(tree.values())
    for index in range(0, len(nodes), 250):
        await persist(
            "tree_entries",
            [
                {
                    "_id": sha256(f"{scope.snapshot_id}:{entry['path']}".encode()).hexdigest(),
                    **filters,
                    **entry,
                }
                for entry in nodes[index : index + 250]
            ],
        )
    await store.change_job(
        job,
        "indexing",
        completed=source.discovered,
        total=source.discovered,
        skipped=dict(source.skipped),
        chunks=chunks,
    )
    before = perf_counter()
    await store.wait_for_search(scope, sample, settings.indexing_timeout_seconds)
    timings["index_readiness_ms"] = (perf_counter() - before) * 1000
    log.info(
        json.dumps(
            {
                "event": "ingestion_timings",
                "job_id": job["_id"],
                "request_id": job.get("request_id"),
                **{key: round(value, 2) for key, value in timings.items()},
            }
        )
    )
    return {
        "discovered_files": source.discovered,
        "indexed_files": files,
        "indexed_lines": lines,
        "languages": dict(languages),
        "functions": functions,
        "classes": classes,
        "methods": methods,
        "endpoint_count": endpoint_count,
        "endpoints": routes,
        "dependency_count": len(dependencies),
        "dependencies": sorted(dependencies)[:1000],
        "chunks": chunks,
        "skipped": dict(source.skipped),
        "redactions": redactions,
        "duration_ms": round((perf_counter() - started) * 1000, 2),
    }
