"""Проверки чтения утилиты и локальных звуковых файлов без GIL."""
import hashlib
from pathlib import Path
from types import SimpleNamespace

import pytest

from studio_native import core, reference


def test_mp3_tag_skipped_and_files_have_matching_parameters(tmp_path):
    mono = bytes.fromhex("ff fb 90 c0")
    stereo = bytes.fromhex("ff fb 90 00")
    first = tmp_path / "сводка.mp3"
    tagged = tmp_path / "tagged.mp3"
    other = tmp_path / "other.mp3"
    first.write_bytes(mono)
    tagged.write_bytes(b"ID3\x04\0\0\0\0\0\x04" + stereo + mono)
    other.write_bytes(stereo)
    missing = tmp_path / "missing.mp3"
    for path in (first, tagged, other, missing):
        assert core.audio_mp3_file(path) == reference.audio_mp3_file(path)
    for paths in ([], [first], [first, tagged], [first, other], [missing, first]):
        assert core.audio_mp3_files(paths) == reference.audio_mp3_files(paths)
    assert core.audio_mp3_files([first, tagged]) and not core.audio_mp3_files([first, other])


@pytest.mark.parametrize("engine", [reference, core])
def test_approved_program_rechecks_size_and_bytes_of_read_only_artifact(tmp_path, engine):
    payload = b"fixture" * 80000
    digest = hashlib.sha256(payload).hexdigest()
    (tmp_path / "current.sha256").write_text(digest, encoding="ascii")
    program = tmp_path / ("yt-dlp-" + digest)
    program.write_bytes(payload)

    class Artifact:
        """Подставные права POSIX на временных файлах Windows."""
        extra = 0

        def __init__(self, path):
            self.path = path

        def __str__(self):
            return str(self.path)

        __fspath__ = __str__

        def joinpath(self, name):
            return Artifact(self.path / name)

        __truediv__ = joinpath

        def resolve(self):
            return self

        def is_symlink(self):
            return False

        def stat(self):
            size = self.path.stat().st_size
            if self.path == program:
                size += self.extra
            return SimpleNamespace(st_mode=0o40555 if self.path.is_dir() else 0o100555, st_uid=0, st_size=size)

        def open(self, mode):
            return self.path.open(mode)

        def read_text(self, **kw):
            return self.path.read_text(**kw)

    def executable(file):
        return Path(file) == program

    assert engine.approved_program(Artifact(tmp_path), executable) == str(program)
    Artifact.extra = -1
    with pytest.raises(ValueError):
        engine.approved_program(Artifact(tmp_path), executable)
    Artifact.extra = 0
    program.write_bytes(payload[::-1])
    with pytest.raises(ValueError):
        engine.approved_program(Artifact(tmp_path), executable)
