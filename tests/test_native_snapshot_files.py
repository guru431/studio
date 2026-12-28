"""Исключения при публикации и границы окружения репетиции восстановления."""
import os
import shutil

import pytest

from studio_native import core, reference


@pytest.fixture(params=[reference] if core is reference else [reference, core])
def engine(request):
    return request.param


def test_directory_uses_glob_character_width_and_preserves_partial_files(engine, tmp_path):
    import re

    names = ["studio-20270802.db", "studio-20270803.db", "studio-20270804.db.part", "studio-2027080.db",
             "studio-2027080я.db", ".schema-12-20270101T010000Z-000000000001.db.part", ".schema-private.db.part"]
    for name in names:
        (tmp_path / name).touch()
    for glob in (True, False):
        assert engine.snapshot_directory(tmp_path, "studio-????????.db", glob) == (3, "studio-2027080я.db")
    engine.snapshot_parts(tmp_path, False, re.compile(r"schema-\d+-\d{8}T\d{6}Z-[0-9a-f]{12}\.db"))
    assert {p.name for p in tmp_path.iterdir()} == set(names) - {names[5]}


def test_publication_requires_matching_durable_snapshot(engine, tmp_path):
    source = tmp_path / "source.db"
    source.write_bytes(b"a" * (256 << 10) + b"b")
    target = tmp_path / "копии" / "backup.db"
    target.parent.mkdir()
    target.write_bytes(b"old")

    def corrupt(src, staged):
        staged.write_bytes(src.read_bytes()[:-1] + b"c")

    with pytest.raises(OSError, match="backup differs"):
        engine.publish_snapshot(source, target, corrupt, os.replace)
    assert target.read_bytes() == b"old"
    assert list(target.parent.iterdir()) == [target]
    engine.publish_snapshot(source, target, shutil.copyfile, os.replace)
    assert target.read_bytes() == source.read_bytes()


def test_rotation_does_not_replace_a_concurrently_created_destination(engine, tmp_path):
    before, after, backup, target = [tmp_path / name for name in ("before", "after", "backup", "target")]
    before.write_bytes(b"before")
    after.write_bytes(b"after")
    target.write_bytes(b"concurrent")
    with pytest.raises(FileExistsError):
        engine.publish_rotation(before, after, backup, target)
    assert backup.read_bytes() == b"before"
    assert target.read_bytes() == b"concurrent"


def test_rehearsal_child_uses_only_the_isolated_database_and_environment(engine, tmp_path):
    source = {"STUDIO_DB": "other", "STUDIO_EXTRA": "private", "PATH": "bin"}
    db, media, sock = tmp_path / "db", tmp_path / "media", tmp_path / "web.sock"
    env, args = engine.rehearsal_launch(source, "key", db, media, "https://example.test", "python", tmp_path, sock)
    assert env == {"PATH": "bin", "STUDIO_DATA_KEY": "key", "STUDIO_DB": str(db),
                   "STUDIO_MEDIA_DIR": str(media), "STUDIO_ORIGIN": "https://example.test",
                   "STUDIO_REHEARSAL_CHILD": "1"}
    assert args == ["python", "-m", "uvicorn", "main:app", "--app-dir", str(tmp_path),
                    "--uds", str(sock), "--no-access-log"]
    assert source["STUDIO_DB"] == "other"
