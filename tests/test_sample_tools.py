"""Temporary samples: fixed graph, internal allowlist, consent and output validation."""
import base64
from io import BytesIO
import json
import wave

import httpx
from PIL import Image
import pytest

import sample_tools
import state
from test_studio_tools import run, signin_as
import upstream


def sound():
    out = BytesIO()
    with wave.open(out, "wb") as stream:
        stream.setparams((1, 2, 24000, 0, "NONE", ""))
        stream.writeframes(bytes(48000))
    return out.getvalue()


def picture(color):
    data = BytesIO()
    Image.new("RGB", (32, 32), color).save(data, format="PNG")
    return data.getvalue()


def test_voice_sample_is_explicit_local_and_not_added_to_voices(studio, monkeypatch):
    signin_as(studio)
    wav = sound()
    files = ("source.wav", wav), ("input.txt", b"Example")
    calls = []

    def serve(request):
        assert request.url.path == "/v1/audio/speech/clone"
        assert request.headers["authorization"] == "Bearer test-key"
        body = json.loads(request.content)
        entry, = body["items"]
        assert base64.b64decode(entry["ref_audio"]) == wav
        assert entry["text"] == "Example" and body["mode"] == "xvec"
        calls.append(entry["language"])
        return httpx.Response(200, json={"items": [{"audio": base64.b64encode(wav).decode()}]})

    monkeypatch.setattr(state, "HTTP", httpx.AsyncClient(transport=httpx.MockTransport(serve)))
    monkeypatch.setenv("STUDIO_SAMPLE_TTS_URL", "https://10.77.1.23")
    monkeypatch.setenv("STUDIO_SAMPLE_TTS_TOKEN", "test-key")
    assert run(studio, "voice-sample", *files, confirmed=True).status_code == 403
    monkeypatch.setattr(upstream, "allowlist", lambda: {"10.77.1.23:443", "8.8.8.8:443"})
    monkeypatch.setenv("STUDIO_SAMPLE_TTS_URL", "https://8.8.8.8")
    assert run(studio, "voice-sample", *files, confirmed=True).status_code == 403
    monkeypatch.setenv("STUDIO_SAMPLE_TTS_URL", "https://10.77.1.23")
    assert run(studio, "voice-sample", *files).status_code == 422
    assert run(studio, "voice-sample", *files, confirmed=True, voice_language="xx").status_code == 422
    assert calls == []
    for lang in sorted(sample_tools.LANGUAGES):
        response = run(studio, "voice-sample", *files, voice_language=lang, confirmed=True)
        assert response.content == wav
    assert len(set(calls)) == 11
    assert not state.DB.execute("SELECT id FROM voices").fetchall()


@pytest.mark.parametrize("restore", ["codeformer", "gfpgan", "gpen", "none"])
def test_face_restoration_uses_fixed_graph_and_checks_result_prefix(studio, monkeypatch, restore):
    import re
    signin_as(studio)
    monkeypatch.setenv("STUDIO_REACTOR_URL", "https://10.77.1.24")
    monkeypatch.setattr(upstream, "allowlist", lambda: {"10.77.1.24:443"})
    uploaded = []
    output = picture("green")
    prefix = ""
    foreign = False

    def serve(request):
        nonlocal prefix
        if request.url.path == "/upload/image":
            name = re.search(rb'filename="([^"]+)"', request.content)[1].decode()
            assert name.startswith("studio-") and "personal" not in name
            uploaded.append(name)
            return httpx.Response(200, json={"name": name})
        if request.url.path == "/prompt":
            workflow = json.loads(request.content)["prompt"]
            assert workflow["2"]["inputs"]["image"] == uploaded[-2]
            assert workflow["1"]["inputs"]["image"] == uploaded[-1]
            args = workflow["3"]["inputs"]
            assert args["face_restore_model"] == sample_tools.RESTORATION[restore]
            assert args["input_faces_index"] == "0,2" and args["source_faces_index"] == "1"
            prefix = workflow["4"]["inputs"]["filename_prefix"]
            return httpx.Response(200, json={"prompt_id": "job"})
        if request.url.path == "/history/job":
            file = "unrelated.png" if foreign else prefix + "_00001_.png"
            return httpx.Response(200, json={"job": {"outputs": {"4": {"images": [{"type": "output", "filename": file}]}}}})
        assert not foreign and request.url.path == "/view"
        return httpx.Response(200, content=output)

    monkeypatch.setattr(state, "HTTP", httpx.AsyncClient(transport=httpx.MockTransport(serve)))
    files = ("personal.png", picture("red")), ("other.png", picture("blue"))
    options = dict(confirmed=True, restore=restore, face_index=1, target_indices="0, 2")
    assert run(studio, "face-service", *files, **dict(options, restore="unknown")).status_code == 422
    assert not uploaded
    result = run(studio, "face-service", *files, **options)
    assert result.content == output
    foreign = True
    assert run(studio, "face-service", *files, **options).status_code == 422
