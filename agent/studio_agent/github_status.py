"""Живая анонимная проверка публичной копии GitHub без fetch, ключей и изменения refs."""

import json
import re
import subprocess
from functools import lru_cache
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from . import gitinfo, limits

GITHUB = limits.HOSTS["github"]
GITHUB_API = limits.HOSTS["github_api"]
REFS_MAX = 2 * 1024 * 1024
HISTORY_PAGE = 32
HISTORY_IDS_MAX = 128
SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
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


def _repository(raw: str) -> str | None:
    # Удаляем userinfo локально: ни PAT из HTTPS, ни SSH-ключ в запрос не попадают.
    match = re.fullmatch(r"(?:https://(?:[^/@]+@)?github\.com/|git@github\.com:|ssh://git@github\.com/)"
                         r"([A-Za-z0-9_-]+/[A-Za-z0-9_.-]+?)(?:\.git)?/?", raw, re.I)
    return match[1] if match and match[1].split("/")[1] not in (".", "..") else None


def _refs(raw: bytes) -> dict[str, str]:
    """Только discovery smart HTTP v0: pkt-line с hash/ref, без загрузки объектов."""
    if not raw.startswith(b"001e# service=git-upload-pack\n0000"):
        raise ValueError("advertisement")
    refs = {}
    offset = 34
    while offset < len(raw):
        size = int(raw[offset:offset + 4], 16)
        offset += 4
        if size == 0:
            if offset != len(raw):
                raise ValueError("trailing data")
            return refs
        if size < 4 or offset + size - 4 > len(raw):
            raise ValueError("packet")
        line = raw[offset:offset + size - 4].split(b"\0", 1)[0].rstrip(b"\n")
        offset += size - 4
        sha, ref = line.split(b" ", 1)
        if not re.fullmatch(rb"[0-9a-f]{40}|[0-9a-f]{64}", sha):
            raise ValueError("hash")
        refs[ref.decode("utf-8")] = sha.decode("ascii")
    raise ValueError("incomplete advertisement")


def repository(project: Path) -> str | None:
    """Только локальная конфигурация; адреса и credentials не покидают компьютер."""
    config = gitinfo.run(project, ["config", "--get-regexp", r"^remote\.(github|origin)\.url$"], timeout=GIT_SEC)
    if config.returncode != 0:
        return None
    remotes = dict(line.split(None, 1) for line in config.stdout.decode("utf-8").splitlines())
    return _repository(remotes.get("remote.github.url", "")) or _repository(remotes.get("remote.origin.url", ""))


@lru_cache(maxsize=128)
def _public_history(repo: str, remote_head: str) -> dict[str, tuple[str, ...]]:
    # Запрашиваем SHA из публикации GitHub. Локальный HEAD и имена локальных веток не передаются.
    req = Request(f"https://{GITHUB_API}/repos/{repo}/commits?sha={remote_head}&per_page={HISTORY_PAGE}",
                  headers={"User-Agent": "studio-agent", "Accept": "application/vnd.github+json"})
    with build_opener(_GithubRedirect(GITHUB_API)).open(req, timeout=HTTP_SEC) as response:
        raw = response.read(REFS_MAX + 1)
    if len(raw) > REFS_MAX:
        raise ValueError("history size")
    rows = json.loads(raw)
    if (not isinstance(rows, list) or not 0 < len(rows) <= HISTORY_PAGE
            or any(not isinstance(row, dict) or not isinstance(row.get("parents"), list) for row in rows)):
        raise ValueError("history page")
    graph = {row["sha"]: tuple(parent["sha"] for parent in row["parents"]) for row in rows}
    ids = graph.keys() | {parent for parents in graph.values() for parent in parents}
    if (len(graph) != len(rows) or remote_head not in graph or len(ids) > HISTORY_IDS_MAX
            or not all(SHA.fullmatch(oid) for oid in ids)):
        raise ValueError("history ids")
    return graph


def _compare_public_history(project: Path, repo: str, remote_head: str, head: str) -> tuple[int, int] | None:
    try:
        graph = _public_history(repo, remote_head)
    except (HTTPError, KeyError, TypeError):
        return None
    ids = graph.keys() | {parent for parents in graph.values() for parent in parents}
    present = gitinfo.run(project, ["rev-list", "--no-walk", "--ignore-missing", *sorted(ids), "--"], timeout=GIT_SEC)
    if present.returncode:
        return None
    known = set(present.stdout.decode("ascii").split())
    boundary, remote_only = set(), set()
    pending = [remote_head]
    while pending:
        commit = pending.pop()
        if commit in known:
            boundary.add(commit)
        elif commit not in remote_only:
            if commit not in graph:
                return None
            remote_only.add(commit)
            pending.extend(graph[commit])
    # История GitHub — новые коммиты и объединение локальных предков на границе.
    # Исключение границы целиком учитывает слияния и общих предков только один раз.
    roots = sorted(boundary)
    ahead = gitinfo.run(project, ["rev-list", "--count", *roots, "--not", head, "--"], timeout=GIT_SEC)
    behind = gitinfo.run(project, ["rev-list", "--count", head, "--not", *roots, "--"], timeout=GIT_SEC)
    if ahead.returncode or behind.returncode:
        return None
    return len(remote_only) + int(ahead.stdout), int(behind.stdout)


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
        if count.returncode:
            counts = _compare_public_history(project, repo, remote_head, head)
            if counts is None:
                return dict(UNKNOWN)
            ahead, behind = counts
        else:
            ahead, behind = map(int, count.stdout.split())
        # GitHub слева: лишние коммиты в его ветке означают опережение GitHub.
        state = "diverged" if ahead and behind else "behind" if behind else "ahead" if ahead else "current"
        return {"state": state, "behind": behind, "ahead": ahead}
    except HTTPError as exc:
        return None if exc.code in (401, 404) else dict(UNKNOWN)
    except (OSError, ValueError, HTTPException, subprocess.TimeoutExpired):
        return dict(UNKNOWN) if repo else None
