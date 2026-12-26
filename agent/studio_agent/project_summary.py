"""Сводка проекта: только счётчики и даты, без содержимого журналов и путей файлов в ответе."""

import os
import re
import stat
import subprocess
import time
from pathlib import Path

from . import discovery, files, github_status, gitinfo, remote_status, source_size
from .errors import Refused

JOURNAL_MAX = 2 * 1024 * 1024
GIT_SEC = 5
CODE_SCAN_SEC = 15
CODE_SKIP_DIRS = discovery.IGNORED | {".tmp", ".tox", ".nox", ".worktrees", "vendor", "coverage", "obj",
                                      ".gradle", ".nuxt", ".svelte-kit", ".build", "pods", "references",
                                      "third_party", "third-party", "generated", ".output", "output",
                                      "site-packages", "dist-packages", "bower_components", "__generated__",
                                      ".yarn", ".pnpm-store", ".venvs", ".eggs", ".dart_tool", ".pub-cache",
                                      ".angular", ".turbo", ".parcel-cache", ".vite", ".vs", ".idea", ".vscode"}
CODE_OUTPUTS = (".min.js", ".min.mjs", ".min.cjs", ".min.css", ".bundle.js", ".bundle.css", ".chunk.js",
                ".g.cs", ".g.i.cs", ".designer.cs", ".designer.vb", ".pb.go", ".pb.cc", ".pb.h", "_pb2.py",
                "_pb2.pyi", "_pb2_grpc.py", ".g.dart", ".gen.go", "-render.html")
CODE_SUFFIXES = frozenset("""
    .py .pyi .pyw .js .jsx .mjs .cjs .ts .tsx .mts .cts .css .scss .sass .less
    .c .h .cc .cpp .cxx .hh .hpp .hxx .cs .fs .fsx .vb .java .kt .kts .scala .groovy .swift .m .mm .rs .go
    .php .rb .r .lua .pl .pm .t .dart .ex .exs .erl .hrl .hs .ml .mli .clj .cljs .lisp .jl .sol .asm .s
    .sh .bash .zsh .fish .ps1 .psm1 .psd1 .bat .cmd .sql .cmake .mk .gradle .proto .tf
""".split()) | source_size.MARKUP
CODE_NAMES = {"makefile", "gnumakefile", "cmakelists.txt", "dockerfile", "containerfile", "rakefile", "jenkinsfile"}


def _working_tree(project: Path) -> set[str] | None:
    """Git выбирает отслеживаемые и новые файлы с учётом правил игнорирования. Читаем их с диска."""
    git = project / ".git"
    if not (git.is_file() or (git / "HEAD").is_file()):
        return None
    exclude = [f":(exclude,attr:linguist-{kind}{value})" for kind in ("generated", "vendored") for value in ("", "=true")]
    result = gitinfo.run(project, ["ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", *exclude],
                         timeout=CODE_SCAN_SEC)
    if result.returncode:
        raise ValueError("не удалось прочитать список файлов Git")
    # Пути Git — только фильтр для scandir. Не открываем произвольные пути из индекса и не заходим в подмодули.
    paths = set()
    for raw in result.stdout.split(b"\0"):
        path = os.path.normcase(raw.decode("utf-8", "surrogateescape"))
        while path and path not in paths:
            paths.add(path)
            path = os.path.dirname(path)
    return paths


def code_bytes(project: Path, *, monotonic=time.monotonic) -> int | None:
    """Сумма размеров исходников рабочего дерева. При неполном обходе размер неизвестен."""
    deadline = monotonic() + CODE_SCAN_SEC
    pending = [""]
    total = 0
    try:
        paths = _working_tree(project)
        while pending:
            if monotonic() >= deadline:
                return None
            relative = pending.pop()
            with os.scandir(files.resolve(project, relative)) as entries:
                for entry in entries:
                    if monotonic() >= deadline:
                        return None
                    name = entry.name.casefold()
                    child = f"{relative}/{entry.name}" if relative else entry.name
                    if paths is not None and os.path.normcase(child) not in paths:
                        continue
                    info = entry.stat(follow_symlinks=False)
                    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0):
                        continue
                    if stat.S_ISDIR(info.st_mode):
                        if name in CODE_SKIP_DIRS or name.startswith((".venv-", ".venv_", ".venv.")):
                            continue
                        parent = relative.rpartition("/")[2].casefold()
                        if parent == "bin" and name in ("debug", "release") or parent == "wwwroot" and name == "lib":
                            continue
                        if not (Path(entry.path) / ".git").exists():
                            pending.append(child)
                    elif stat.S_ISREG(info.st_mode) and not name.endswith(CODE_OUTPUTS) and ".generated." not in name:
                        suffix = os.path.splitext(name)[1]
                        if name in CODE_NAMES or suffix in CODE_SUFFIXES:
                            with files.resolve(project, child).open("rb") as stream:
                                try:
                                    total += source_size.count(stream, name if name in CODE_NAMES else suffix, deadline, monotonic)
                                except (source_size.SourceLimit, UnicodeError):
                                    continue  # Один непригодный файл не сбрасывает размеры остальных.
    except (OSError, Refused, ValueError, AssertionError, subprocess.TimeoutExpired):
        return None
    return total


