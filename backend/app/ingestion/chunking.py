import heapq
import posixpath
import re
from bisect import bisect_right
from dataclasses import dataclass, replace
from hashlib import sha256

from app.ingestion.parsing import IDENTIFIER, Analysis, Symbol
from app.rag.providers import MiniLMEmbedder
from app.storage.mongo import RepositoryScope

TOKEN_LIMIT = 256
PARSER_VERSION = "static-v2"


@dataclass(frozen=True)
class Span:
    start: int
    end: int
    symbol: Symbol | None


def planned_spans(source: str, symbols: list[Symbol]) -> tuple[list[int], list[Span]]:
    lines = source.split("\n")
    if not lines[-1]:
        lines.pop()
    offsets = [0]
    for line in lines:
        offsets.append(offsets[-1] + len(line) + 1)
    offsets[-1] = len(source)
    starts: dict[int, list] = {}
    boundaries = {1, len(lines) + 1}
    for i, symbol in enumerate(symbols):
        starts.setdefault(symbol.start_line, []).append(
            (symbol.end_line - symbol.start_line, -symbol.start_line, i, symbol)
        )
        boundaries.update((symbol.start_line, symbol.end_line + 1))
    active = []
    spans = []
    ordered = sorted(boundaries)
    for start, end in zip(ordered, ordered[1:], strict=False):
        for item in starts.get(start, []):
            heapq.heappush(active, item)
        while active and active[0][3].end_line < start:
            heapq.heappop(active)
        symbol = active[0][3] if active else None
        for row in range(start, end, 24):
            first = offsets[row - 1]
            last = offsets[min(row + 23, end - 1)]
            for position in range(first, last, 1600):
                spans.append(Span(position, min(position + 1600, last), symbol))
    return offsets, spans


def input_text(path: str, source: str, span: Span) -> str:
    label = " ".join(span.symbol.name.split())[:80] if span.symbol else ""
    return f"{path[-96:]} {label}\n{source[span.start : span.end]}"


async def fit_spans(
    path: str,
    source: str,
    offsets: list[int],
    spans: list[Span],
    model: MiniLMEmbedder,
) -> list[Span]:
    result = []
    while spans:
        texts = [input_text(path, source, span) for span in spans]
        lengths = []
        for index in range(0, len(texts), 128):
            lengths.extend(await model.token_lengths(texts[index : index + 128]))
        pending = []
        for span, length in zip(spans, lengths, strict=True):
            if length <= TOKEN_LIMIT:
                if source[span.start : span.end].strip():
                    result.append(span)
                continue
            middle = (span.start + span.end) // 2
            if middle == span.start:
                raise ValueError("Chunk header exceeds the tokenizer budget")
            line_start = offsets[bisect_right(offsets, middle) - 1]
            if (
                span.start < line_start < span.end
                and abs(line_start - middle) < (span.end - span.start) // 3
            ):
                middle = line_start
            pending.extend((replace(span, end=middle), replace(span, start=middle)))
        spans = pending
    return sorted(result, key=lambda span: span.start)


def reference_hints(path: str, analysis: Analysis) -> list[dict]:
    hints = []
    for target in sorted(analysis.imports)[:32]:
        if len(target) > 200:
            continue
        candidates = []
        if analysis.language == "python":
            dots = len(target) - len(target.lstrip("."))
            parent = posixpath.dirname(path)
            for _ in range(dots - 1):
                parent = posixpath.dirname(parent)
            module = target.lstrip(".").replace(".", "/")
            stem = posixpath.join(parent if dots else "", module)
            if stem:
                candidates = [stem + ".py", posixpath.join(stem, "__init__.py")]
        elif target.startswith(("./", "../")):
            stem = posixpath.normpath(posixpath.join(posixpath.dirname(path), target))
            if not stem.startswith("../") and stem != "..":
                candidates = [
                    stem,
                    *(stem + suffix for suffix in (".ts", ".tsx", ".js", ".jsx")),
                    *(stem + "/index" + suffix for suffix in (".ts", ".js")),
                ]
        hints.append({"import": target[:200], "candidate_paths": candidates})
    return hints


def identifiers(text: str) -> list[str]:
    result = {}
    for token in IDENTIFIER.finditer(text):
        name = token[0]
        result[name] = None
        for part in re.split(r"_+|(?<=[a-z0-9])(?=[A-Z])", name):
            if part:
                result[part] = None
        if len(result) >= 100:
            break
    return list(result)


def chunk_document(
    scope: RepositoryScope,
    file_id: str,
    path: str,
    source: str,
    analysis: Analysis,
    offsets: list[int],
    span: Span,
    vector: list[float],
) -> dict:
    start = bisect_right(offsets, span.start)
    end = bisect_right(offsets, span.end - 1)
    text = source[span.start : span.end]
    return {
        "_id": sha256(f"{file_id}:{span.start}:{span.end}".encode()).hexdigest(),
        **scope.filters(),
        "file_id": file_id,
        "path": path,
        "language": analysis.language,
        "symbol": span.symbol.name if span.symbol else "",
        "kind": span.symbol.kind if span.symbol else "text",
        "start_line": start,
        "end_line": end,
        "start_column": span.start - offsets[start - 1],
        "end_column": span.end - offsets[end - 1],
        "text": text,
        "identifiers": identifiers(text),
        "references": reference_hints(path, analysis),
        "vector": vector,
    }
