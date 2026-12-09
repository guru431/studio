import os
import subprocess

import pytest

from studio_agent import gitinfo, project_summary, source_size


def test_code_bytes_counts_nested_sources_and_skips_dependencies_and_assets(tmp_path):
    for name in (".git/tools.py", ".venv/lib/setup.py", "app/node_modules/lib/a.js", "vendor/lib.c",
                 "dist/bundle.js", ".tmp/script.ps1", "README.md", "assets/img.png"):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"ignored")
    assert project_summary.code_bytes(tmp_path) == 0
    (tmp_path / "app" / "main.PY").write_bytes("имя".encode())
    (tmp_path / "app" / "ui.tsx").write_bytes(b"12345")
    (tmp_path / "Makefile").write_bytes(b"123")
    assert project_summary.code_bytes(tmp_path) == 14


def test_code_bytes_incomplete_scan_is_unknown(tmp_path):
    assert project_summary.code_bytes(tmp_path / "missing") is None
    ticks = iter((0, 0, project_summary.CODE_SCAN_SEC))
    (tmp_path / "first.py").touch()
    assert project_summary.code_bytes(tmp_path, monotonic=lambda: next(ticks)) is None


def test_code_bytes_counts_embedded_source_and_skips_rendered_and_reference_data(tmp_path, monkeypatch):
    monkeypatch.setattr(source_size, "BLOCK", 37)
    uri = b"data:image/png;base64," + b"A" * 2000
    source = b"const icon = '" + uri + b"';"
    html = (b"<!-- <script>example</script> --><img src='" + uri + b"'>"
            b"<script type='application/json'>[123]</script><script src='lib.js'>ignored</script>"
            b"<script type='module'>" + source + b"</script><style>.x{color:red}</style>")
    (tmp_path / "view.html").write_bytes(html)
    (tmp_path / "snapshot-render.html").write_bytes(html)
    (tmp_path / "references").mkdir()
    (tmp_path / "references" / "saved.html").write_bytes(html)
    (tmp_path / "main.js").write_bytes(source)
    assert project_summary.code_bytes(tmp_path) == 2 * len(b"const icon = '';") + len(b".x{color:red}")


def test_code_bytes_handles_component_code_and_windows_script_encoding(tmp_path):
    (tmp_path / "component.astro").write_bytes(b"---\r\nlet n = 1;\r\n---\r\n<p>page</p><script>go()</script>")
    (tmp_path / "second.astro").write_bytes("---\nlet n = 1;\n---\n<p>page</p>".encode("utf-16"))
    (tmp_path / "task.ps1").write_bytes("'data:image/png;base64,QUJD'".encode("utf-16"))
    (tmp_path / "binary.js").write_bytes(b"\x00\xff")
    assert project_summary.code_bytes(tmp_path) == len(b"let n = 1;\r\ngo()''let n = 1;\n")


def test_code_bytes_skips_linked_directories(tmp_path):
    project, outside = tmp_path / "project", tmp_path / "outside"
    project.mkdir()
    outside.mkdir()
    (outside / "extra.js").write_bytes(b"123")
    link = project / "linked"
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(outside), str(link))
    else:
        link.symlink_to(outside, target_is_directory=True)
    try:
        assert project_summary.code_bytes(project) == 0
    finally:
        if os.name == "nt":
            link.rmdir()
        else:
            link.unlink()


def test_journals_count_only_active_entries_outside_comments_and_code(tmp_path):
    text = """# Findings
## First
**Status:** open
## Closed
**Status:** deferred
<!--
## Comment
**Status:** open
-->
~~~markdown
## Example
**Status:** open
~~~
```html
<!-- незакрытый комментарий в примере не скрывает настоящие записи
```
## Second
**Status:** OPEN
### Explanation
text
"""
    (tmp_path / "FINDINGS.md").write_text(text, encoding="utf-8-sig")
    (tmp_path / "IDEAS.md").write_text("## Idea\n**Status:** proposed\n", encoding="utf-8")
    (tmp_path / "FINDINGS-archive.md").write_text("## Old\n**Status:** open\n", encoding="utf-8")
    result = project_summary.read(tmp_path, now=lambda: 1234)
    assert result["findings"] == 2 and result["ideas"] == 1
    assert result["git"] == "not_git" and result["changed"] is None and result["unpushed"] is None
    assert result["checked_at"] == 1234


def test_missing_empty_and_unreadable_journals_are_distinct(tmp_path, monkeypatch):
    assert project_summary.read(tmp_path)["findings"] == 0
    (tmp_path / "FINDINGS.md").write_bytes(b"\xff")
    assert project_summary.read(tmp_path)["findings"] is None
    (tmp_path / "FINDINGS.md").write_text("# Findings\n", encoding="utf-8")
    assert project_summary.read(tmp_path)["findings"] == 0
    monkeypatch.setattr(project_summary, "JOURNAL_MAX", 2)
    assert project_summary.read(tmp_path)["findings"] is None


