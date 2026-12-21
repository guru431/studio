import asyncio
import io
import json
import os
import shutil
import subprocess
import threading
import time
import zipfile
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

import media_broker
import media_library
import media_options
import media_progress
import media_spool
import media_workbench
import media_worker
import security
from conftest import add_gateway, erase_history, make_user, signin
from http_checks import wait_http_state
from test_chat import new_chat
from test_chat_projects import project

BASE = "/api/media-workbench"


@pytest.mark.integration
@pytest.mark.parametrize("audio", [False, True])
def test_track_commands_accept_silent_and_narrated_video(tmp_path, audio):
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("FFmpeg required")
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    (tmp_path / "output").mkdir()
    tone = ["-f", "lavfi", "-i", "sine=duration=1"]
    subprocess.run([ffmpeg, "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=160x90:d=1",
                    *(tone if audio else []), "-c:v", "libx264", "-threads", "1", str(inputs / "0-video.mp4")],
                   check=True, timeout=10)
    for op in ["clip", "add", "replace"] + (["mix"] if audio else []):
        if op == "add":
            subprocess.run([ffmpeg, "-v", "error", *tone, str(inputs / "1-sound.wav")], check=True, timeout=10)
        [cmd], _ = media_worker.track_plan(tmp_path, {"operation": op, "track_speed": 1.2}, ffmpeg)
        subprocess.run(cmd, check=True, capture_output=True, timeout=10)
        verify = subprocess.run([ffmpeg, "-hide_banner", "-i", cmd[-1], "-map", "0", "-f", "null", "-"],
                                capture_output=True, check=True, timeout=10)
        streams = verify.stderr.partition(b"Stream mapping:")[0]
        assert streams.count(b"Video:") == 1
        assert streams.count(b"Audio:") == (int(audio) if op == "clip" else 1 + (op == "add" and audio))