def count_entries(text: str, status: str) -> int:
    """Записи второго уровня с активным Status; примеры кода и HTML-комментарии не считаются."""
    lines = []
    fence = None
    comment = False
    for line in text.splitlines():
        marker = re.match(r"^ {0,3}(`{3,}|~{3,})", line)
        if fence:
            if re.match(r"^ {0,3}" + re.escape(fence[0]) + "{" + str(len(fence)) + r",}\s*$", line):
                fence = None
        elif marker and not comment:
            fence = marker[1]
        else:
            visible = ""
            while line:
                if comment:
                    end = line.find("-->")
                    if end < 0:
                        break
                    line, comment = line[end + 3:], False
                else:
                    start = line.find("<!--")
                    if start < 0:
                        visible += line
                        break
                    visible += line[:start]
                    line, comment = line[start + 4:], True
            lines.append(visible)
    return sum(bool(re.search(r"^\s*\*\*Status:\*\*\s*" + status + r"\s*$", entry, re.M | re.I))
               for entry in re.split(r"^##\s+.+$", "\n".join(lines), flags=re.M)[1:])


def journal_count(project: Path, name: str, status: str) -> int | None:
    try:
        path = files.resolve(project, name)
        with path.open("rb") as stream:
            raw = stream.read(JOURNAL_MAX + 1)
        if len(raw) > JOURNAL_MAX:
            return None
        return count_entries(raw.decode("utf-8-sig"), status)
    except FileNotFoundError:
        return 0
    except (OSError, UnicodeError, Refused):
        return None


def read(project: Path, *, now=time.time, local=False) -> dict:
    result = {"findings": journal_count(project, "FINDINGS.md", "open"),
              "ideas": journal_count(project, "IDEAS.md", "proposed"),
              "changed": None, "unpushed": None, "modified": None, "git": "error", "github": None,
              "remotes": []}
    try:
        result["modified"] = project.stat().st_mtime
        # Наличие своего .git проверяется до запуска: чужой родительский репозиторий не учитывается.
        if not (project / ".git").exists():
            result["git"] = "not_git"
            return {**result, "checked_at": now()}
        out = gitinfo.run(project, ["status", "--porcelain=v2", "--branch", "-z", "--untracked-files=all"],
                          timeout=GIT_SEC)
        if out.returncode != 0:
            return {**result, "checked_at": now()}
        state = gitinfo.parse(out.stdout, truncate=False)
        result.update(git="ok", changed=len(state["files"]), modified=None)
        commit = gitinfo.run(project, ["log", "-1", "--format=%ct"], timeout=GIT_SEC)
        if commit.returncode == 0 and commit.stdout.strip():
            result["modified"] = int(commit.stdout.strip())
        for item in state["files"]:
            try:
                path = files.resolve(project, item["path"])
                stamp = (path if path.exists() else path.parent).stat().st_mtime
                result["modified"] = max(result["modified"] or 0, stamp)
            except (OSError, Refused):
                pass
        if state["upstream"]:
            result["unpushed"] = state["ahead"]
        elif b"# branch.oid (initial)\0" in out.stdout:
            result["unpushed"] = 0  # В новом репозитории ещё нет коммитов.
        else:
            unpublished = gitinfo.run(project, ["rev-list", "--count", "HEAD", "--not", "--remotes"],
                                      timeout=GIT_SEC)
            if unpublished.returncode == 0:
                result["unpushed"] = int(unpublished.stdout.strip())
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass  # Неизвестное значение остаётся null, а не превращается в ноль.
    if result["git"] == "ok":
        oid = re.search(rb"(?:^|\0)# branch.oid ([0-9a-f]{40}|[0-9a-f]{64})\0", out.stdout)
        head = oid[1].decode("ascii") if oid else None
        if local:
            try:
                repo = github_status.repository(project)
            except (OSError, ValueError, subprocess.TimeoutExpired):
                repo = None
            result["_github"] = (state["branch"], head, repo) if repo else None
        else:
            result["github"] = github_status.read(project, state["branch"], head)
        result["remotes"] = remote_status.read(project, state["branch"], head)
    return {**result, "checked_at": now()}
