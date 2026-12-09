import asyncio
import re
from dataclasses import dataclass
from urllib.parse import quote, urljoin, urlsplit

import httpx

from app.ingestion.errors import IngestionError

REPOSITORY_PATH = re.compile(r"/([A-Za-z0-9-]{1,39})/([A-Za-z0-9_.-]{1,100})/?")
BAD_REF_CHAR = re.compile(r"[\x00-\x20\x7f~^:?*\[\\]")
SHA = re.compile(r"[a-f0-9]{40}")


@dataclass(frozen=True)
class GitHubSource:
    owner: str
    repo: str
    ref: str | None

    @property
    def url(self) -> str:
        return f"https://github.com/{self.owner}/{self.repo}"


def parse_github(url: str, ref: str | None) -> GitHubSource:
    try:
        parsed = urlsplit(url)
    except ValueError as exc:
        raise IngestionError("invalid_github_url", "Enter a public GitHub repository URL.") from exc
    match = REPOSITORY_PATH.fullmatch(parsed.path)
    if (
        parsed.scheme != "https"
        or parsed.netloc.lower() != "github.com"
        or parsed.query
        or parsed.fragment
        or not match
        or any(not char.isascii() or char.isspace() for char in url)
    ):
        raise IngestionError("invalid_github_url", "Enter a public GitHub repository URL.")
    owner, repo = match.groups()
    repo = repo.removesuffix(".git")
    if repo in ("", ".", ".."):
        raise IngestionError("invalid_github_url", "Enter a public GitHub repository URL.")
    if ref is not None and (
        not ref
        or len(ref) > 200
        or BAD_REF_CHAR.search(ref)
        or ".." in ref
        or "@{" in ref
        or ref == "@"
        or ref.endswith(".")
        or any(
            not part or part.startswith(".") or part.endswith(".lock") for part in ref.split("/")
        )
    ):
        raise IngestionError("invalid_ref", "Enter a valid branch, tag, or commit SHA.")
    return GitHubSource(owner.lower(), repo.lower(), ref)


def archive_redirect(current: str, location: str) -> str:
    try:
        target = urljoin(current, location)
        parsed = urlsplit(target)
    except ValueError as exc:
        raise IngestionError(
            "github_redirect", "GitHub returned an invalid archive redirect."
        ) from exc
    if (
        parsed.scheme != "https"
        or parsed.netloc.lower() != "codeload.github.com"
        or parsed.fragment
        or any(char.isspace() or char == "\\" for char in target)
    ):
        raise IngestionError("github_redirect", "GitHub returned an invalid archive redirect.")
    return target


async def read_response(response: httpx.Response, limit: int) -> bytes:
    data = bytearray()
    async for block in response.aiter_raw(64 * 1024):
        if len(data) + len(block) > limit:
            raise IngestionError(
                "archive_too_large", "The GitHub response exceeded its size limit."
            )
        data.extend(block)
    return bytes(data)


def require_github_success(response: httpx.Response) -> None:
    if response.status_code == 404:
        raise IngestionError("github_not_found", "GitHub repository or reference was not found.")
    if response.status_code in (403, 429):
        raise IngestionError(
            "github_rate_limit", "GitHub denied access or is rate limiting requests."
        )
    if response.status_code != 200:
        raise IngestionError("github_unavailable", "GitHub could not serve the repository.")


async def fetch_github(source: GitHubSource, limit: int) -> tuple[str, bytes, str]:
    import json

    base = f"https://api.github.com/repos/{source.owner}/{source.repo}"
    try:
        async with (
            asyncio.timeout(90),
            httpx.AsyncClient(
                trust_env=False,
                follow_redirects=False,
                timeout=15,
                headers={
                    "Accept": "application/vnd.github+json",
                    "Accept-Encoding": "identity",
                    "User-Agent": "RepoLens",
                },
            ) as http,
        ):
            async with http.stream("GET", base) as response:
                require_github_success(response)
                metadata = json.loads(await read_response(response, 256 * 1024))
            branch = source.ref or metadata["default_branch"]
            if metadata.get("private") or not isinstance(branch, str):
                raise IngestionError("github_not_public", "Only public repositories are supported.")
            async with http.stream("GET", f"{base}/commits/{quote(branch, safe='')}") as response:
                if source.ref and response.status_code in (404, 422):
                    raise IngestionError(
                        "github_ref_not_found",
                        "GitHub could not resolve that branch, tag, or commit. "
                        "Check the reference.",
                    )
                require_github_success(response)
                commit = json.loads(await read_response(response, 2 * 1024**2))["sha"]
            if not isinstance(commit, str) or not SHA.fullmatch(commit):
                raise ValueError("Invalid commit SHA")
            url = f"{base}/zipball/{commit}"
            for _ in range(4):
                async with http.stream("GET", url) as response:
                    if response.status_code in (301, 302, 303, 307, 308):
                        url = archive_redirect(url, response.headers["location"])
                        continue
                    require_github_success(response)
                    return commit, await read_response(response, limit), branch
    except (TimeoutError, httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        raise IngestionError(
            "github_unavailable", "GitHub download failed. Try again shortly."
        ) from exc
    raise IngestionError("github_redirect", "GitHub returned too many archive redirects.")