@pytest.mark.integration
def test_real_split_download_reports_both_streams_and_ffmpeg_time(tmp_path):
    if not shutil.which("yt-dlp") or not shutil.which("ffmpeg"):
        pytest.skip("local media tools not installed")
    for spec, filename in [("color=black:s=128x72", "video.mp4"), ("sine=frequency=440", "audio.m4a")]:
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", spec, "-t", "2", filename],
                       check=True, timeout=10, cwd=tmp_path)
    class Source(SimpleHTTPRequestHandler):
        busy = True

        def do_GET(self):
            if Source.busy:
                Source.busy = False
                self.send_error(503)
            else:
                super().do_GET()

    http = ThreadingHTTPServer(("127.0.0.1", 0), partial(Source, directory=tmp_path))
    server = threading.Thread(target=http.serve_forever)
    server.start()
    try:
        base = f"http://127.0.0.1:{http.server_port}/"
        info = {"id": "test", "title": "Sample", "duration": 2, "extractor": "generic", "extractor_key": "Generic",
                "webpage_url": base,
                "formats": [{"format_id": "v", "url": base + "video.mp4", "vcodec": "h264", "acodec": "none"},
                            {"format_id": "a", "url": base + "audio.m4a", "vcodec": "none", "acodec": "aac"}]}
        (tmp_path / "source.json").write_text(json.dumps(info), encoding="utf-8")
        command = ["yt-dlp", "--ignore-config", "--proxy", "", "--http-chunk-size", "8M",
                   *media_progress.arguments(tmp_path),
                   "-f", "v+a", "-o", "merged.%(ext)s", "--load-info-json", "source.json"]
        run = subprocess.run(command, cwd=tmp_path, timeout=20, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        assert run.returncode == 0, run.stdout
        state = {}
        tracker = media_progress.Tracker(tmp_path / "unused", state)
        retried = False
        for line in run.stdout.decode(errors="replace").splitlines():
            tracker.accept(line, 0, 1)
            retried |= bool(state.get("retry"))
            if line.startswith(media_progress.STEP) and "finished" in line:
                assert tracker.current["video"] == 100
            if line.startswith(media_progress.DONE):
                assert tracker.rows[-1]["audio"] == 100
        assert retried and "retry" not in state, run.stdout
        assert state["transfers"] == [{"name": "Sample", "audio": 100, "video": 100, "merge": 100}], run.stdout
        assert "out_time_us=" in (tmp_path / ".merge-progress").read_text(), run.stdout
        assert list(tracker.finished.values()) == [(0, "generic test")]
        archive = tmp_path / "archive.txt"
        archive.write_text("generic test\n", encoding="utf-8")
        skipped = subprocess.run([*command, "--download-archive", str(archive), "-o", "again.%(ext)s"],
                                 cwd=tmp_path, timeout=20, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        assert skipped.returncode == 0 and b"recorded in the archive" in skipped.stdout, skipped.stdout
        assert not list(tmp_path.glob("again.*"))
    finally:
        http.shutdown()
        http.server_close()
        server.join()


def test_spool_failed_write_preserves_the_previous_snapshot(tmp_path):
    status = tmp_path / "status.json"
    media_spool.write(status, {"state": "queued"})
    with pytest.raises(TypeError):
        media_spool.write(status, {"state": object()})
    assert media_spool.read(status) == {"state": "queued"}
    assert list(tmp_path.iterdir()) == [status]


def test_playlist_tracks_are_independent_and_merge_uses_ffmpeg_time(tmp_path):
    status = {}
    tracker = media_progress.Tracker(tmp_path, status)
    for line in ['studio:begin 80 140 "First"', 'studio:step h264 none finished 100%',
                 'studio:step none aac downloading 35.5%', '[download] Got error: Read timed out. Retrying (6/10)...']:
        tracker.accept(line, 0, 1)
    assert status["retry"] == [6, 10]
    assert tracker.rows == [{"name": "First", "video": 100, "audio": 35.5, "merge": 0}]
    tracker.accept("studio:step none aac finished 100%", 0, 1)
    (tmp_path / ".merge-progress").write_text("out_time_us=20000000\nprogress=continue\n")
    tracker.merging(0, 1)
    assert tracker.current["merge"] == 25 and "retry" not in status
    tracker.accept('studio:done "First.mp4"', 0, 1)
    tracker.accept('studio:done "First.mp4"\t"Youtube"\t"other-id"', 0, 1)
    assert tracker.finished[Path("First.mp4")] is None
    tracker.accept('studio:begin 100 - "Second"', 0, 1)
    tracker.accept('studio:step h264 aac downloading 62.3%', 0, 1)
    assert tracker.rows == [{"name": "First", "video": 100, "audio": 100, "merge": 100},
                            {"name": "Second", "file": 62.3}]
    assert status["progress"] == 62.3
    tracker.accept("  [##........] 20%  clip.mov", 0, 1)
    assert tracker.rows[-1] == {"name": "clip.mov", "file": 20}


def test_media_worker_publishes_failure_for_an_invalid_job(tmp_path, monkeypatch):
    opened = []

    async def proxy(path):
        opened.append(path)

    monkeypatch.setattr(media_worker, "proxy_socket", proxy)
    media_spool.write(tmp_path / "job.json", {})
    asyncio.run(media_worker.Job(tmp_path).process())
    assert not opened
    status = media_spool.status(tmp_path)
    assert (status["state"], status["reason"]) == ("failed", "worker")
    assert status["finished"] > 0


def test_youtube_login_required_is_reported_for_new_and_existing_jobs(worker, monkeypatch):
    path = worker / ("d" * 32)
    path.mkdir()
    data = {"owner": 42, "kind": "download", "created": 10, "download": {}}
    media_spool.write(path / "job.json", data)

    async def close():
        pass

    async def proxy(_):
        return SimpleNamespace(sockets=[SimpleNamespace(getsockname=lambda: ("127.0.0.1", 1))],
                               close=lambda: None, wait_closed=close)

    async def run(job, command, env, stream, index, total):
        job.output("ERROR: [youtube] abc: Sign in to confirm you’re not a bot.".encode(), stream, index, total)
        return 1, ""

    monkeypatch.setattr(media_worker, "proxy_socket", proxy)
    monkeypatch.setattr(media_worker, "download_plan", lambda *_, **kwargs: ([["tool"]], {}))
    monkeypatch.setattr(media_worker.Job, "run", run)
    asyncio.run(media_worker.Job(path).process())
    status = media_spool.status(path)
    assert (status["state"], status["reason"], status["file_count"]) == ("failed", "youtube_login", 0)
    media_spool.write(path / "status.json", {**status, "reason": "empty"})
    assert media_workbench.describe(path, data, details=True)["reason"] == "youtube_login"


def test_automatic_download_checks_that_formats_are_downloadable(tmp_path, monkeypatch):
    tools = tmp_path / "tools"
    runner = tools / "yt-dlp" / media_worker.YTDLP
    runner.parent.mkdir(parents=True)
    runner.touch()
    monkeypatch.setattr(media_worker, "TOOLS", tools)
    options = media_options.Download(urls=["https://example.com/playlist"]).model_dump()
    media_worker.download_plan(tmp_path, options, "http://127.0.0.1:8000")
    assert "--check-formats" in (tmp_path / "yt-dlp").read_text(encoding="utf-8")


@pytest.fixture
def worker(tmp_path, monkeypatch):
    # Fake the worker handshake only. The API runs its real upload, ownership and streaming code.
    monkeypatch.setenv("STUDIO_MEDIA_WORKBENCH", str(tmp_path))
    monkeypatch.setattr(media_workbench.shutil, "disk_usage",
                        lambda _: type("Disk", (), {"free": 10 * media_spool.UPLOAD_MAX})())
    media_spool.write(tmp_path / "worker.json", {"ready": True, "seen": time.time(), "versions": {"ffmpeg": "test"}})
    return tmp_path


@pytest.mark.integration
def test_continue_download_skips_published_playlist_items_across_multiple_attempts(studio, worker, monkeypatch):
    uid = make_user(studio, "owner")
    make_user(studio, "other")
    signin(studio, "owner")
    client = studio.c
    jobs = BASE + "/jobs"
    opts = {"urls": ["https://example.com/playlist", "https://example.org/other"], "playlist_start": 2,
            "proxy": "custom", "proxy_url": "http://user:password@proxy.example.net:8080"}
    first = client.post(jobs, json={"kind": "download", "destination": "Lectures", "download": opts}).json()["id"]
    assert client.post(f"{jobs}/{first}/start").json()["state"] == "queued"
    tools = worker / "tools"
    runner = tools / "yt-dlp" / media_worker.YTDLP
    runner.parent.mkdir(parents=True)
    runner.touch()
    monkeypatch.setattr(media_worker, "TOOLS", tools)

    async def close():
        pass

    async def proxy(_):
        return SimpleNamespace(sockets=[SimpleNamespace(getsockname=lambda: ("127.0.0.1", 1))],
                               close=lambda: None, wait_closed=close)

    script = iter([
        (0, [], ["2", "4"], 1), (1, [], [], 1),
        (0, ["youtube 4"], ["2", "3"], 0), (1, [], [], 1),
        (0, ["youtube 2", "youtube 3", "youtube 4"], [], 0), (1, [], ["4"], 0),
    ])

    async def run(job, command, env, stream, index, total):
        expected_index, expected_archive, results, code = next(script)
        archive = env.get("STUDIO_DOWNLOAD_ARCHIVE")
        assert index == expected_index
        assert (Path(archive).read_text(encoding="utf-8").splitlines() if archive else []) == expected_archive
        for item in results:
            file = job.data / "output" / f"{index}-{item}.mp4"
            file.write_bytes(item.encode())
            line = media_progress.DONE + "\t".join(map(json.dumps, (str(file), "Youtube", item)))
            job.output(line.encode(), stream, index, total)
        if code:
            (job.data / "output" / "unmerged.mp4").write_bytes(b"not published")
        return code, ""

    monkeypatch.setattr(media_worker, "proxy_socket", proxy)
    monkeypatch.setattr(media_worker.Job, "run", run)
    asyncio.run(media_worker.Job(worker / first).process())
    first_status = client.get(f"{jobs}/{first}").json()
    assert first_status["state"] == "failed" and first_status["files"] == ["0-2.mp4", "0-4.mp4"]
    assert first_status["resume"] == {"cookies": False, "untracked_files": False}
    signin(studio, "other")
    assert client.post(f"{jobs}/{first}/resume", json={}).status_code == 404
    signin(studio, "owner")

    retry = client.post(f"{jobs}/{first}/resume", json={"direct": True}).json()
    second = retry["id"]
    assert retry["state"] == "queued" and second != first
    assert client.post(f"{jobs}/{first}/resume", json={}).json()["id"] == second
    assert client.get(f"{jobs}/{first}").json()["resume"]["job_id"] == second
    second_job = media_spool.read(worker / second / "job.json")
    assert second_job["download"]["playlist_start"] == 2 and second_job["download"]["proxy"] == "direct"
    assert "proxy_sealed" not in second_job and second_job["destination"] == "Lectures"
    # A user can remove an asset while the continuation is in the queue.
    folder = next(key for key, entry in media_library.read(worker, uid).items() if entry["path"] == "Lectures")
    media_library.change(worker, uid, "delete", [first_status["assets"][0]], parent=folder)
    asyncio.run(media_worker.Job(worker / second).process())
    assert client.get(f"{jobs}/{second}").json()["files"] == ["0-2.mp4", "0-3.mp4"]

    third = client.post(f"{jobs}/{second}/resume", json={}).json()["id"]
    asyncio.run(media_worker.Job(worker / third).process())
    assert client.get(f"{jobs}/{third}").json()["state"] == "done"
    assert client.post(f"{jobs}/{third}/resume", json={}).status_code == 409
    assert client.get(f"{jobs}/{first}/result?file=1").content == b"4"
    assert {row["path"] for row in media_library.read(worker, uid).values() if row["size"] is not None} == {
        "Lectures/0-2.mp4", "Lectures/0-3.mp4", "Lectures/0-4.mp4", "Lectures/1-4.mp4"}


def test_continue_older_download_reuses_options_and_requests_fresh_cookies(studio, worker):
    uid = make_user(studio, "owner")
    signin(studio, "owner")
    client = studio.c
    jobs = BASE + "/jobs"
    opts = {"urls": ["https://example.com/playlist"], "cookies": True, "proxy": "direct"}
    first = client.post(jobs, json={"kind": "download", "download": opts}).json()["id"]
    original = worker / first
    output = original / "output"
    output.mkdir()
    (output / "old.mp4").write_bytes(b"old")
    media_library.publish(original, media_spool.read(original / "job.json"), ["old.mp4"])
    media_spool.write(original / "files.json", ["old.mp4"])
    media_spool.write(original / "status.json", {"state": "failed"})
    assert client.get(f"{jobs}/{first}").json()["resume"] == {"cookies": True, "untracked_files": True}

    pending = media_workbench.continuation(original)
    pending.mkdir()
    assert client.post(f"{jobs}/{first}/resume", json={}).status_code == 409
    pending.rmdir()
    next_job = client.post(f"{jobs}/{first}/resume", json={}).json()
    second = next_job["id"]
    assert next_job["state"] == "uploading" and media_spool.read(worker / second / "job.json")["owner"] == uid
    assert client.post(f"{jobs}/{first}/resume", json={}).status_code == 409
    assert client.post(f"{jobs}/{second}/start").status_code == 422
    assert client.put(f"{jobs}/{second}/input", content=b"new cookies").status_code == 204
    assert client.post(f"{jobs}/{second}/start").json()["state"] == "queued"
    assert client.get(f"{jobs}/{first}/result?file=0").content == b"old"


def test_queue_accepts_same_destination_and_stops_only_selected_job(studio, worker, monkeypatch):
    make_user(studio, "owner")
    signin(studio, "owner")
    jobs = BASE + "/jobs"
    body = {"kind": "download", "destination": "Clips", "download": {"urls": ["https://example.com/v"]}}
    c = studio.c
    first = c.post(jobs, json=body).json()["id"]
    assert c.post(f"{jobs}/{first}/start").status_code == 200
    media_spool.write(worker / first / "status.json", {"state": "running"})
    second = c.post(jobs, json=body).json()["id"]
    assert c.post(f"{jobs}/{second}/start").json()["state"] == "queued"
    closed = []
    monkeypatch.setattr(media_workbench, "BROKER", SimpleNamespace(cancel=closed.append))
    assert c.delete(f"{jobs}/{first}").status_code == 204
    assert closed == [first] and (worker / first / "cancel").exists()
    assert c.get(f"{jobs}/{first}").json()["state"] == "stopping"
    assert c.get(f"{jobs}/{second}").json()["state"] == "queued"
    assert not (worker / second / "cancel").exists()


def test_service_without_credentials_is_refused_before_connecting():
    request = [b"GET /studio-asr/0/speech/limits HTTP/1.1", b"", b""]
    with pytest.raises(ValueError, match="credential"):
        asyncio.run(media_broker.service_request(request, {"asr": "https://example.org"}, None, None))


@pytest.mark.integration
def test_worker_cancel_closes_the_download_group_even_if_the_shell_exits(tmp_path, monkeypatch):
    sent = []

    async def exercise():
        reader = asyncio.StreamReader()
        proc = SimpleNamespace(pid=73, returncode=None, stdout=reader)

        async def exited():
            return proc.returncode

        async def launch(*args, **kwargs):
            assert kwargs["start_new_session"]
            (tmp_path / "cancel").touch()
            return proc

        def terminate(pid, sig):
            sent.append((pid, sig))
            proc.returncode = -sig
            if sig == 9:
                reader.feed_eof()

        proc.wait = exited
        monkeypatch.setattr(media_worker.asyncio, "create_subprocess_exec", launch)
        monkeypatch.setattr(media_worker, "signal", SimpleNamespace(SIGTERM=15, SIGKILL=9))
        monkeypatch.setattr(media_worker.os, "killpg", terminate, raising=False)
        _, reason = await media_worker.Job(tmp_path).run(["tool"], {}, io.StringIO(), 0, 1)
        assert reason == "cancelled" and sent == [(73, 15), (73, 9)]

    asyncio.run(exercise())


@pytest.mark.integration
def test_media_worker_publishes_only_finished_items_on_stop(worker, monkeypatch):
    path = worker / ("d" * 32)
    path.mkdir()
    media_spool.write(path / "job.json", {"owner": 42, "kind": "download", "created": 10, "download": {}})
    monkeypatch.setattr(media_worker, "download_plan", lambda *_, **kwargs: ([["tool"]], {}))

    async def run(job, *args):
        complete = path / "output" / "first.mp4"
        complete.write_bytes(b"first")
        (path / "output" / "second.f123.mp4").write_bytes(b"unmerged")
        job.tracker.accept(media_progress.DONE + json.dumps(str(complete)), 0, 1)
        (path / "cancel").touch()
        return 1, "cancelled"

    monkeypatch.setattr(media_worker.Job, "run", run)
    asyncio.run(media_worker.Job(path).process())
    assert media_spool.status(path)["state"] == "cancelled"
    assert media_spool.read(path / "files.json") == ["first.mp4"]
    assert [row["path"] for row in media_library.read(worker, 42).values()] == ["first.mp4"]


@pytest.mark.integration
def test_library_is_shared_persistent_and_private_and_folder_moves_are_atomic(studio, worker):
    uid = make_user(studio, "owner")
    make_user(studio, "other")
    signin(studio, "owner")
    c = studio.c
    lib = BASE + "/library"
    folder = worker / ("a" * 32)
    job = {"owner": uid, "destination": "Video", "created": 10, "kind": "download"}
    names = ["Channel/List/one.mp4", "Channel/List/two.mp4"]
    for name in names:
        target = folder / "output" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(name.encode())
    media_spool.write(folder / "job.json", job)
    media_spool.write(folder / "status.json", {"state": "done"})
    media_spool.write(folder / "files.json", names)
    media_worker.reap(worker, startup=True)
    data = c.get(lib).json()
    assert data["limit"] == 50 * 1024 ** 3 and data["count"] == 2
    video, channel, playlist = data["folders"]
    assert playlist["path"] == "Video/Channel/List"
    ids = [row["id"] for row in c.get(lib, params={"parent": playlist["id"]}).json()["items"]]
    assert c.post(lib, json={"action": "move", "parent": playlist["id"], "ids": [channel["id"]]}).status_code == 409
    parent = c.post(lib, json={"action": "mkdir", "name": "Cut"}).json()["id"]
    assert c.post(lib, json={"action": "move", "parent": parent, "ids": ids}).status_code == 200
    assert c.get(lib, params={"parent": playlist["id"]}).json()["items"] == []
    with zipfile.ZipFile(io.BytesIO(c.get(lib + "/zip", params={"item": ids}).content)) as archive:
        assert archive.read("one.mp4") == names[0].encode()
        assert archive.read("two.mp4") == names[1].encode()
    with zipfile.ZipFile(io.BytesIO(c.get(lib + "/zip", params={"item": parent}).content)) as archive:
        assert archive.read("Cut/two.mp4") == names[1].encode()
    assert c.get(BASE + "/jobs/" + folder.name + "/result?file=0").content == names[0].encode()
    edit = {"kind": "edit", "edit": {"merge_files": True}, "sources": ids}
    ident = c.post(BASE + "/jobs", json=edit).json()["id"]
    assert c.post(BASE + "/jobs/" + ident + "/start").json()["state"] == "queued"
    media_worker.prepare_sources(worker / ident, media_spool.read(worker / ident / "job.json"))
    assert (worker / ident / "inputs/one.mp4").read_bytes() == names[0].encode()
    signin(studio, "other")
    assert c.get(lib).json()["items"] == []
    assert c.get(lib + "/" + ids[0]).status_code == 404
    assert c.post(lib, json={"action": "delete", "ids": ids}).status_code == 404
    assert c.post(BASE + "/jobs", json=edit).status_code == 404
    signin(studio, "owner")
    os.utime(folder / "status.json", (1, 1))
    media_worker.reap(worker)
    assert not folder.exists()
    assert c.get(lib + "/" + ids[0]).content == names[0].encode()
    assert c.post(lib, json={"action": "delete", "ids": [parent, video["id"]]}).status_code == 200
    assert c.get(lib).json()["count"] == 0
    assert c.get(lib + "/" + ids[0]).status_code == 404


def test_library_previews_stream_owner_files_and_keep_downloads_as_attachments(studio, worker):
    uid = make_user(studio, "viewer")
    make_user(studio, "other")
    signin(studio, "viewer")
    client = studio.c
    lib = BASE + "/library"
    contents = b"0123456789"
    for kind, names in (("download", ["Ролик.MP4", "page.html"]), ("edit", ["Звук.opus"])):
        path = worker / kind
        (path / "output").mkdir(parents=True)
        for name in names:
            (path / "output" / name).write_bytes(contents)
        media_library.publish(path, {"owner": uid, "kind": kind, "created": 10}, names)

    items = {item["name"]: item for item in client.get(lib).json()["items"]}
    for name, mime in (("Ролик.MP4", "video/mp4"), ("Звук.opus", "audio/ogg")):
        item = items[name]
        assert item["preview"] == mime
        url = f"{lib}/{item['id']}"
        preview = client.get(url, params={"preview": "true"}, headers={"Range": "bytes=3-5"})
        assert preview.status_code == 206 and preview.content == b"345"
        assert preview.headers["content-type"] == mime
        assert preview.headers["content-range"] == "bytes 3-5/10"
        assert preview.headers["content-disposition"].startswith("inline")
        assert preview.headers["cache-control"] == "private, no-store"
        assert preview.headers["x-content-type-options"] == "nosniff"
        download = client.get(url)
        assert download.headers["content-type"] == "application/octet-stream"
        assert download.headers["content-disposition"].startswith("attachment")
        assert download.content == contents

    page = items["page.html"]
    assert not page.get("preview")
    assert client.get(f"{lib}/{page['id']}", params={"preview": "true"}).status_code == 415
    signin(studio, "other")
    assert client.get(url, params={"preview": "true"}).status_code == 404
    client.cookies.clear()
    assert client.get(url, params={"preview": "true"}).status_code == 401


def test_library_folders_expand_to_distinct_editor_inputs(studio, worker, monkeypatch):
    uid = make_user(studio, "owner")
    make_user(studio, "other")
    signin(studio, "owner")
    client = studio.c
    lib = BASE + "/library"
    original = worker / ("a" * 32)
    names = ["Playlist/One/clip.mp4", "Playlist/One/clip.srt", "Playlist/Two/clip.mp4", "intro.mp4"]
    for name in names:
        target = original / "output" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(name.encode())
    media_library.publish(original, {"owner": uid, "kind": "download", "created": 10}, names)
    first, _, _, intro = media_spool.read(original / "assets.json")
    playlist = next(item["id"] for item in client.get(lib).json()["items"] if item["name"] == "Playlist")
    empty = client.post(lib, json={"action": "mkdir", "name": "Empty"}).json()["id"]
    assert client.get(lib, params={"source": [empty]}).status_code == 422
    response = client.get(lib, params={"source": [intro, playlist, first, empty]})
    assert response.status_code == 200
    items = response.json()["items"]
    assert [item["path"] for item in items] == [names[3], *names[:3]]
    with monkeypatch.context() as limited:
        limited.setattr(media_workbench, "SOURCE_MAX", 2)
        assert client.get(lib, params={"source": [playlist]}).status_code == 413

    job = client.post(BASE + "/jobs", json={"kind": "edit", "edit": {}, "sources": [row["id"] for row in items]})
    assert job.status_code == 201
    ident = job.json()["id"]
    assert client.post(f"{BASE}/jobs/{ident}/start").status_code == 200
    path = worker / ident
    media_worker.prepare_sources(path, media_spool.read(path / "job.json"))
    for name in names:
        assert (path / "inputs" / name).read_bytes() == name.encode()

    signin(studio, "other")
    assert client.get(lib, params={"source": [playlist]}).status_code == 404


def test_publishing_checks_combined_quota_and_preserves_previous_files(worker, monkeypatch):
    monkeypatch.setattr(media_spool, "LIBRARY_MAX", 8)
    job = {"owner": 42, "destination": "Media", "created": 5}
    for number in range(3):
        path = worker / str(number)
        (path / "output").mkdir(parents=True)
        (path / "output/item.mp4").write_bytes(b"clip")
        if number == 2:
            with pytest.raises(media_library.Full):
                media_library.publish(path, job, ["item.mp4"])
        else:
            assert media_library.publish(path, job, ["item.mp4"])
    entries = media_library.read(worker, 42)
    assert [row["path"] for row in entries.values()] == ["Media", "Media/item.mp4", "Media/item (2).mp4"]
    assert media_library.usage(entries)["free"] == 0
    media_workbench.stop_user(42, purge=True)
    assert not media_library.read(worker, 42)


def test_import_keeps_versions_without_duplicating_inherited_files(worker):
    for version, (data, change) in enumerate([(b"one", "new"), (b"two", "changed"), (b"two", "inherited")], 1):
        folder = worker / (str(version) * 32)
        (folder / "output").mkdir(parents=True)
        (folder / "output/file.mp4").write_bytes(data)
        media_spool.write(folder / "job.json", {"owner": 42, "kind": "edit", "created": version})
        media_spool.write(folder / "files.json", ["file.mp4"])
        media_spool.write(folder / "changes.json", [change])
        media_spool.write(folder / "status.json", {"state": "done", "published": version})
    media_worker.reap(worker, startup=True)
    media_worker.reap(worker, startup=True)
    assert media_library.usage(media_library.read(worker, 42))["count"] == 2
    [latest] = media_spool.read(folder / "assets.json")
    assert media_library.asset(worker, 42, latest)[0].read_bytes() == b"two"


def test_edit_stages_only_owned_files_and_streams_results(studio, worker):
    make_user(studio, "owner")
    make_user(studio, "other")
    signin(studio, "owner")
    c = studio.c
    created = c.post(BASE + "/jobs", json={"kind": "edit", "edit": {"copy_codecs": True}, "destination": "Clips"})
    assert created.status_code == 201, created.text
    ident = created.json()["id"]
    path = BASE + "/jobs/" + ident
    assert c.post(path + "/start").status_code == 422
    assert c.put(path + "/input", content=b"x", headers={"x-studio-filename": "..%2fsecret.mp4"}).status_code == 422
    assert c.put(path + "/input", content=b"video", headers={"x-studio-filename": "set%2fclip.mp4"}).status_code == 204
    assert (worker / ident / "inputs/set/clip.mp4").read_bytes() == b"video"
    assert c.post(path + "/start").json()["state"] == "queued"
    assert c.put(path + "/input", content=b"x", headers={"x-studio-filename": "late.mp4"}).status_code == 409

    folder = worker / ident
    (folder / "output").mkdir()
    (folder / "output/result.mp4").write_bytes(b"result")
    media_spool.write(folder / "files.json", ["result.mp4"])
    media_spool.write(folder / "status.json", {"state": "done", "files": ["result.mp4"]})
    assert c.get(path + "/result?file=0").content == b"result"
    with zipfile.ZipFile(io.BytesIO(c.get(path + "/result").content)) as result:
        assert result.read("result.mp4") == b"result"
    signin(studio, "other")
    assert c.get(BASE + "/jobs").json() == {"items": []}
    assert c.get(path).status_code == 404
    assert c.get(path + "/result?file=0").status_code == 404
    assert c.delete(path).status_code == 404


def test_history_erase_hides_and_purges_only_the_owners_media_jobs(studio, worker):
    make_user(studio, "owner")
    make_user(studio, "other")
    body = {"kind": "edit", "edit": {"copy_codecs": True}}

    def job(phase):
        ident = studio.c.post(BASE + "/jobs", json=body).json()["id"]
        media_spool.write(worker / ident / "status.json", {"state": phase})
        return ident

    signin(studio, "other")
    other = job("queued")
    signin(studio, "owner")
    running, done = job("running"), job("done")
    assert erase_history(studio).status_code == 200
    assert studio.c.get(BASE + "/jobs").json() == {"items": []}
    for ident in (running, done):
        assert (worker / ident / "cancel").is_file() and (worker / ident / "purge").is_file()
        assert studio.c.get(f"{BASE}/jobs/{ident}/result").status_code == 404
    signin(studio, "other")
    assert studio.c.get(BASE + "/jobs").json()["items"][0]["id"] == other
    assert not (worker / other / "purge").exists()


def test_cancelled_queue_cannot_be_started_and_config_injection_is_rejected(studio, worker):
    make_user(studio, "owner")
    signin(studio, "owner")
    c = studio.c
    url = "https://example.com/watch"
    assert c.post(BASE + "/jobs", json={"kind": "download", "download": {"urls": ["file:///etc/passwd"]}}).status_code == 422
    assert c.post(BASE + "/jobs", json={"kind": "edit",
                 "edit": {"subtitles_style": "FontName=Arial' , movie=secret"}}).status_code == 422
    made = c.post(BASE + "/jobs", json={"kind": "download", "download": {"urls": [url], "cookies": True}})
    assert made.status_code == 201, made.text
    path = BASE + "/jobs/" + made.json()["id"]
    assert c.post(path + "/start").status_code == 422
    assert c.put(path + "/input", content=b"# Netscape HTTP Cookie File\n").status_code == 204
    assert c.post(path + "/start").status_code == 200
    c.delete(path)
    assert c.get(path).json()["state"] == "cancelled"
    assert c.post(path + "/start").status_code == 409


def test_parallel_upload_budget_and_disabled_owner_stop_at_admission(studio, worker, monkeypatch):
    uid = make_user(studio, "owner")
    signin(studio, "owner")
    monkeypatch.setattr(media_workbench.shutil, "disk_usage",
                        lambda _: type("Disk", (), {"free": 7 * media_spool.UPLOAD_MAX})())
    body = {"kind": "edit", "edit": {"copy_codecs": True}}
    job = studio.c.post(BASE + "/jobs", json=body)
    assert job.status_code == 201
    assert studio.c.post(BASE + "/jobs", json=body).status_code == 507
    ident = job.json()["id"]
    assert media_workbench._job_allowed(ident)
    import state
    state.DB.execute("UPDATE users SET disabled = 1 WHERE id = ?", (uid,))
    assert not media_workbench._job_allowed(ident)
    media_workbench.stop_user(uid)
    assert (worker / ident / "cancel").is_file()


def test_download_queue_and_storage_use_the_media_disk_not_docker(studio, worker, monkeypatch):
    uid = make_user(studio, "owner")
    signin(studio, "owner")
    data = worker / "mounted"
    data.mkdir()
    monkeypatch.setenv("STUDIO_MEDIA_DATA", str(data))
    free = 3 * media_spool.UPLOAD_MAX
    monkeypatch.setattr(shutil, "disk_usage", lambda path: SimpleNamespace(
        free=free if path.is_relative_to(data) else 300 * 1024 ** 2))
    body = {"kind": "download", "destination": "Clips", "download": {"urls": ["https://example.com/v"]}}
    c = studio.c
    first = c.post(BASE + "/jobs", json=body)
    assert first.status_code == 201, first.text
    path = worker / first.json()["id"]
    media_spool.write(path / "status.json", {"state": "running"})
    assert c.post(BASE + "/jobs", json=body).status_code == 201
    output = media_spool.work(path) / "output"
    assert output.is_relative_to(data)
    output.mkdir()
    (output / "one.mp4").write_bytes(b"video")
    media_library.publish(path, media_spool.read(path / "job.json"), ["one.mp4"])
    [key] = media_spool.read(path / "assets.json")
    assert media_library.asset(worker, uid, key)[0].is_relative_to(data)
    assert c.get(BASE + "/library/" + key).content == b"video"
    assert c.get(BASE + "/library").json()["disk_free"] == free
    free = media_spool.DISK_FLOOR - 1
    refused = c.post(BASE + "/jobs", json=body)
    assert refused.status_code == 507
    assert refused.json()["detail"]["required"] == media_spool.DISK_FLOOR
    assert refused.json()["detail"]["disk_free"] == free
    assert c.get(BASE + "/library").json()["free"] == media_spool.LIBRARY_MAX - 5
    media_library.change(worker, uid, "delete", [key])
    assert not list(data.rglob(key))


def test_folder_totals_and_dates_include_nested_results(worker):
    job = worker / ("f" * 32)
    (job / "output/Channel/Playlist").mkdir(parents=True)
    names = ["Channel/a.mp4", "Channel/Playlist/b.mp4"]
    for name in names:
        (job / "output" / name).write_bytes(b"123")
        os.utime(job / "output" / name, (102, 102))
    media_library.publish(job, {"owner": 42, "created": 101}, names)
    rows = media_library.read(worker, 42)
    [channel] = media_library.children(rows)["items"]
    assert (channel["files"], channel["folders"], channel["bytes"], channel["modified"]) == (2, 1, 6, 102)
    assert channel["size"] is None
    [folder, clip] = sorted(media_library.children(rows, channel["id"])["items"], key=lambda r: r["name"])
    assert folder["files"] == 1 and clip["bytes"] == 3 and clip["created"] == 101


@pytest.mark.integration
def test_existing_library_and_new_editor_sources_survive_separate_data_mount(studio, worker, monkeypatch):
    uid = make_user(studio, "owner")
    signin(studio, "owner")
    old = worker / ("a" * 32)
    (old / "output").mkdir(parents=True)
    (old / "output/old.mp4").write_bytes(b"old")
    media_library.publish(old, {"owner": uid, "created": 10}, ["old.mp4"])
    [source] = media_spool.read(old / "assets.json")
    data = worker / "mounted"
    data.mkdir()
    monkeypatch.setenv("STUDIO_MEDIA_DATA", str(data))
    c = studio.c
    ident = c.post(BASE + "/jobs", json={"kind": "edit", "edit": {"operation": "replace"},
                                         "sources": [source]}).json()["id"]
    endpoint = BASE + "/jobs/" + ident
    assert c.put(endpoint + "/input", headers={"x-studio-filename": "1-dub.mp3"}, content=b"dub").status_code == 204
    assert c.post(endpoint + "/start").status_code == 200
    control = worker / ident
    job = media_spool.read(control / "job.json")
    media_worker.prepare_sources(control, job)
    work = media_spool.work(control)
    assert work == data / "jobs" / ident
    assert (work / "inputs/0-old.mp4").read_bytes() == b"old"
    assert (work / "inputs/1-dub.mp3").read_bytes() == b"dub"
    [command], _ = media_worker.track_plan(control, job["edit"], "ffmpeg")
    assert command[-1] == str(work / "output/video.mp4")
    (work / "output").mkdir()
    (work / "output/video.mp4").write_bytes(b"new")
    media_library.publish(control, job, ["video.mp4"])
    entries = media_library.read(worker, uid)
    assert media_library.usage(entries)["size"] == 6
    with zipfile.ZipFile(io.BytesIO(c.get(BASE + "/library/zip", params={"item": list(entries)}).content)) as z:
        assert z.read("old.mp4") == b"old" and z.read("video.mp4") == b"new"
    media_workbench.stop_user(uid, purge=True)
    media_worker.reap(worker)
    assert not work.exists() and not control.exists()
    assert not any(media_library.file_path(worker, uid, key).exists() for key in entries)


def test_busy_broker_reserves_control_slots_and_returns_503(tmp_path):
    broker = media_broker.Broker(tmp_path, lambda _: (None, "", {}), job_allowed=lambda _: True)
    broker.clients.update(range(48))
    broker.tunnels.update(dict.fromkeys(broker.clients, "job"))

    async def request(mode):
        reader = asyncio.StreamReader()
        reader.feed_data(mode + b"a" * 32)
        reader.feed_eof()
        output = bytearray()

        async def drain():
            pass

        await broker.accept(reader, SimpleNamespace(write=output.extend, drain=drain, close=lambda: None))
        return output

    assert asyncio.run(request(b"A")) == b"1"
    assert asyncio.run(request(b"C")) == b"{}"
    assert asyncio.run(request(b"P")).startswith(b"HTTP/1.1 503 ")
    assert len(broker.clients) == len(broker.tunnels) == 48


def test_worker_limits_diagnostics_by_utf8_bytes(tmp_path, monkeypatch):
    monkeypatch.setattr(media_worker.time, "monotonic", lambda: 0.0)
    job = media_worker.Job(tmp_path)
    job.log_bytes = 1024 * 1024 - 5
    buffer = io.BytesIO()
    job.output("ЖЖЖ".encode(), buffer, 1, 1)
    assert buffer.getvalue().decode() == "ЖЖ"
    assert job.log_bytes == 1024 * 1024 - 1


def test_broker_scopes_local_endpoints_to_the_configured_editor_job(studio, worker, monkeypatch):
    uid = make_user(studio, "owner")
    monkeypatch.setenv("STUDIO_MEDIA_ASR_URL", "https://asr.example.com:8040")
    monkeypatch.setenv("STUDIO_MEDIA_ASR_KEY", "example-token")
    folder = worker / ("a" * 32)
    folder.mkdir()
    media_spool.write(folder / "status.json", {"state": "running"})
    media_spool.write(folder / "job.json", {"owner": uid, "kind": "download", "download": {"proxy": "default"}})
    assert media_workbench._policy(folder.name) == (None, "", {})
    media_spool.write(folder / "job.json", {"owner": uid, "kind": "edit", "edit": {}})
    assert media_workbench._policy(folder.name) == (None, "", {})
    folder = worker / ("b" * 32)
    folder.mkdir()
    media_spool.write(folder / "job.json", {"owner": uid, "kind": "edit", "edit": {}})
    media_spool.write(folder / "status.json", {"state": "running"})
    assert media_workbench._policy(folder.name) == (set(), "", {})
    folder = worker / ("c" * 32)
    folder.mkdir()
    media_spool.write(folder / "status.json", {"state": "running"})
    media_spool.write(folder / "job.json", {"owner": uid, "kind": "edit", "edit": {"asr": True}})
    allowed, proxy, service = media_workbench._policy(folder.name)
    assert allowed == {("asr.example.com", 8040)} and not proxy
    assert service["asr_key"] == "example-token"


def test_only_the_host_configured_proxy_can_use_a_lan_address(studio, worker, monkeypatch):
    uid = make_user(studio, "owner")
    proxy_url = "http://proxy.example.com:3128"
    monkeypatch.setenv("STUDIO_MEDIA_DOWNLOAD_PROXY", proxy_url)
    folder = worker / ("a" * 32)
    folder.mkdir()
    media_spool.write(folder / "status.json", {"state": "running"})
    job = {"owner": uid, "kind": "download", "download": {"proxy": "configured"}}
    media_spool.write(folder / "job.json", job)
    assert media_workbench._policy(folder.name) == (None, media_broker.Proxy(proxy_url, configured=True), {})
    folder = worker / ("b" * 32)
    folder.mkdir()
    media_spool.write(folder / "status.json", {"state": "running"})
    job["download"]["proxy"] = "custom"
    job["proxy_sealed"] = security.encrypt(proxy_url).decode("ascii")
    media_spool.write(folder / "job.json", job)
    assert media_workbench._policy(folder.name) == (None, media_broker.Proxy(proxy_url), {})


def test_relay_connects_to_the_checked_ip_and_verifies_the_proxy_hostname(monkeypatch):
    observed = []

    async def addresses(host, port, *, public):
        observed.append((host, port, public))
        return ["203.0.113.8"]

    async def start_tls(context, *, server_hostname, ssl_handshake_timeout):
        observed.append((server_hostname, context.check_hostname))

    async def via_relay(proxy, host, port):
        observed.append((proxy, host, port))
        return "reader", writer

    writer = SimpleNamespace(start_tls=start_tls)
    monkeypatch.setattr(media_broker, "addresses", addresses)
    monkeypatch.setattr(media_broker, "via_proxy", via_relay)
    relay = "http://relay.example.com:3128"
    proxy = media_broker.Proxy("https://proxy.example.com", relay=relay)
    assert asyncio.run(media_broker.connect_proxy(proxy, urlsplit(proxy.url), 443)) == ("reader", writer)
    assert observed == [("proxy.example.com", 443, True),
                        (media_broker.Proxy(relay, configured=True), "203.0.113.8", 443),
                        ("proxy.example.com", True)]


@pytest.mark.integration
def test_default_and_personal_proxies_are_private_and_apply_to_downloads(studio, worker, monkeypatch):
    monkeypatch.delenv("STUDIO_MEDIA_DOWNLOAD_PROXY", raising=False)
    make_user(studio, "admin", is_admin=True)
    make_user(studio, "reader")
    admin = "/api/admin/media-download-proxy"
    server_url = "https://server-user:server-password@server.example.com:443"
    personal_url = "socks5://own-user:own-password@[2001:4860:4860::8888]:1080"
    exposed_server = "https://server.example.com:443"
    c = studio.c
    signin(studio, "admin")
    assert c.put(admin, json={"proxy_url": server_url}).json() == {"address": exposed_server}
    assert c.get(admin).json() == {"address": exposed_server}
    invalid = c.put(admin, json={"proxy_url": server_url + "/private"})
    assert invalid.status_code == 422 and "server-password" not in invalid.text

    def job_proxy(**options):
        response = c.post(BASE + "/jobs", json={"kind": "download", "download": {
            "urls": ["https://example.com/v"], **options}})
        assert response.status_code == 201, response.text
        folder = worker / response.json()["id"]
        raw = (folder / "job.json").read_text(encoding="utf-8")
        assert all(secret not in raw + response.text for secret in ("server-user", "server-password", "own-user", "own-password"))
        media_spool.write(folder / "status.json", {"state": "running"})
        _, proxy, _ = media_workbench._policy(folder.name)
        media_spool.write(folder / "status.json", {"state": "done"})
        return proxy

    signin(studio, "reader")
    assert c.put(admin, json={"proxy_url": ""}).status_code == 403
    config = c.get(BASE).json()
    assert config["proxy_address"] == exposed_server and config["personal_proxy"] is None
    assert "server-user" not in str(config) and "server-password" not in str(config)
    assert job_proxy() == media_broker.Proxy(server_url)
    assert c.put(BASE + "/proxy", json={"proxy_url": personal_url}).json() == {
        "personal_proxy": "socks5://[2001:4860:4860::8888]:1080"}
    assert job_proxy() == media_broker.Proxy(personal_url)
    assert job_proxy(proxy="direct") == ""
    assert job_proxy(proxy="configured") == media_broker.Proxy(server_url)

    signin(studio, "admin")
    assert c.get(BASE).json()["personal_proxy"] is None
    assert job_proxy() == media_broker.Proxy(server_url)
    assert c.put(admin, json={"proxy_url": ""}).json() == {"address": None}
    assert job_proxy() == ""

    signin(studio, "reader")
    assert job_proxy() == media_broker.Proxy(personal_url)
    assert c.put(BASE + "/proxy", json={"proxy_url": ""}).json() == {"personal_proxy": None}
    assert job_proxy() == ""


def test_editor_presets_are_typed_owner_scoped_and_separate_from_photo(studio):
    make_user(studio, "owner")
    make_user(studio, "other")
    signin(studio, "owner")
    path = BASE + "/presets"
    data = {"name": " MP3 ", "destination": "Audio", "edit": {"audio_only": True, "audio_codec": "libmp3lame"}}
    saved = studio.c.post(path, json=data)
    assert saved.status_code == 201, saved.text
    preset = saved.json()
    assert preset["name"] == "MP3" and preset["params"]["destination"] == "Audio"
    assert preset["params"]["edit"]["audio_codec"] == "libmp3lame"
    edited = studio.c.post(path, json={**data, "edit": {**data["edit"], "audio_bitrate": 64}}).json()
    assert edited["id"] == preset["id"] and edited["params"]["edit"]["audio_bitrate"] == 64
    assert studio.c.delete(f"/api/images/presets/{preset['id']}").status_code == 404
    assert studio.c.post(path, json={**data, "edit": {"copy_codecs": True, "audio_only": True}}).status_code == 422
    signin(studio, "other")
    assert studio.c.get(path).json() == {"items": []}
    assert studio.c.delete(f"{path}/{preset['id']}").status_code == 404
    signin(studio, "owner")
    assert studio.c.get(path).json() == {"items": [edited]}
    assert studio.c.delete(f"{path}/{preset['id']}").status_code == 204


@pytest.mark.integration
def test_finished_audio_can_be_sent_to_transcription_without_a_browser_upload(studio, worker, fake_audio):
    uid = make_user(studio, "owner")
    make_user(studio, "other")
    signin(studio, "owner")
    add_gateway(studio)
    ident = "a" * 32
    job = worker / ident
    output = job / "output"
    output.mkdir(parents=True)
    (output / "Written%20name.mp3").write_bytes(b"saved audio")
    (output / "note.txt").write_text("note", encoding="utf-8")
    media_spool.write(job / "job.json", {"owner": uid, "kind": "edit", "created": 123})
    media_spool.write(job / "status.json", {"state": "done", "files": ["Written%20name.mp3", "note.txt"]})
    media_spool.write(job / "files.json", ["Written%20name.mp3", "note.txt"])
    assert studio.c.get(f"{BASE}/jobs/{ident}").json()["transcribable"] == [0]
    path = f"{BASE}/jobs/{ident}/result/0/transcribe"
    assert studio.c.post(path.replace("/0/", "/1/")).status_code == 415

    signin(studio, "other")
    assert studio.c.post(path).status_code == 404
    signin(studio, "owner")
    response = studio.c.post(path)
    assert response.status_code == 202, response.text
    item = wait_http_state(studio, f"/api/transcripts/{response.json()['id']}", {"done"})
    assert item["name"] == "Written%20name.mp3"
    assert studio.c.get(f"/api/media/{item['source_media_id']}").content == b"saved audio"
    assert studio.c.post("/api/me/screen-lock", json={"enabled": True, "sections": ["transcribe"],
                                                    "timeout": 300}).status_code == 200
    assert studio.c.post("/api/lock/now").status_code == 204
    assert studio.c.get(f"{BASE}/jobs/{ident}").status_code == 200
    assert studio.c.post(path).status_code == 423


@pytest.mark.integration
def test_send_result_to_a_chat_or_project_uses_their_file_access(studio, worker):
    owner = make_user(studio, "owner")
    make_user(studio, "other")
    signin(studio, "owner")
    add_gateway(studio)
    pid, cid = project(studio, "Clips"), new_chat(studio)
    job = worker / ("b" * 32)
    output = job / "output"
    output.mkdir(parents=True)
    (output / "clip.mp4").write_bytes(b"saved clip")
    media_spool.write(job / "job.json", {"owner": owner, "kind": "edit", "created": 123})
    media_spool.write(job / "status.json", {"state": "done"})
    media_spool.write(job / "files.json", ["clip.mp4"])
    path = f"{BASE}/jobs/{job.name}/result/0/send"
    c = studio.c
    signin(studio, "other")
    assert c.post(path, json={"kind": "project", "id": pid}).status_code == 404
    signin(studio, "owner")
    sent = c.post(path, json={"kind": "project", "id": pid})
    assert sent.status_code == 201, sent.text
    assert c.get(f"/api/chat-projects/{pid}/files/content/{sent.json()['id']}").content == b"saved clip"
    sent = c.post(path, json={"kind": "chat", "id": cid})
    assert sent.status_code == 201, sent.text
    [result] = c.get(f"/api/chats/{cid}/files").json()["items"]
    assert result["name"] == "clip.mp4" and c.get(result["url"]).content == b"saved clip"
    assert c.post("/api/me/screen-lock", json={"enabled": True, "sections": ["chat"], "timeout": 300}).status_code == 200
    assert c.post("/api/lock/now").status_code == 204
    assert c.post(path, json={"kind": "chat", "id": cid}).status_code == 423


@pytest.mark.integration  # Публикация, разбиение по страницам и выдача архива с диска.
def test_published_snapshot_budget_paged_files_and_strict_zip(studio, worker):
    uid = make_user(studio, "owner")
    signin(studio, "owner")
    job = {"owner": uid, "destination": "Clips", "kind": "edit"}
    for index in (1, 2):
        folder = worker / (str(index) * 32)
        (folder / "output").mkdir(parents=True)
        media_spool.write(folder / "job.json", {**job, "created": 3 - index})
        media_spool.write(folder / "status.json", {"state": "done", "published": index})
    names = [f"{i}.mp3" for i in range(101)]
    for name in names:
        (folder / "output" / name).write_bytes(b"x")
    media_spool.write(folder / "files.json", names)
    media_spool.write(folder / "changes.json", ["inherited"] * 100 + ["changed"])
    path = BASE + "/jobs/" + folder.name
    media_worker.reap(worker, startup=True)
    assert studio.c.post(BASE + "/budget", json={"kind": "edit", "destination": "Clips"}).json()["size"] == 101
    assert studio.c.get(path + "?offset=100").json()["transcribable"] == [100]
    media_spool.write(folder / "changes.json", ["inherited"] * 100)
    assert studio.c.get(path).json()["changed_count"] == 1
    media_spool.write(folder / "changes.json", ["inherited"] * 100 + ["changed", "inherited"])
    assert studio.c.get(path).json()["changed_count"] == 1
    assert studio.c.get(path + "/result?file=100").content == b"x"
    with zipfile.ZipFile(io.BytesIO(studio.c.get(path + "/result?changed=true").content)) as archive:
        assert archive.namelist() == ["100.mp3"]
    media_library.asset(worker, uid, media_spool.read(folder / "assets.json")[-1])[0].unlink()
    assert studio.c.get(path + "/result").status_code == 409