def test_journal_symlink_outside_project_is_not_read(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    target = tmp_path / "private.md"
    target.write_text("## Secret\n**Status:** open", encoding="utf-8")
    try:
        (project / "FINDINGS.md").symlink_to(target)
    except OSError:
        pytest.skip("символические ссылки недоступны")
    assert project_summary.read(project)["findings"] is None


def test_summary_counts_all_files_and_uses_commit_and_local_modification_times(tmp_path, monkeypatch):
    (tmp_path / ".git").mkdir()
    (tmp_path / "a").write_text("new")
    (tmp_path / "b").write_text("new")
    os.utime(tmp_path / "a", (200, 200))
    os.utime(tmp_path / "b", (150, 150))
    monkeypatch.setattr(gitinfo.limits, "GIT_FILES_MAX", 1)
    seen = []

    def run(project, args, **kwargs):
        seen.append(args)
        if args[0] in ("config", "remote"):
            return subprocess.CompletedProcess(args, 1, b"")
        assert kwargs["timeout"] == 5
        out = (b"# branch.head main\0# branch.upstream origin/main\0# branch.ab +3 -1\0? a\0? b\0"
               if args[0] == "status" else b"100\n")
        return subprocess.CompletedProcess(args, 0, out)

    monkeypatch.setattr(gitinfo, "run", run)
    result = project_summary.read(tmp_path, now=lambda: 300)
    assert (result["changed"], result["unpushed"], result["modified"], result["git"]) == (2, 3, 200, "ok")
    assert "--untracked-files=all" in seen[0] and len(seen) == 4
    assert result["github"] is None


def test_git_failure_preserves_journal_counts_and_does_not_report_clean(tmp_path, monkeypatch):
    (tmp_path / ".git").mkdir()
    (tmp_path / "FINDINGS.md").write_text("## Bug\n**Status:** open", encoding="utf-8")

    def fail(*args, **kwargs):
        raise subprocess.TimeoutExpired("git", 5)

    monkeypatch.setattr(gitinfo, "run", fail)
    result = project_summary.read(tmp_path, now=lambda: 300)
    assert result["findings"] == 1 and result["ideas"] == 0
    assert result["git"] == "error" and result["changed"] is None and result["unpushed"] is None


def test_unreadable_git_history_does_not_mean_no_unpushed_commits(tmp_path, monkeypatch):
    (tmp_path / ".git").mkdir()

    def run(project, args, **kwargs):
        return subprocess.CompletedProcess(args, 0 if args[0] == "status" else 128,
            b"# branch.oid abc\0# branch.head main\0" if args[0] == "status" else b"")

    monkeypatch.setattr(gitinfo, "run", run)
    result = project_summary.read(tmp_path, now=lambda: 300)
    assert result["changed"] == 0 and result["unpushed"] is None and result["modified"] is None


@pytest.mark.integration
def test_real_git_summary_staged_untracked_deleted_and_unpushed(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.setenv("GIT_AUTHOR_DATE", "2026-01-01T00:00:00+00:00")
    monkeypatch.setenv("GIT_COMMITTER_DATE", "2026-01-01T00:00:00+00:00")
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"]

    def run(*args):
        return subprocess.run([*git, *args], check=True, capture_output=True)

    run("init", "-q")
    assert project_summary.read(repo)["unpushed"] == 0
    (repo / "a.txt").write_text("a")
    (repo / "b.txt").write_text("b")
    run("add", "-A")
    run("commit", "-qm", "initial")
    assert project_summary.read(repo)["unpushed"] == 1  # Без remote первый коммит ещё не опубликован.
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", "-q", str(remote)], check=True, capture_output=True)
    run("remote", "add", "origin", str(remote))
    run("push", "-u", "origin", "HEAD")
    assert project_summary.read(repo)["unpushed"] == 0
    (repo / "a.txt").write_text("staged")
    run("add", "a.txt")
    (repo / "b.txt").unlink()
    (repo / "folder").mkdir()
    (repo / "folder" / "new.txt").write_text("new")
    result = project_summary.read(repo)
    assert result["changed"] == 3
    run("add", "-A")
    run("commit", "-qm", "second")
    assert project_summary.read(repo)["unpushed"] == 1
    # Ветка без upstream с уже опубликованными коммитами не считается незапушенной.
    run("checkout", "-qb", "other")
    run("push", "origin", "HEAD")
    assert project_summary.read(repo)["unpushed"] == 0
