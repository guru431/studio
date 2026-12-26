"""A sequence is one video row. The gateway still receives short, independently cancellable requests."""
from io import BytesIO
import shutil
import subprocess

from PIL import Image
import pytest

import audio
from conftest import add_gateway
import db
from fakes import MP4, PNG_REAL
from historical_schema import install_schema
import state
from test_videos import create_video, item, poll


def test_step_118_accepts_previous_single_video_writer(migration_db):
    conn = migration_db
    install_schema(conn, 117)
    conn.execute("INSERT INTO users(id,login,name,pw_hash,created) VALUES(1,'owner','Owner','test',1)")
    old = ("INSERT INTO videos(id,user_id,connection_id,gateway_id,source_media_id,prompt,prompt_source,"
           "seconds,quality,smooth,seed,state,progress,detail,created,chain,model)"
           " VALUES(?,1,1,NULL,'src','prompt','given',5,'standard',1,21,'queued',0,'',10,'[]','wan')")
    conn.execute(old, ("before",))
    db.migrate(conn)
    conn.execute(old, ("after",))
    assert [tuple(row) for row in conn.execute("SELECT id,seconds,sequence_seconds,assembled_seconds FROM videos ORDER BY id")] == [
        ("after", 5, None, 0), ("before", 5, None, 0)]


def test_repeat_active_sequence_uses_requested_duration(studio):
    add_gateway(studio)
    first = create_video(studio, sequence_seconds=12).json()["id"]
    repeated = studio.c.post(f"/api/videos/{first}/repeat", json={})
    assert repeated.status_code == 201
    assert [r[0] for r in state.DB.execute("SELECT sequence_seconds FROM videos")] == [12, 12]


@pytest.mark.parametrize("outcome", ["done", "cancel", "failed", "conversion"])
def test_continue_from_last_frame_and_preserve_playable_prefix(studio, monkeypatch, outcome):
    add_gateway(studio)

    async def operate(operation, sources, target):
        if operation == "concat_video":
            if outcome == "conversion":
                raise audio.AudioError()
            target.write_bytes(b"".join(s.read_bytes() for s in sources))
        else:
            assert operation == "last_frame" and sources[0].read_bytes() == MP4
            target.write_bytes(PNG_REAL)

    monkeypatch.setattr(audio, "_operate", operate)
    assert create_video(studio, sequence_seconds=601).status_code == 422
    response = create_video(studio, sequence_seconds=12, prompt="Pan")
    assert response.status_code == 201
    vid = response.json()["id"]
    assert item(studio, vid)["seconds"] == 12
    studio.gw.video_status = "completed"
    poll(studio)
    assert item(studio, vid)["assembled_seconds"] == 5
    assert len(studio.gw.video_forms) == 2 and studio.gw.video_forms[1][1] == PNG_REAL
    if outcome == "cancel":
        assert studio.c.post(f"/api/videos/{vid}/cancel").status_code == 200
    elif outcome == "failed":
        studio.gw.video_status = "failed"
        poll(studio)
    else:
        poll(studio)
        if outcome == "done":
            poll(studio)
            assert [v[0]["seconds"] for v in studio.gw.video_forms] == ["5", "5", "2"]
    record = item(studio, vid)
    assert record["state"] == "done" and record["seconds"] == (12 if outcome == "done" else 5)
    if outcome != "done":
        assert record["detail"] == "Сохранена готовая часть ролика"
    body = studio.c.get("/api/media/" + record["media_id"]).content
    assert body == MP4*(3 if outcome == "done" else 1)
    assert state.DB.execute("SELECT count(*) FROM videos").fetchone()[0] == 1
    assert state.DB.execute("SELECT count(*) FROM media").fetchone()[0] == 2
    assert not studio.gw.videos


@pytest.mark.integration
def test_actual_frame_and_concat(tmp_path):
    import asyncio

    binary = shutil.which("ffmpeg")
    if not binary:
        pytest.skip("FFmpeg unavailable")
    source = tmp_path / "source.mp4"
    out = tmp_path / "out.mp4"
    image = tmp_path / "frame.png"
    subprocess.run([binary, "-f", "lavfi", "-i", "testsrc2=s=160x90:r=20:d=1.5", "-c:v", "libx264", source],
                   capture_output=True, check=True, timeout=15)

    async def execute(argv):
        subprocess.run([binary, *argv[1:]], capture_output=True, check=True, timeout=15)

    asyncio.run(audio.transcode("last_frame", [source], image, runner=execute))
    with Image.open(BytesIO(image.read_bytes())) as frame:
        assert frame.size == (160, 90)
    asyncio.run(audio.transcode("concat_video", [source, source], out, runner=execute))
    assert out.stat().st_size > source.stat().st_size
