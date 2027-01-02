import os
import sqlite3

import pytest

from studio_agent import mirror
from studio_agent.errors import Refused
from platform_fs import create_directory_link


def test_mirror_keeps_existing_directory_links_and_their_contents(tmp_path):
    dest = tmp_path / "copy"
    dest.mkdir()
    folder = dest / "folder"
    folder.mkdir()
    (folder / "note.txt").write_text("kept", encoding="utf-8")
    create_directory_link(folder, dest / "linked")
    before = mirror.scan(dest)["entries"]
    assert before["linked"] == mirror.SKIPPED
    transfer = mirror.Transfer(dest, "test", "ticket")
    try:
        with pytest.raises(Refused):
            transfer.apply(mirror.fingerprint(before), {"linked": mirror.DIRECTORY}, [])
        assert (dest / "linked" / "note.txt").read_text(encoding="utf-8") == "kept"
    finally:
        transfer.close()


def test_relative_link_in_a_new_mirrored_folder_resolves_inside_the_project(tmp_path):
    dest = tmp_path / "copy"
    dest.mkdir()
    (dest / "note.txt").write_text("kept", encoding="utf-8")
    before = mirror.scan(dest)["entries"]
    transfer = mirror.Transfer(dest, "test", "ticket")
    target = os.path.join("..", "note.txt")
    try:
        try:
            transfer.apply(mirror.fingerprint(before), {"docs/link": ["link", target, 0, 0],
                                                        "docs": mirror.DIRECTORY}, [])
        except OSError as error:
            if getattr(error, "winerror", None) == 1314:
                assert mirror.scan(dest)["entries"] == before
                pytest.skip("символические ссылки недоступны без разрешения Windows (1314)")
            raise
        assert (dest / "docs" / "link").resolve(strict=True) == dest / "note.txt"
    finally:
        transfer.close()


