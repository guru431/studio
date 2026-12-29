"""Порядок обхода материалов воркера и выбор сохраняемых частей загрузки."""
import os

from studio_native import core


def test_walk_and_manifest_order_with_unicode_names_and_nested_inputs(tmp_path):
    files = ("a", "z/a", "z/d/📝.txt", "c/clip", ".tmp", ".hidden/item", "f/видео.часть",
             "c/a/first", "c/b/second", "c/a/i/nested", "c/b/h/another")
    for name in files:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    for name in ("a" * 32, "A" * 32, "8" * 32, "e" * 31, "Ｆ" * 32):
        if not (tmp_path / name).exists():
            (tmp_path / name).mkdir()
    (tmp_path / ("c" * 32)).touch()
    assert core.worker_job_folders(tmp_path) == [
        item for item in tmp_path.iterdir() if item.name in ("8" * 32, "a" * 32)]
    for folder in (tmp_path, tmp_path / "c", tmp_path / ".tmp", tmp_path / "missing"):
        expected = [p for p in folder.rglob("*") if p.is_file()] if folder.is_dir() else []
        assert list(core.WorkerFiles(folder)) == expected


def test_tree_links_and_unrepresentable_names_follow_pathlib(tmp_path):
    root, other = tmp_path / "work", tmp_path / "elsewhere"
    root.mkdir()
    other.mkdir()
    (root / "plain").touch()
    (other / "other").touch()
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(other), str(root / "junction"))
    else:
        (root / "link").symlink_to(other / "other")
        (root / "dir").symlink_to(other, target_is_directory=True)
        (root / os.fsdecode(b"\xff.part")).touch()
    assert list(core.WorkerFiles(root)) == [p for p in root.rglob("*") if p.is_file() and not p.is_symlink()]


def test_partial_download_removes_incomplete_copies_and_preserves_owned_targets(tmp_path):
    source, dest = tmp_path / "source", tmp_path / "dest"
    source.mkdir()
    dest.mkdir()
    (dest / "existing.part").write_bytes(b"old")
    files = [source / name for name in ("video.mp4", "existing.part", "failed.part", "item.ytdl", "next.part")]
    attempts = []

    def copy(item, target, remaining):
        attempts.append((item.name, remaining))
        target.touch()
        if item.name == "failed.part":
            raise OSError()
        return 2

    core.worker_copy_parts(source, dest, files, 8, copy)
    assert attempts == [("failed.part", 8), ("item.ytdl", 8), ("next.part", 6)]
    assert not (dest / "failed.part").exists()
    assert (dest / "existing.part").read_bytes() == b"old"
