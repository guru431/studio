"""Timed voice-over uses existing internal connections, queue and result permissions."""
import asyncio
import shutil
import subprocess

import pytest

import audio
from conftest import add_gateway, make_user, signin
from test_speeches import voice
from test_transcripts import wait_tr
import state


@pytest.mark.parametrize("samples", [True, False])
def test_one_transcription_job_produces_a_video_and_both_caption_tracks(studio, fake_audio, monkeypatch, samples):
    import speech
    import translate_text

    add_gateway(studio)
    voice(studio, fake_audio)
    fake_audio.duration = 8.0
    heard = []

    async def recognize(*args, **kwargs):
        return [speech.Segment(0, 5, "a", "One"), speech.Segment(5, 8, "b", "Two")]

    async def translate(*args, **kwargs):
        assert kwargs["blocks"] and args[4] == "ru"
        return "[1] Раз\n[2] Два"

    async def say(conn, model, text, ref, lang):
        assert lang == "ru" and text in ("Раз", "Два")
        heard.append(ref[1])
        return b"fixture", "audio/wav"

    async def operate(operation, sources, target=None, **options):
        if operation == "video_check":
            return
        assert operation == "dub" and len(sources) == 4
        audio.validate_dub(options, len(sources))
        assert "Синтез речи" in sources[1].read_text(encoding="utf-8")
        target.write_bytes(b"finished")

    monkeypatch.setattr(speech, "transcribe", recognize)
    monkeypatch.setattr(speech, "say", say)
    monkeypatch.setattr(translate_text, "chunk", translate)
    monkeypatch.setattr(audio, "_operate", operate)
    headers = {"content-type": "video/mp4", "x-studio-name": "clip.mp4", "x-studio-dub": "samples" if samples else "timed"}
    assert studio.c.post("/api/transcripts", headers=headers, content=bytes(256)).status_code == 422
    headers["x-studio-confirmed"] = "1"
    result = studio.c.post("/api/transcripts", headers=headers, content=bytes(256))
    assert result.status_code == 202, result.text
    item = wait_tr(studio, result.json()["id"], {"done", "error"})
    assert item["state"] == "done", item["detail"]
    assert [f["name"] for f in item["files"]] == ["voiceover.mp4", "ru.srt", "original.srt"]
    bodies = [studio.c.get("/api/media/"+f["id"]).content for f in item["files"]]
    assert bodies[0] == b"finished" and "Раз" in bodies[1].decode() and b"One" in bodies[2]
    assert (heard[0] == "One") == samples and heard[1] == "текст образца"
    assert state.DB.execute("SELECT COUNT(*) FROM voices").fetchone()[0] == 1
    make_user(studio, "other")
    signin(studio, "other")
    assert studio.c.get("/api/media/"+item["files"][0]["id"]).status_code == 404


@pytest.mark.integration
def test_ffmpeg_aligns_a_silent_fixture_and_burns_srt(tmp_path):
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("FFmpeg unavailable")
    video, subs, sound, output = (tmp_path / name for name in ("in.mp4", "in.srt", "test.wav", "out.mp4"))

    def run(*cmd):
        result = subprocess.run([ffmpeg, *cmd], capture_output=True, timeout=15)
        assert not result.returncode, result.stderr[-1200:]
        return result.stderr

    run("-f", "lavfi", "-i", "testsrc2=s=160x90:r=20:d=2", "-f", "lavfi", "-i", "anullsrc=d=2", video)
    run("-f", "lavfi", "-i", "anullsrc=d=1", sound)
    subs.write_text("1\n00:00:00,000 --> 00:00:01,000\nTest\n", encoding="utf-8")
    fields = dict(duration=2000, cues=[[0, 900, 1.25], [1300, 2300, 1]], mix="mix", volume=0.25)

    async def execute(argv):
        run(*argv[1:])

    asyncio.run(audio.transcode("dub", [video, subs, sound, sound], output, runner=execute, **fields))
    info = run("-i", output, "-f", "null", "-")
    assert b"Synthetic voice" in info and b"(rus)" in info and b"Duration: 00:00:02.3" in info


def test_vot_rejects_silence_and_short_tracks_and_uses_verified_cli(tmp_path, monkeypatch):
    import wave
    import media_options
    import media_worker
    import video_dub

    wav = tmp_path / "input.wav"
    with wave.open(str(wav), "wb") as stream:
        stream.setparams((1, 2, 24000, 0, "NONE", ""))
        stream.writeframes(bytes(48000))
    assert not video_dub.audible(wav, 1)
    assert not video_dub.audible(wav, 10)
    tools = tmp_path / "tools"
    runner = tools / "yt-dlp" / media_worker.YTDLP
    runner.parent.mkdir(parents=True)
    runner.touch()
    monkeypatch.setattr(media_worker, "TOOLS", tools)
    opts = media_options.Download(urls=["https://example.test/clip"], translate=True, recorded_only=True,
                                  translation_mode="dual_track").model_dump()
    _, env = media_worker.download_plan(tmp_path, opts, "http://127.0.0.1:8000")
    assert env["VOT_BIN"] == str(tmp_path / "run/vot-verified")
    assert "NODE_TLS_REJECT_UNAUTHORIZED=1" in (tmp_path / "run/vot-verified").read_text()
    assert "!is_live" in (tmp_path / "yt-dlp").read_text()