def test_open_sqlite_database_and_its_journals_are_skipped_with_reasons(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    conn = sqlite3.connect(project / "data.db")
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA wal_autocheckpoint=0")
        conn.execute("CREATE TABLE records(value)")
        conn.execute("INSERT INTO records VALUES(1)")
        conn.commit()
        plain = mirror.scan(project)["entries"]
        assert plain["data.db"] == plain["data.db-wal"] == plain["data.db-shm"] == mirror.SKIPPED
        named = mirror.scan(project, reasons=True)["entries"]
        assert named["data.db"] == ["skip", "sqlite", 0, 0]
        assert named["data.db-wal"] == named["data.db-shm"] == ["skip", "sqlite-journal", 0, 0]
    finally:
        conn.close()
    after = mirror.scan(project)["entries"]
    assert after["data.db"][0] == "file" and "data.db-wal" not in after


def test_empty_journal_does_not_hide_a_closed_database(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    with sqlite3.connect(project / "data.db") as conn:
        conn.execute("CREATE TABLE records(value)")
    conn.close()
    (project / "data.db-journal").write_bytes(b"")
    (project / "notes.log-wal").write_bytes(b"not a journal")   # рядом нет базы SQLite
    (project / "notes.log").write_bytes(b"plain text")
    entries = mirror.scan(project, reasons=True)["entries"]
    assert entries["data.db"][0] == "file"
    assert entries["data.db-journal"] == ["skip", "sqlite-journal", 0, 0]
    assert entries["notes.log-wal"][0] == "file"


def test_identity_names_the_projects_folder_of_the_project(tmp_path):
    first, second = tmp_path / "first", tmp_path / "second"
    (second / "app").mkdir(parents=True)
    first.mkdir()
    roots = [str(first), str(second)]
    found = mirror.identity(roots, second / "app")
    root = mirror.projects.list_roots(roots)[1]
    assert found["name"] == "app" and found["root"] == root["id"] and found["folder"] == root["path"]
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    assert "root" not in mirror.identity(roots, outside)


def test_failed_replacement_restores_previous_files_and_clears_staging(tmp_path, monkeypatch):
    destination = tmp_path / "copy"
    destination.mkdir()
    (destination / "keep.txt").write_bytes(b"old")
    before = mirror.scan(destination)["entries"]
    transfer = mirror.Transfer(destination, "test", "ticket")
    transfer.write([["keep.txt", 0, "bmV3"], ["new.txt", 0, "bmV3"]])
    sha = mirror.files.version(b"new")
    updates = {path: ["file", sha, 3, 0] for path in ("keep.txt", "new.txt")}
    move = os.rename if os.name == "nt" else os.link

    def fail_second(source, target):
        if target.name == "new.txt":
            raise PermissionError
        move(source, target)

    monkeypatch.setattr(mirror.os, "rename" if os.name == "nt" else "link", fail_second)
    try:
        with pytest.raises(PermissionError):
            transfer.apply(mirror.fingerprint(before), updates, [])
        assert mirror.scan(destination)["entries"] == before
    finally:
        transfer.close()
    assert not transfer.temp.exists()


@pytest.mark.skipif(os.name != "posix", reason="Символические ссылки POSIX")
@pytest.mark.parametrize("names", [("a", "z"), ("z", "a")])
def test_mirror_removes_a_directory_and_its_symlink_in_either_order(tmp_path, names):
    destination = tmp_path / "copy"
    destination.mkdir()
    folder_name, link_name = names
    (destination / folder_name).mkdir()
    (destination / link_name).symlink_to(folder_name, target_is_directory=True)
    before = mirror.scan(destination)["entries"]
    transfer = mirror.Transfer(destination, "test", "ticket")
    try:
        transfer.apply(mirror.fingerprint(before), {}, sorted(names))
    finally:
        transfer.close()
    assert not list(destination.iterdir())


@pytest.mark.skipif(os.name != "posix", reason="В Windows нет исполняемых битов POSIX")
def test_replacing_posix_file_keeps_its_execute_bits(tmp_path):
    destination = tmp_path / "copy"
    destination.mkdir()
    script = destination / "run"
    script.write_bytes(b"old")
    script.chmod(0o651)
    before = mirror.scan(destination)["entries"]
    transfer = mirror.Transfer(destination, "test", "ticket")
    try:
        transfer.write([["run", 0, "bmV3"]])
        transfer.apply(mirror.fingerprint(before), {"run": ["file", mirror.files.version(b"new"), 3, 1]}, [])
        assert script.read_bytes() == b"new"
        assert script.stat().st_mode & 0o777 == 0o651
    finally:
        transfer.close()


def test_discovers_renamed_clones_across_roots_and_labels_name_only_matches(tmp_path, monkeypatch):
    first, second = tmp_path / "first", tmp_path / "second"
    original_name = first / "Project"
    no_git = second / "project"
    renamed = second / "clone"
    for folder in (original_name, no_git, renamed):
        folder.mkdir(parents=True)
    matching = mirror._repository_id("https://git.example.com/team/work.git")
    assert matching == mirror._repository_id("git@git.example.com:team/work")
    assert matching == mirror._repository_id("ssh://git@git.example.com:22/team/work.git")
    assert matching == mirror._repository_id("https://user:example@git.example.com:443/team/work.git?private=example")
    assert matching != mirror._repository_id("https://git.example.com:9443/team/work.git")
    different = mirror._repository_id("https://git.example.com/team/unrelated.git")
    monkeypatch.setattr(mirror, "_repositories", lambda path: {
        renamed: {matching}, original_name: {different}, no_git: set(),
    }[path])
    result = mirror.candidates([first, second], "project", [matching])
    assert result["complete"]
    assert {(item["name"], item["folder"], item["match"]) for item in result["items"]} == {
        ("project", str(second), "name"), ("clone", str(second), "repository"),
    }


def test_discovery_preserves_results_from_accessible_roots(tmp_path):
    available = tmp_path / "available"
    (available / "project").mkdir(parents=True)
    result = mirror.candidates([available, tmp_path / "missing"], "project", [])
    assert result["complete"] is False
    assert [item["name"] for item in result["items"]] == ["project"]


def test_linked_worktree_is_rejected_before_transfer(tmp_path):
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    (worktree / ".git").write_text("gitdir: ../../project/.git/worktrees/worktree\n", encoding="utf-8")
    root, = mirror.projects.list_roots([tmp_path])
    for operation in (lambda: mirror.scan(worktree), lambda: mirror.read(worktree, []),
                      lambda: mirror.destination([tmp_path], root["id"], worktree.name, metadata_only=True)):
        with pytest.raises(Refused) as error:
            operation()
        assert error.value.code == "conflict" and "отдельный клон" in error.value.message


def test_remote_config_ignores_include_and_returns_only_repository_signatures(tmp_path, monkeypatch):
    import subprocess

    project = tmp_path / "demo"
    (project / ".git").mkdir(parents=True)
    (project / ".git/config").touch()
    def git(path, args, *, timeout):
        assert path == project
        assert args == ["config", "--no-includes", "--file", str(project / ".git/config"), "-z",
                        "--get-regexp", mirror.REMOTE_KEY]
        assert timeout == 2
        return subprocess.CompletedProcess(args, 0,
            b"remote.origin.url\nhttps://user:token@git.example.com/team/work.git\0", b"")
    monkeypatch.setattr(mirror.gitinfo, "run", git)
    assert mirror.identity([tmp_path], project) == {
        "name": "demo", "repositories": [mirror._repository_id("https://git.example.com/team/work")],
        "root": mirror.projects.list_roots([tmp_path])[0]["id"], "folder": os.path.realpath(tmp_path),
    }


def test_excluded_paths_are_skipped_without_reading_or_walking(tmp_path, monkeypatch):
    """Постоянные исключения: `.venv` не обходится (предел записей), содержимое не читается."""
    project = tmp_path / "project"
    (project / ".venv" / "lib").mkdir(parents=True)
    (project / "web" / "node_modules").mkdir(parents=True)
    (project / "web" / "node_modules" / "a.js").write_bytes(b"x")
    (project / "web" / "app.js").write_bytes(b"app")
    for index in range(5):
        (project / ".venv" / "lib" / f"{index}.py").write_bytes(b"")
    monkeypatch.setattr(mirror, "ENTRY_MAX", 6)
    with pytest.raises(Refused, match="too_large"):
        mirror.scan(project)
    entries = mirror.scan(project, [".venv", "web/node_modules"])["entries"]
    assert entries == {".venv": mirror.SKIPPED, "web": mirror.DIRECTORY, "web/node_modules": mirror.SKIPPED,
                       "web/app.js": entries["web/app.js"]} and entries["web/app.js"][0] == "file"


@pytest.mark.skipif(os.name != "nt", reason="имя с точкой в конце создаётся только путём \\\\?\\ Windows")
def test_a_name_the_platform_refuses_is_skipped_not_fatal(tmp_path):
    """Файл с именем, которого протокол не принимает, не роняет сравнение: запись «пропущен», без обхода."""
    project = tmp_path / "project"
    (project / "src").mkdir(parents=True)
    (project / "src" / "ok.py").write_bytes(b"x")
    odd = "\\\\?\\" + str(project / "trailing.")
    os.mkdir(odd)
    with open(odd + "\\inside.txt", "wb") as stream:
        stream.write(b"y")
    try:
        entries = mirror.scan(project)["entries"]
        assert entries["trailing."] == mirror.SKIPPED
        assert set(entries) == {"src", "src/ok.py", "trailing."}
    finally:
        os.remove(odd + "\\inside.txt")
        os.rmdir(odd)


def test_posix_exclusions_accept_names_windows_forbids(monkeypatch):
    monkeypatch.setattr(mirror.files, "WINDOWS", False)
    assert mirror.valid_exclude(["logs/2026-11-20T10:11:12.log", "aux.c"]) is True
    monkeypatch.setattr(mirror.files, "WINDOWS", True)
    assert mirror.valid_exclude(["logs/2026-11-20T10:11:12.log"]) is False


@pytest.mark.parametrize("value,ok", [
    ([".venv", "web/node_modules"], True), ([], True), ([".git"], False), ([".git/objects"], False),
    (["../x"], False), (["/abs"], False), (["a//b"], False), ([""], False), ("x", False), ([1], False),
    ([f"d{i}" for i in range(mirror.EXCLUDE_MAX + 1)], False),
])
def test_exclusions_are_exact_relative_paths_outside_git(value, ok):
    assert mirror.valid_exclude(value) is ok


def test_patterns_skip_a_whole_subtree_and_prevent_writes_into_it(tmp_path):
    dest = tmp_path / "demo"
    (dest / "src" / "cache").mkdir(parents=True)
    (dest / "src" / "cache" / "file").write_bytes(b"old")
    (dest / ".git").mkdir()
    (dest / ".git" / "cache").write_bytes(b"git")
    patterns = ["**/ca?he"]
    assert mirror.valid_patterns(patterns)
    for bad in ["../*", "**/**/cache", "src/[a]", "src/a:b", "a\ud800"]:
        assert not mirror.valid_patterns([bad])
    before = mirror.scan(dest, patterns=patterns)["entries"]
    assert before["src/cache"] == mirror.SKIPPED and "src/cache/file" not in before
    assert before[".git/cache"][0] == "file"
    transfer = mirror.Transfer(dest, "test", "ticket")
    try:
        with pytest.raises(Refused, match="invalid"):
            transfer.apply(mirror.fingerprint(before), {"src/cache/new": mirror.DIRECTORY}, [], patterns=patterns)
        assert not (dest / "src" / "cache" / "new").exists()
    finally:
        transfer.close()


def test_mirror_read_checks_whole_byte_budget_and_rejects_boolean_offsets(tmp_path, monkeypatch):
    monkeypatch.setattr(mirror, "CHUNK", 3)
    (tmp_path / "part").write_bytes(b"abcd")
    assert mirror.read(tmp_path, [["part", 1, 3]]) == {"chunks": [["part", 1, "YmNk"]]}
    for reads in [[["part", False, 2]], [["part", 0, 2], ["part", 2, 2]], [["part", 0, True]]]:
        with pytest.raises(Refused, match="invalid"):
            mirror.read(tmp_path, reads)


def test_received_packet_is_validated_before_the_first_write(tmp_path, monkeypatch):
    monkeypatch.setattr(mirror, "CHUNK", 3)
    transfer = mirror.Transfer(tmp_path / "dest", "test", "ticket")
    try:
        with pytest.raises(Refused, match="too_large"):
            transfer.write([["a", 0, "YWJj"], ["b", 0, "ZA=="]])
        assert not list(transfer.incoming.iterdir())
        transfer.write([["a", 0, "YQ=="], ["a", 1, "YmM="]])
        assert (transfer.incoming / mirror.files.version(b"a")).read_bytes() == b"abc"
    finally:
        transfer.close()
