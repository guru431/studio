"""Передача аудио обработчику и планирование дорожек."""
from io import BytesIO
from pathlib import PureWindowsPath

import pytest

from studio_native import core


def test_dictation_and_sample_fields():
    assert core.dictation_fields({"connection_id": "000", "language": "auto", "chat_id": "c"},
                ("ru", "en")) == (None, 0, "c")
    assert core.dictation_fields({"language": "en"}, ("ru", "en")) == ('en', None, None)
    assert core.voice_probe("\x1cе\u0308лка \n рядом", 10) == "ёлка рядом"
    assert core.speech_sample_fields("текст", {}, {"auto", "en"}) == {'text': 'текст', 'language': 'auto'}
    for bad in ({"language": "de"}, {"connection_id": " 1"}, {"connection_id": "1" * 19}):
        with pytest.raises(ValueError):
            core.dictation_fields(bad, ("ru", "en"))
    with pytest.raises(ValueError):
        core.speech_sample_fields("x", {"voice_language": "de"}, {"auto", "en"})


def test_audio_copy_carries_remaining_quota_across_parts():
    copied = BytesIO()
    left = core.audio_copy(BytesIO(b"abc").read, copied.write, 4)
    assert left == 1
    assert core.audio_copy(BytesIO(b"de").read, copied.write, left) is None
    assert copied.getvalue() == b"abc"
    assert core.audio_copy(BytesIO(b"d").read, copied.write, left) == 0
    assert copied.getvalue() == b"abcd"
    assert core.audio_job_files("job-good", "join", 2, {}, {"join": "mp3"}, 3) == (["0", "1"], "result.mp3")
    assert core.audio_job_files("job-good", "probe", 1, {}, {"probe": None}, 3) == (["0"], None)


def test_transcode_paths_and_codecs(golden):
    sources = [PureWindowsPath("in/file 1.mp3"), PureWindowsPath("in/file 2.mp3")]
    dest = PureWindowsPath("tmp/target.mp3")
    plan = golden(core.audio_command, "ffmpeg", "concat", sources, dest, (None, None), 1, {}, {})
    assert plan[2] == dest.with_suffix(".txt")
    golden(core.audio_command, "ffmpeg", "probe", sources[:1], None, (None, None), 1, {}, {})
    golden(core.audio_command, "ffmpeg", "speech-wav", sources[:1], dest, (None, None), 1.5, {},
         {"wav": ("pcm_s16le", "audio/wav")})


def test_timed_dubbing_keeps_original_time_and_clean_text_downloads(golden):
    cues = [(100, 4600, "фраза"), (5000, 10000, "ещё"), (11000, 11600, "конец")]
    original = [(0, 4600, "line"), (4900, 10100, "again"), (11000, 11600, "end")]
    assert golden(core.dub_settings, "samples", "mix", .25)
    plan = golden(core.dub_plan, cues, original, "samples")
    assert plan[0][-2:] == (4.5, 4900) and plan[-1][-2:] == (None, None)
    marked, downloads = golden(core.dub_captions, cues, original)
    assert "Синтез речи" in marked and "Синтез речи" not in downloads[0][1].decode()
