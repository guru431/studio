"""Перенос моста на новый компьютер: `export-chats` / `import-chats` (`transfer`, IDEAS 09:I8)."""

import json
import zipfile
from pathlib import Path

import pytest

from studio_agent import __main__ as cli, store, transfer


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), "utf-8")


@pytest.fixture
def machines(tmp_path):
    old, new = tmp_path / "old-home", tmp_path / "new-home"
    old_root, new_root = tmp_path / "old-projects", tmp_path / "new-projects"
    for path in (old_root / "demo", new_root / "demo", old, new):
        path.mkdir(parents=True)
    store.save_config(old, store.Config(agent_id=3, name="Старый", projects_roots=[str(old_root)]))
    store.save_config(new, store.Config(agent_id=9, name="Новый", projects_roots=[str(new_root)]))
    return old, new, old_root.resolve(), new_root.resolve()


def test_round_trip_carries_mappings_and_choices_but_no_key_or_pin(machines, tmp_path):
    old, new, old_root, new_root = machines
    write(old / "codex-chats.json", {"c1": {"project": str(old_root / "demo"), "thread": "t1"},
                                     "c2": {"project": str(old_root / "gone"), "thread": "t2"}})
    write(old / "opencode" / "choices.json", {"c3": {"model": "m", "effort": "high"}})
    write(old / "choices.json", {"c1": {"model": "opus"}, "c9": {"model": "sonnet"}})
    for secret in ("key.bin", "pin.bin"):
        (old / secret).write_bytes(b"secret-blob")
    write(new / "choices.json", {"c9": {"model": "haiku"}})        # своё на новом компьютере сильнее
    archive = tmp_path / "transfer.zip"
    assert transfer.export(old, archive) == 3
    with zipfile.ZipFile(archive) as z:
        names = set(z.namelist())
        assert names == {"manifest.json", "codex-chats.json", "opencode/choices.json", "choices.json"}
        assert all(b"secret-blob" not in z.read(n) for n in names)
    assert transfer.import_(new, archive) == 4
    codex = json.loads((new / "codex-chats.json").read_text("utf-8"))
    assert codex["c1"] == {"project": str(new_root / "demo"), "thread": "t1"}       # путь — на корень нового
    assert codex["c2"]["project"] == str(old_root / "gone")                          # папки нет — как было
    assert json.loads((new / "choices.json").read_text("utf-8")) == {"c1": {"model": "opus"}, "c9": {"model": "haiku"}}
    assert json.loads((new / "opencode" / "choices.json").read_text("utf-8")) == {"c3": {"model": "m", "effort": "high"}}
    assert not (new / "key.bin").exists() and not (new / "pin.bin").exists()
    assert store.load_config(new).agent_id == 9                                       # config.json не трогается
    assert transfer.import_(new, archive) == 0                                         # повтор ничего не добавит
    (new_root / "gone").mkdir()
    replacements = []
    before = (new / "codex-chats.json").read_bytes()
    assert transfer.import_(new, archive, preview=True, replacements=replacements) == 0
    assert replacements == [("c2", "codex-chats.json", str(old_root / "gone"), str(new_root / "gone"))]
    assert (new / "codex-chats.json").read_bytes() == before
    transfer.import_(new, archive, rebind=["c2"])
    assert transfer._read(new / "codex-chats.json")["c2"] == {"project": str(new_root / "gone"), "thread": "t2"}


@pytest.mark.parametrize("engine", ["opencode", "antigravity", "pi"])
def test_windows_paths_move_to_the_new_root_case_insensitively(machines, tmp_path, engine):
    _, new, _, new_root = machines
    archive = tmp_path / "from-windows.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("manifest.json", json.dumps({"format": 1, "platform": "win32", "roots": ["C:\\Users\\Old\\Projects"]}))
        z.writestr(f"{engine}-chats.json", json.dumps({"c1": {"project": "c:\\users\\old\\projects\\demo",
                                                             "session": "s1", "studio": True}}))
        z.writestr(f"{engine}/choices.json", '{"c1": {"model": "check"}}')
        z.writestr("key.bin", b"x")
        z.writestr("../evil.json", b"{}")
    assert transfer.import_(new, archive) == 2
    data = json.loads((new / f"{engine}-chats.json").read_text("utf-8"))
    assert data == {"c1": {"project": str(new_root / "demo"), "session": "s1", "studio": True}}
    assert json.loads((new / engine / "choices.json").read_text("utf-8")) == {"c1": {"model": "check"}}
    assert not (new / "key.bin").exists() and not (new.parent / "evil.json").exists()


