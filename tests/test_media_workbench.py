import io
import time
import zipfile

import pytest

import media_spool
import media_workbench
from conftest import erase_history, make_user, signin

BASE = "/api/media-workbench"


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
