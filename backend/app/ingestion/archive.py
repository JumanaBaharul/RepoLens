import io
import re
import stat
import struct
import zlib
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import PurePosixPath
from zipfile import BadZipFile, ZipFile, ZipInfo

from app.config import Settings
from app.ingestion.errors import IngestionError

EXCLUDED_DIRS = {
    ".git",
    ".venv",
    "__pycache__",
    "node_modules",
    "vendor",
    "dist",
    "build",
    "coverage",
    ".next",
    ".idea",
    ".aws",
    ".ssh",
    "target",
    ".cache",
    ".gradle",
}
SENSITIVE_SUFFIXES = {".pem", ".key", ".p12", ".pfx", ".jks", ".kdbx"}
SECRET = re.compile(
    r"(?i)(?:\b(?:gh[pousr]_[a-z0-9]{20,}|github_pat_[a-z0-9_]{20,}|"
    r"(?:AKIA|ASIA)[A-Z0-9]{16}|(?:gsk|sk)_[a-z0-9_-]{16,}|sk-[a-z0-9_-]{16,})\b)"
    r"|(?<=://)[^\s:/@]+:[^\s/@]+(?=@)"
    r"|\b(?:api[_-]?key|access[_-]?token|password|secret|client[_-]?secret)"
    r"\b[ \t'\"\x60]*[:=][ \t]*(['\"])(?P<value>[^\r\n'\" ]{6,})\1"
)
PRIVATE_KEY = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.S
)
WINDOWS_DEVICES = {
    "con",
    "prn",
    "aux",
    "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
}
ZIP_END = b"PK\x05\x06"
ZIP_DIRECTORY = b"PK\x01\x02"


@dataclass(frozen=True)
class SourceFile:
    path: str
    source: str
    redactions: int


def mask_secrets(text: str) -> tuple[str, int]:
    def mask(match: re.Match) -> str:
        if "value" in match.re.groupindex and match["value"] is not None:
            start, end = (offset - match.start() for offset in match.span("value"))
            return match[0][:start] + "*" * (end - start) + match[0][end:]
        return "".join("\n" if char == "\n" else "*" for char in match[0])

    text, private_keys = PRIVATE_KEY.subn(mask, text)
    text, secrets = SECRET.subn(mask, text)
    return text, private_keys + secrets


def member_path(entry: ZipInfo) -> str:
    path = entry.orig_filename.removesuffix("/")
    parts = path.split("/")
    if (
        len(path) > 512
        or len(parts) > 32
        or any(
            part in ("", ".", "..")
            or part[-1:] in (" ", ".")
            or part.split(".")[0].casefold() in WINDOWS_DEVICES
            or re.search(r'[\\:\x00-\x1f\x7f<>|?*"]', part)
            for part in parts
        )
    ):
        raise IngestionError("unsafe_archive", "The ZIP contains an unsafe path.")
    mode = stat.S_IFMT(entry.external_attr >> 16)
    if mode not in (0, stat.S_IFREG, stat.S_IFDIR) or entry.flag_bits & 1:
        raise IngestionError(
            "unsafe_archive", "The ZIP contains a linked, special, or encrypted entry."
        )
    if mode and (mode == stat.S_IFDIR) != entry.is_dir():
        raise IngestionError("unsafe_archive", "ZIP entry type does not match its name.")
    return path


def skip_reason(path: str, size: int, limit: int) -> str | None:
    file = PurePosixPath(path.lower())
    if (
        file.name.startswith(".env")
        or mask_secrets(path)[1]
        or file.suffix in SENSITIVE_SUFFIXES
        or file.name in {"credentials", "id_rsa", "id_ed25519", ".npmrc", ".pypirc"}
        or any(part in {".aws", ".ssh"} for part in file.parts[:-1])
    ):
        return "sensitive"
    if (
        any(part in EXCLUDED_DIRS for part in file.parts[:-1])
        or file.name.endswith(
            (".min.js", ".min.css", ".map", ".generated.ts", ".generated.js", ".lock")
        )
        or file.name in {"package-lock.json", "npm-shrinkwrap.json"}
    ):
        return "generated_or_vendor"
    if size > limit:
        return "oversized"
    if file.suffix in {
        ".png",
        ".gif",
        ".jpg",
        ".jpeg",
        ".webp",
        ".ico",
        ".pdf",
        ".zip",
        ".gz",
        ".jar",
        ".exe",
        ".dll",
        ".wasm",
        ".woff",
        ".woff2",
        ".mp3",
        ".mp4",
    }:
        return "binary"
    return None


