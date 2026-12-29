"""Обход работает только с каталогами учёток и не переходит по символическим ссылкам."""
import os

import pytest

from studio_native import core


def test_reconcile_nested_and_unlisted_files(golden, tmp_path):
    for folder in ("u3/сканы", "u003/export", "u٣", "u", "u1x", "backup"):
        path = tmp_path / folder
        path.mkdir(parents=True)
        (path / "1.bin").write_bytes(b"")
    (tmp_path / "u4").write_bytes(b"")
    try:
        (tmp_path / "u3" / "alias").symlink_to(tmp_path / "backup", target_is_directory=True)
    except OSError:
        pass
    expected = {"u3/сканы/1.bin", "u3/2.bin"}
    result = core.backup_inventory(tmp_path, expected, True)
    golden.check("backup_inventory", result)
    assert result["extra_paths"] == ["u003/export/1.bin"]
    assert result["missing_paths"] == ["u3/2.bin"]
    with pytest.raises(OSError):
        core.backup_inventory(tmp_path / "absent", expected, False)


@pytest.mark.skipif(os.name == "nt", reason="Имена с произвольными байтами требуют POSIX")
def test_reconcile_surrogateescape(tmp_path):
    folder = tmp_path / "u1"
    folder.mkdir()
    (folder / os.fsdecode(b"\xff")).touch()
    report = core.backup_inventory(tmp_path, set(), True)
    assert report["extra_paths"] == ["u1/" + os.fsdecode(b"\xff")]
    assert report["extra"] == report["available"] == 1
