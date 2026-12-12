import asyncio
import io
import time
import zipfile
from types import SimpleNamespace

import pytest

import media_broker
import media_spool
import media_workbench
import media_worker
import security
from conftest import add_gateway, erase_history, make_user, signin
from http_checks import wait_http_state
from test_chat import new_chat
from test_chat_projects import project

BASE = "/api/media-workbench"


def test_spool_failed_write_preserves_the_previous_snapshot(tmp_path):
    status = tmp_path / "status.json"
    media_spool.write(status, {"state": "queued"})
    with pytest.raises(TypeError):
        media_spool.write(status, {"state": object()})
    assert media_spool.read(status) == {"state": "queued"}
    assert list(tmp_path.iterdir()) == [status]


def test_media_worker_publishes_failure_for_an_invalid_job(tmp_path, monkeypatch):
    class Broker:
        closed = False
        sockets = [SimpleNamespace(getsockname=lambda: ("127.0.0.1", 1))]

        def close(self):
            self.closed = True

        async def wait_closed(self):
            pass

    broker = Broker()

    async def proxy(_):
        return broker

    monkeypatch.setattr(media_worker, "proxy_socket", proxy)
    media_spool.write(tmp_path / "job.json", {})
    asyncio.run(media_worker.Job(tmp_path).process())
    assert broker.closed
    status = media_spool.status(tmp_path)
    assert (status["state"], status["reason"]) == ("failed", "worker")
    assert status["finished"] > 0


@pytest.fixture
def worker(tmp_path, monkeypatch):
    # Fake the worker handshake only. The API runs its real upload, ownership and streaming code.
    monkeypatch.setenv("STUDIO_MEDIA_WORKBENCH", str(tmp_path))
    monkeypatch.setattr(media_workbench.shutil, "disk_usage",
                        lambda _: type("Disk", (), {"free": 10 * media_spool.UPLOAD_MAX})())
    media_spool.write(tmp_path / "worker.json", {"ready": True, "seen": time.time(), "versions": {"ffmpeg": "test"}})
    return tmp_path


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
    assert media_workbench._policy(folder.name) == (set(), "", {})
    media_spool.write(folder / "job.json", {"owner": uid, "kind": "edit", "edit": {"asr": True}})
    allowed, proxy, service = media_workbench._policy(folder.name)
    assert allowed == {("asr.example.com", 8040)} and not proxy
    assert service["asr_key"] == "example-token"


def test_only_the_administrator_configured_proxy_can_use_a_lan_address(studio, worker, monkeypatch):
    uid = make_user(studio, "owner")
    proxy_url = "http://proxy.example.com:3128"
    monkeypatch.setenv("STUDIO_MEDIA_DOWNLOAD_PROXY", proxy_url)
    folder = worker / ("a" * 32)
    folder.mkdir()
    media_spool.write(folder / "status.json", {"state": "running"})
    job = {"owner": uid, "kind": "download", "download": {"proxy": "configured"}}
    media_spool.write(folder / "job.json", job)
    assert media_workbench._policy(folder.name) == (None, media_broker.Proxy(proxy_url, configured=True), {})
    job["download"]["proxy"] = "custom"
    job["proxy_sealed"] = security.encrypt(proxy_url).decode("ascii")
    media_spool.write(folder / "job.json", job)
    assert media_workbench._policy(folder.name) == (None, media_broker.Proxy(proxy_url), {})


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


def test_published_snapshot_budget_paged_files_and_strict_zip(studio, worker):
    uid = make_user(studio, "owner")
    signin(studio, "owner")
    job = {"owner": uid, "destination": "Clips", "kind": "edit"}
    for index in (1, 2):
        folder = worker / (str(index) * 32)
        (folder / "output").mkdir(parents=True)
        media_spool.write(folder / "job.json", {**job, "created": 3 - index})
        media_spool.write(folder / "status.json", {"state": "done", "published": index})
    assert media_spool.snapshot(worker, job) == folder
    names = [f"{i}.mp3" for i in range(101)]
    for name in names:
        (folder / "output" / name).write_bytes(b"x")
    media_spool.write(folder / "files.json", names)
    media_spool.write(folder / "changes.json", ["inherited"] * 100 + ["changed"])
    path = BASE + "/jobs/" + folder.name
    assert studio.c.post(BASE + "/budget", json={"kind": "edit", "destination": "Clips"}).json()["size"] == 101
    assert studio.c.get(path + "?offset=100").json()["transcribable"] == [100]
    assert studio.c.get(path + "/result?file=100").content == b"x"
    with zipfile.ZipFile(io.BytesIO(studio.c.get(path + "/result?changed=true").content)) as archive:
        assert archive.namelist() == ["100.mp3"]
    (folder / "output/100.mp3").unlink()
    assert studio.c.get(path + "/result").status_code == 409
