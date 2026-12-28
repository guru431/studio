"""Порядок записи описи и восстановление незаконченной публикации медиатеки."""
import pytest

from studio_native import core, reference


@pytest.fixture(params=[reference, core])
def engine(request):
    return request.param


def test_recovery_protects_committed_files_and_rolls_back_only_fresh_links(tmp_path, engine):
    kept, staged, lost = "a" * 32, "b" * 32, "c" * 32
    intent = tmp_path / ".publishing.json"
    intent.touch()
    entries = {kept: {"size": 1}}
    removed = []
    previous = engine.library_start_write(entries, intent, lambda *_: [kept, lost, "../file"], removed.append)
    assert previous == {kept} and removed == [lost] and not intent.exists()
    intent.touch()
    entries[staged] = {"size": 2}
    engine.library_after_write(entries, previous, intent, removed.append, True)
    assert removed == [lost, staged] and intent.exists()
    del entries[kept]
    engine.library_after_write(entries, previous, intent, removed.append, False)
    assert removed == [lost, staged, kept] and not intent.exists()


def test_write_intent_before_first_rename_and_keep_download_index(tmp_path, engine):
    events = []
    names = ["one.mp4", "two.mp4"]
    ids = ["a" * 32, "b" * 32]
    prepared = {i: (tmp_path / str(i), 4.) for i in range(2)}
    paths = tmp_path, tmp_path / "final", tmp_path / ".publishing.json"

    def write(path, data):
        events.append((path.name, data))

    def replace(src, dst):
        events.append((src.name, dst.name))
        if src.name == "1":
            raise OSError()

    with pytest.raises(OSError):
        engine.library_commit_files(paths, prepared, names, ids, [0, 1], {"one.mp4": [0, "source"]}, (write, replace))
    assert events == [("downloaded.json", [[0, "source", ids[0]]]), ("assets.json", ids),
                      (".publishing.json", ids), ("0", ids[0]), ("1", ids[1])]
