"""Живая анонимная проверка публичной копии GitHub без fetch, ключей и изменения refs."""

import json
import subprocess
from functools import lru_cache
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from . import gitinfo, limits
from .native import core

GITHUB = limits.HOSTS["github"]
GITHUB_API = limits.HOSTS["github_api"]
REFS_MAX = 2 * 1024 * 1024
HISTORY_PAGE = 32
HISTORY_IDS_MAX = 128
GIT_SEC = 3
HTTP_SEC = 5
UNKNOWN = {"state": "unknown", "behind": None, "ahead": None}


class _GithubRedirect(HTTPRedirectHandler):
    def __init__(self, hostname=GITHUB):
        self.hostname = hostname

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urlsplit(newurl)
        if target.scheme != "https" or target.netloc != self.hostname:
            raise ValueError("redirect")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_repository = core.github_repository
_refs = core.github_refs


def repository(project: Path) -> str | None:
    """Только локальная конфигурация; адреса и credentials не покидают компьютер."""
    config = gitinfo.run(project, ["config", "--get-regexp", r"^remote\.(github|origin)\.url$"], timeout=GIT_SEC)
    if config.returncode != 0:
        return None
    remotes = dict(line.split(None, 1) for line in config.stdout.decode("utf-8").splitlines())
    return _repository(remotes.get("remote.github.url", "")) or _repository(remotes.get("remote.origin.url", ""))


@lru_cache(maxsize=128)
def _public_history(repo: str, remote_head: str) -> core.PublicHistory:
    # Запрашиваем SHA из публикации GitHub. Локальный HEAD и имена локальных веток не передаются.
    req = Request(f"https://{GITHUB_API}/repos/{repo}/commits?sha={remote_head}&per_page={HISTORY_PAGE}",
                  headers={"User-Agent": "studio-agent", "Accept": "application/vnd.github+json"})
    with build_opener(_GithubRedirect(GITHUB_API)).open(req, timeout=HTTP_SEC) as response:
        raw = response.read(REFS_MAX + 1)
    if len(raw) > REFS_MAX:
        raise ValueError("history size")
    return core.PublicHistory(json.loads(raw), remote_head, HISTORY_PAGE, HISTORY_IDS_MAX)


def _compare_public_history(project: Path, repo: str, remote_head: str, head: str) -> tuple[int, int] | None:
    try:
        graph = _public_history(repo, remote_head)
    except (HTTPError, KeyError, TypeError):
        return None
    present = gitinfo.run(project, ["rev-list", "--no-walk", "--ignore-missing", *graph.ids, "--"], timeout=GIT_SEC)
    if present.returncode:
        return None
    boundary = graph.boundary(present.stdout.decode("ascii"))
    if boundary is None:
        return None
    roots, remote_only = boundary
    ahead = gitinfo.run(project, ["rev-list", "--count", *roots, "--not", head, "--"], timeout=GIT_SEC)
    behind = gitinfo.run(project, ["rev-list", "--count", head, "--not", *roots, "--"], timeout=GIT_SEC)
    if ahead.returncode or behind.returncode:
        return None
    return remote_only + int(ahead.stdout), int(behind.stdout)


def read(project: Path, branch: str | None, head: str | None, *, repo=None) -> dict | None:
    """behind/ahead — сколько коммитов отстаёт/опережает GitHub относительно текущего HEAD.

    Успешное анонимное чтение подтверждает публичность; приватный/отсутствующий remote скрыт.
    Если вершина отсутствует локально, читаем ограниченный участок публичной истории GitHub.
    """
    try:
        repo = repo or repository(project)
        if not repo:
            return None
        req = Request(f"https://{GITHUB}/{repo}.git/info/refs?service=git-upload-pack",
                      headers={"User-Agent": "studio-agent", "Cache-Control": "no-cache"})
        # Собственный opener не наследует cookie/auth handlers приложения или настройки Git/GCM.
        with build_opener(_GithubRedirect()).open(req, timeout=HTTP_SEC) as response:
            raw = response.read(REFS_MAX + 1)
        if len(raw) > REFS_MAX:
            return dict(UNKNOWN)
        refs = _refs(raw)
        if not branch or not head:
            return dict(UNKNOWN)
        remote_head = refs.get("refs/heads/" + branch)
        if remote_head is None:
            return {"state": "missing", "behind": None, "ahead": None}
        if remote_head == head:
            return {"state": "current", "behind": 0, "ahead": 0}
        shallow = gitinfo.run(project, ["rev-parse", "--is-shallow-repository"], timeout=GIT_SEC)
        if shallow.returncode != 0 or shallow.stdout.strip() != b"false":
            return dict(UNKNOWN)
        count = gitinfo.run(project, ["rev-list", "--left-right", "--count", f"{remote_head}...{head}"],
                            timeout=GIT_SEC)
        if count.returncode == 0:
            return core.git_counts(count.stdout, True)
        counts = _compare_public_history(project, repo, remote_head, head)
        return core.git_distance(*counts) if counts is not None else dict(UNKNOWN)
    except HTTPError as exc:
        return None if exc.code in (401, 404) else dict(UNKNOWN)
    except (OSError, ValueError, HTTPException, subprocess.TimeoutExpired):
        return dict(UNKNOWN) if repo else None