@pytest.mark.parametrize("content", [None, {"format": 2}, "not json"])
def test_foreign_archives_are_refused_without_writing(machines, tmp_path, content):
    _, new, _, _ = machines
    archive = tmp_path / "foreign.zip"
    with zipfile.ZipFile(archive, "w") as z:
        if content is not None:
            z.writestr("manifest.json", content if isinstance(content, str) else json.dumps(content))
        z.writestr("choices.json", "{}")
    with pytest.raises(transfer.TransferError):
        transfer.import_(new, archive)
    assert not (new / "choices.json").exists()


def _encrypted(archive):
    """Пометка «зашифровано» у второй записи центрального каталога (`choices.json`): zipfile сам так не пишет."""
    data = bytearray(archive.read_bytes())
    second = data.index(b"PK\x01\x02", data.index(b"PK\x01\x02") + 4)
    data[second + 8] |= 1
    archive.write_bytes(bytes(data))


MANIFEST = json.dumps({"format": 1, "platform": "win32", "roots": []})


@pytest.mark.parametrize("manifest, choices, spoil", [
    (MANIFEST + " " * transfer.MANIFEST_MAX, "{}", None),             # манифест больше предела — не распаковываем
    (MANIFEST, "[" * 100_000, None),                                  # RecursionError
    (MANIFEST, "{}", _encrypted),                                     # RuntimeError: нужен пароль
], ids=["manifest-size", "nesting", "encrypted"])
def test_hostile_archives_are_refused_without_a_traceback(machines, tmp_path, manifest, choices, spoil):
    _, new, _, _ = machines
    archive = tmp_path / "hostile.zip"
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("manifest.json", manifest)
        z.writestr("choices.json", choices)
    if spoil:
        spoil(archive)
    with pytest.raises(transfer.TransferError):
        transfer.import_(new, archive)
    assert not (new / "choices.json").exists()


