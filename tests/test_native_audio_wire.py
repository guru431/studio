"""Контракт с аудиоворкером, API временных образцов и запреты дубляжа."""
from io import BytesIO
from pathlib import PurePosixPath
from types import SimpleNamespace

import pytest

from studio_native import core


def test_audio_worker_validates_message_before_assembling_paths_and_argv(golden):
    types = golden(core.audio_operations, {"mp3": (), "wav": ()})
    root = PurePosixPath("temp")
    message = core.audio_packet("job-a1", "join", 2, {})
    assert message == b'["job-a1", "join", 2, {}]\n'
    assert message.endswith(b"\n")
    folder, op, parts, target, options = golden(core.audio_job_plan, root, message, types, 10)
    assert (folder, op, parts, target, options) == (
        root / "job-a1", "join", [folder / "0", folder / "1"], folder / "result.mp3", {})
    assert core.audio_sandbox("python", root / "sandbox.py", folder, "ffmpeg", ["ignore", "-nostdin"]) == [
        "python", "temp/sandbox.py", "temp/job-a1", "--audio", "ffmpeg", "-nostdin"]
    for invalid in (["../job-x", "join", 1, {}], ["job-x", "compress", 2, {}], ["job-x", "cut", 1, {}]):
        packet = core.audio_packet(*invalid)
        with pytest.raises(ValueError):
            core.audio_job_plan(root, packet, types, 10)
    data = b"ID3" + bytes(7) + bytes.fromhex("fffb90c0")
    assert core.audio_mp3_format(BytesIO(data)) == (3, 1, 0, True)


def test_temporary_sample_service_authorization_identity_and_result(golden):
    for value in (False, None, 1, "true"):
        assert core.sample_target("voice-sample", {"confirmed": value}) is None
    with pytest.raises(ValueError):
        core.sample_service("speech", {"STUDIO_SAMPLE_TTS_URL": "http://example.test"})
    with pytest.raises(ValueError):
        core.sample_voice_response({"items": [{}, {}]})
    assert core.sample_target("voice-sample", {"confirmed": True}) == "speech"
    base, options = golden(core.sample_service, "speech", {"STUDIO_SAMPLE_TTS_URL": "https://example.test/",
                                                      "STUDIO_SAMPLE_TTS_TOKEN": " fixture "})
    assert base == "https://example.test" and options["auth"] == "Bearer fixture"
    payload = golden(core.sample_voice_payload, {"text": "фраза"}, b"audio")
    data = core.sample_voice_response({"items": [{"audio": payload["items"][0]["ref_audio"]}]})
    assert data == b'audio'
    assert data == b"audio"
    golden(core.sample_face_request, "id.png", b"png")
    assert not golden(core.sample_face_saved, {"name": "id.png", "subfolder": "private"}, "id.png")
    image = SimpleNamespace(size=(100, 100), getbbox=lambda: (1, 2, 3, 4))
    assert golden(core.sample_image_changed, image, image, lambda *_: image)
    assert not golden(core.sample_image_changed, image, SimpleNamespace(size=(99, 99)), None)


def test_asr_release_and_dubbing_observe_source_and_locks(golden):
    conn = SimpleNamespace(kind="srvllm", proxied=True, id=1, base_url="https://example.test")
    assert golden(core.dub_target_matches, conn, "model", (1, "model", conn.base_url))
    assert not golden(core.dub_target_matches, conn, "changed", (1, "model", conn.base_url))
    assert golden(core.dub_locked, {"transcribe"}, False)
    assert not golden(core.dub_locked, {"media"}, False)
    assert golden(core.dub_locked, {"media"}, True)
    assert not golden(core.asr_release, conn, "model", lambda *_: {"format": "asr_lite"}, True)
    assert golden(core.asr_release, conn, "model", lambda *_: {}, False)
    assert not golden(core.speech_audio_valid, b"{}", {"content-type": "application/json"})
    for kind in ("busy", "card", "timeout"):
        golden(core.dictation_error, kind, 120)
    error = ValueError("short")
    error.status = 415
    assert golden(core.audio_input_error, error)[1]["code"] == "format"
