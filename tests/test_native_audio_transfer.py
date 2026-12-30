"""Кому принадлежит каталог аудиозадания при обрыве связи или отказе обработки."""
import asyncio
import json
from types import SimpleNamespace

import pytest

import audio
import audio_worker
from studio_native import core


def test_acknowledged_conversion_copies_only_the_expected_output(tmp_path, monkeypatch):
    folder = tmp_path / audio_worker.DIRECTORY
    folder.mkdir()
    source, output = tmp_path / "input.wav", tmp_path / "converted.mp3"
    source.write_bytes(b"input")
    closed = []

    async def connect(path, *, limit):
        assert path == str(tmp_path / audio_worker.SOCKET) and limit == audio_worker.RESULT_MAX + 1
        reader = asyncio.StreamReader()

        def write(packet):
            name, operation, count, options = json.loads(packet)
            assert packet.endswith(b"\n")
            assert (operation, count, options) == ("compress", 1, {})
            job = folder / name
            assert (job / "0").read_bytes() == b"input"
            (job / "result.mp3").write_bytes(b"result")
            (job / "result.wav").write_bytes(b"other")
            reader.feed_data(b"+ok")
            reader.feed_eof()

        async def drain():
            pass

        return reader, SimpleNamespace(write=write, drain=drain, close=lambda: closed.append(True))

    monkeypatch.setattr(asyncio, "open_unix_connection", connect, raising=False)
    assert asyncio.run(audio_worker.request(tmp_path, "compress", [source], output, {})) == b"ok"
    assert closed == [True] and output.read_bytes() == b"result"
    assert not list(folder.iterdir())


def test_unacknowledged_audio_job_keeps_worker_files_and_refuses_early_output(tmp_path):
    source = tmp_path / "recording"
    source.write_bytes(b"abc")
    job = core.AudioTransfer(tmp_path, "probe", 3, audio.AudioError)
    with pytest.raises(audio.AudioError):
        job.stage([source, source], 2, 5)
    assert job.cleanup and not (tmp_path / "0").exists()
    job.stage([source], 1, 3)
    job.submit(SimpleNamespace(write=lambda packet: None), {})
    assert not job.cleanup
    with pytest.raises(audio.AudioError):
        job.acknowledge(b"-")
    with pytest.raises(audio.AudioError):
        job.copy_result(tmp_path / "out", {}, None)
    assert not job.cleanup and (tmp_path / "0").read_bytes() == b"abc"


def test_audio_worker_reply_limit_is_cumulative_and_cleanup_survives_overflow(tmp_path):
    source = tmp_path / "recording"
    source.write_bytes(b"abc")
    job = core.AudioTransfer(tmp_path, "probe", 3, audio.AudioError)
    job.stage([source], 1, 3)
    job.submit(SimpleNamespace(write=lambda packet: None), {})
    job.acknowledge(b"+")
    job.append(b"ab")
    with pytest.raises(audio.AudioError):
        job.append(b"cd")
    assert job.cleanup