@pytest.mark.parametrize("broken", ["unreadable", "invalid_json"])
def test_bad_local_catalog_aborts_before_altering_any_files(machines, tmp_path, monkeypatch, broken):
    old, new, _, _ = machines
    first, second = transfer.ALIASES[:2]
    write(old / first, {"incoming": {"session": "a"}})
    write(old / second, {"incoming": {"session": "b"}})
    archive = tmp_path / "source.zip"
    transfer.export(old, archive)
    write(new / first, {"existing": {"session": "first"}})
    write(new / second, {"existing": {"session": "second"}})
    if broken == "invalid_json":
        (new / second).write_bytes(b"{broken")
    else:
        original = Path.read_text

        def guarded(path, *args, **kwargs):
            if path == new / second:
                raise PermissionError
            return original(path, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", guarded)
    before = [(new / name).read_bytes() for name in (first, second)]
    with pytest.raises(transfer.CatalogError):
        transfer.import_(new, archive)
    assert [(new / name).read_bytes() for name in (first, second)] == before
    target = tmp_path / "export.zip"
    target.write_bytes(b"previous export")
    with pytest.raises(transfer.CatalogError):
        transfer.export(new, target)
    assert target.read_bytes() == b"previous export"


def test_lone_surrogate_paths_survive_export_and_import(machines, tmp_path):
    old, new, _, _ = machines
    project = "C:\\Projects\\bad\udc80name"                           # имя Windows, которого нет в UTF-8
    write(old / "codex-chats.json", {"c1": {"project": project, "thread": "t1"}})
    archive = tmp_path / "t.zip"
    assert transfer.export(old, archive) == 1
    assert transfer.import_(new, archive) == 1
    assert json.loads((new / "codex-chats.json").read_text("utf-8"))["c1"]["project"] == project


class Lock:
    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True


def test_import_refuses_while_the_bridge_runs_and_holds_its_lock_meanwhile(machines, tmp_path, monkeypatch, capsys):
    old, new, _, _ = machines
    write(old / "choices.json", {"c1": {"model": "opus"}})
    archive = tmp_path / "t.zip"
    transfer.export(old, archive)
    monkeypatch.setenv("STUDIO_AGENT_HOME", str(new))
    monkeypatch.setattr(cli.single, "acquire", lambda: None)            # замок у работающего моста
    assert cli.main(["import-chats", str(archive)]) == 1
    assert "Мост запущен" in capsys.readouterr().out and not (new / "choices.json").exists()
    lock = Lock()
    monkeypatch.setattr(cli.single, "acquire", lambda: lock)
    assert cli.main(["import-chats", str(archive)]) == 0
    assert lock.closed and (new / "choices.json").exists()


def test_console_commands_export_and_import(machines, tmp_path, monkeypatch, capsys):
    old, new, _, _ = machines
    monkeypatch.setattr(cli.single, "acquire", Lock)                   # настоящий мьютекс держит мост машины
    write(old / "choices.json", {"c1": {"model": "opus"}})
    archive = tmp_path / "t.zip"
    monkeypatch.setenv("STUDIO_AGENT_HOME", str(old))
    assert cli.main(["export-chats", str(archive)]) == 0
    monkeypatch.setenv("STUDIO_AGENT_HOME", str(new))
    assert cli.main(["import-chats", str(archive)]) == 0
    assert json.loads((new / "choices.json").read_text("utf-8")) == {"c1": {"model": "opus"}}
    (tmp_path / "junk.zip").write_bytes(b"not a zip")
    assert cli.main(["import-chats", str(tmp_path / "junk.zip")]) == 1
    out = capsys.readouterr().out
    assert "Сохранено файлов: 1" in out and "Добавлено записей: 1" in out and "не архив переноса" in out


def test_export_failure_does_not_replace_archive(machines, tmp_path, monkeypatch):
    old, _, *_ = machines
    archive = tmp_path / "move.zip"
    transfer.export(old, archive)
    before = archive.read_bytes()
    write(old / "codex-chats.json", {"new": "text"})

    def fail(*args):
        raise OSError
    with monkeypatch.context() as patch:
        patch.setattr(zipfile.ZipFile, "writestr", fail)
        with pytest.raises(OSError):
            transfer.export(old, archive)
    monkeypatch.setattr(transfer, "FILE_MAX", 8)
    with pytest.raises(transfer.TransferError):
        transfer.export(old, archive)
    assert archive.read_bytes() == before


def test_transfer_keeps_extra_root_identity_and_previews_without_writes(machines, tmp_path):
    from studio_agent import projects

    old, new, *_ = machines
    for home in (old, new):
        paths = [home / name for name in ("personal", "work")]
        for root in paths:
            (root / "demo").mkdir(parents=True)
        store.save_config(home, store.Config(projects_roots=list(map(str, paths))))
    alias = {"session": "local", "project": str(old / "work/demo")}
    write(old / "opencode-chats.json", {"one": alias})
    write(old / "opencode/choices.json", {"one": {"additional_directories": [str(old / "personal/demo")]}})
    archive = tmp_path / "move.zip"
    transfer.export(old, archive)
    before = {p: p.stat().st_mtime_ns for p in new.rglob("*")}
    report = {}
    assert transfer.import_(new, archive, preview=True, report=report) == 2
    assert report["roots"]["matched"] == 2
    assert before == {p: p.stat().st_mtime_ns for p in new.rglob("*")}
    assert transfer.import_(new, archive) == 2
    assert transfer._read(new / "opencode-chats.json")["one"]["project"] == str(new / "work/demo")
    assert transfer._read(new / "opencode/choices.json")["one"]["additional_directories"] == [str(new / "personal/demo")]
    assert projects.project_id(store.load_config(new), new / "work", "demo") == projects.project_id(
        store.load_config(old), old / "work", "demo")


def test_transfer_keeps_local_choices_and_newest_fitting_entries(machines, tmp_path, monkeypatch):
    old, new, *_ = machines
    write(new / store.CHOICES, {"local": {"model": "mine"}})
    write(old / store.CHOICES, {"local": {"model": "old"}, "first": {}, "last": {},
                                "bad": {"additional_directories": ["../outside"]}})
    archive = tmp_path / "move.zip"
    transfer.export(old, archive)
    monkeypatch.setattr(store, "CHOICES_MAX", 2)
    report = {}
    assert transfer.import_(new, archive, report=report) == 1
    assert transfer._read(new / store.CHOICES) == {"last": {}, "local": {"model": "mine"}}
    assert report["claude"] == {"kept": 1, "new": 1, "skipped": 2, "available": 0, "unknown": 0, "missing": 0}