def check_directory(data: bytes, max_entries: int) -> None:
    end = data.rfind(ZIP_END, max(0, len(data) - 65557))
    if end < 0 or len(data) - end < 22:
        raise IngestionError("invalid_zip", "The ZIP has no complete directory.")
    disk, directory_disk, disk_count, count, size, start, comment = struct.unpack_from(
        "<4H2IH", data, end + 4
    )
    if disk or directory_disk or disk_count != count or end + 22 + comment != len(data):
        raise IngestionError("invalid_zip", "The ZIP directory is invalid or split across volumes.")
    if count > max_entries:
        raise IngestionError("archive_limit", "The ZIP contains too many entries.")
    if start + size != end:
        raise IngestionError("invalid_zip", "The ZIP directory layout is unsupported.")
    cursor = start
    for _ in range(count):
        if cursor + 46 > end or data[cursor : cursor + 4] != ZIP_DIRECTORY:
            raise IngestionError("invalid_zip", "The ZIP directory is invalid.")
        cursor += 46 + sum(struct.unpack_from("<3H", data, cursor + 28))
    if cursor != end:
        raise IngestionError("invalid_zip", "The ZIP directory entry count is invalid.")


class SourceArchive:
    def __init__(self, archive: bytes, settings: Settings, strip_root: bool) -> None:
        self.archive = archive
        self.settings = settings
        self.strip_root = strip_root
        self.skipped: Counter[str] = Counter()
        self.discovered = 0

    def __iter__(self) -> Iterator[SourceFile]:
        try:
            yield from self._read()
        except (
            BadZipFile,
            NotImplementedError,
            OSError,
            RuntimeError,
            EOFError,
            zlib.error,
        ) as exc:
            raise IngestionError("invalid_zip", "The ZIP could not be read.") from exc

    def _read(self) -> Iterator[SourceFile]:
        limits = self.settings
        if len(self.archive) > limits.archive_max_bytes:
            raise IngestionError("archive_too_large", "The ZIP exceeds the upload size limit.")
        check_directory(self.archive, limits.archive_max_entries)
        with ZipFile(io.BytesIO(self.archive)) as archive:
            entries = archive.infolist()
            if len(entries) > limits.archive_max_entries:
                raise IngestionError("archive_limit", "The ZIP contains too many entries.")
            paths: dict[str, bool] = {}
            files = []
            declared_bytes = 0
            roots = set()
            for entry in entries:
                path = member_path(entry)
                roots.add(path.split("/")[0])
                key = path.casefold()
                if key in paths:
                    raise IngestionError("unsafe_archive", "The ZIP contains duplicate paths.")
                paths[key] = entry.is_dir()
                declared_bytes += entry.file_size
                if declared_bytes > limits.archive_expanded_bytes or (
                    entry.file_size > max(1, entry.compress_size) * limits.archive_max_ratio
                ):
                    raise IngestionError("archive_limit", "The ZIP exceeds its expansion budget.")
                if not entry.is_dir():
                    files.append((path, entry))
            if self.strip_root and (len(roots) != 1 or any("/" not in path for path, _ in files)):
                raise IngestionError("invalid_zip", "GitHub returned an unexpected archive layout.")
            self.discovered = len(files)
            expanded = 0
            for path, entry in files:
                if any(
                    paths.get(str(parent).casefold()) is False
                    for parent in PurePosixPath(path).parents
                ):
                    raise IngestionError("unsafe_archive", "The ZIP contains conflicting paths.")
                if self.strip_root:
                    path = path.split("/", 1)[1]
                reason = skip_reason(path, entry.file_size, limits.source_max_bytes)
                if reason:
                    self.skipped[reason] += 1
                    continue
                with archive.open(entry) as member:
                    data = member.read(limits.source_max_bytes + 1)
                expanded += len(data)
                if expanded > limits.archive_expanded_bytes or len(data) != entry.file_size:
                    raise IngestionError("archive_limit", "The ZIP exceeds its expansion budget.")
                if b"\x00" in data or sum(
                    byte < 32 and byte not in (9, 10, 12, 13) for byte in data
                ):
                    self.skipped["binary"] += 1
                    continue
                try:
                    text = data.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
                except UnicodeDecodeError:
                    self.skipped["encoding"] += 1
                    continue
                if not text.strip():
                    self.skipped["empty"] += 1
                    continue
                text, redactions = mask_secrets(text)
                yield SourceFile(path, text, redactions)
