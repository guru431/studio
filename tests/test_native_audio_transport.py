"""Пакеты распознавания, синтеза и озвучки по репликам."""
from types import SimpleNamespace as Record


from speech import Segment
from studio_native import core


def test_recognition_routes_retries_and_segment_parsing(golden):
    audio = ("clip.mp3", b"sample", "audio/mpeg")
    query = {"diarize": "true", "word_timestamps": "true"}
    for kind, s06, options in (("srvllm", False, {}), ("srvllm", False, {"format": "asr_lite"}),
                               ("openai", True, {}), ("openai", False, {"api_id": "test-diarize"})):
        conn = Record(kind=kind, s06=s06, base_url="https://asr.example.test")
        for dictation in (True, False):
            result = golden(core.asr_request, conn, "модель / 1?+~", options, "ru", dictation, query, audio, (12, 3, 5))
            path = result[0]
            for body in ({"segments": [{"text": " One ", "start": 2}], "text": "Ввод"}, {"text": False}, {}):
                golden(core.asr_result, body, path, dictation, Segment)
    golden(core.asr_text_segments, "Speaker 1: Hello\n世界", False, Segment)
    golden(core.asr_text_segments, "1\n00:00:00,010 --> 00:01:00,000\nFirst", True, Segment)


def test_tts_and_audio_worker_boundaries(golden):
    for kind, option, voice in (("srvllm", {"route": "/tts"}, (b"audio", "line")),
                                ("openai", {"format": "named_wav"}, "voice"), ("openai", {}, "voice")):
        conn = Record(kind=kind, base_url="https://speech.example.test")
        golden(core.tts_request, conn, "model", option, "текст", voice, "Russian", (100, 10))
    for windows in (True, False):
        assert "PRIVATE" not in golden(core.audio_environment, {"PRIVATE": "skip"}, windows)
    for count, sizes in ((0, []), (1, [12]), (2, [1, 11]), (2, [1, 12]), (3, [0, 0, 0])):
        golden(core.audio_sources, count, sizes, 2, 12)
    for formats in ([], [None], [("x", 1), ("x", 1)], [("x", 1), ("y", 1)]):
        golden(core.audio_compatible, formats)


def test_dubbing_selection_prompts_and_timings(golden):
    for headers in ({}, {"x-studio-dub": "timed"}, {"x-studio-dub": "vot", "x-studio-confirmed": "1"},
                    {"x-studio-dub": "samples", "x-studio-confirmed": "1", "x-studio-volume": "bad"}):
        for mcp in (True, False):
            golden(core.dub_upload, headers, mcp)
    for duration in (0.5125, 1.5035, 315.9):
        for vot in (False, True):
            golden(core.dub_parameters, duration, {"mix": "mix", "volume": .33}, vot, [[1, 2, 1]])
    for texts in ({}, {"dub_shorten_system": "Сократи"}, {"dub_shorten_task": "Кратко"}):
        for text in ("", "Текст", "В настоящее время одна реплика занимает слишком много места."):
            golden(core.dub_translation, text, 500, 60, lambda key, **kw: texts.get(key, ""))
