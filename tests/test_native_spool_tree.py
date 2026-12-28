"""Подсчёт реальных файлов, включая правила перехода по ссылкам."""
import os

from studio_native import core, reference


def test_worker_volume_counts_hidden_and_hard_linked_files_per_entry(tmp_path):
    root, other = tmp_path / "work", tmp_path / "home"
    (root / "nested").mkdir(parents=True)
    (root / ".hidden").mkdir()
    other.mkdir()
    first = root / "nested" / "запись.mp4"
    first.write_bytes(b"abc")
    (root / ".hidden" / "file").write_bytes(b"12")
    (root / "empty").touch()
    (other / "link").hardlink_to(first)
    directories = (root, other, tmp_path / "missing", first)
    assert core.worker_tree_usage(directories) == reference.worker_tree_usage(directories) == (4, 8)


def test_worker_volume_matches_pathlib_on_junctions_and_symbolic_links(tmp_path):
    root, target = tmp_path / "work", tmp_path / "other"
    root.mkdir()
    target.mkdir()
    (target / "part").write_bytes(b"012345")
    (root / "unit").write_bytes(b"42")
    link = root / "nested"
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)
        (root / "file").symlink_to(target / "part")
        (root / "missing").symlink_to(target / "missing")
        assert core.worker_tree_usage((root,)) == (1, 2)
    for directories in ((root,), (link,), (root, link)):
        assert core.worker_tree_usage(directories) == reference.worker_tree_usage(directories)
