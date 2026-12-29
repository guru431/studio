"""Контракты приёма документов, очередей и хранения медиа с обеими реализациями сервера."""
from contextlib import closing
from io import BytesIO
import json
import sqlite3
from types import SimpleNamespace as Record

from fastapi import HTTPException
import pytest

from studio_native import core, reference


@pytest.fixture(params=(reference, core) if core is not reference else (reference,))
def api(request):
    return request.param


def test_scan_accepts_all_sources_or_none_and_does_not_replace_a_new_lease(api):
    calls = []

    def create(*args, **fields):
        calls.append(fields)
        return "scan"

    upload = ([4, 6], ["first", "last"], ["PNG", "PNG"])
    with pytest.raises(HTTPException) as problem:
        api.scan_accept_upload(1, (None, "ocr", {}), "x", upload,
                               lambda uid, mid: mid == "first", create, HTTPException)
    assert problem.value.status_code == 409 and not calls
    assert api.scan_accept_upload(1, (None, "ocr", {}), "x", upload,
                                  lambda uid, mid: True, create, HTTPException) == ("scan", 2)
    assert calls[0]["source_media_id"] is None
    assert [(p["n"], p["media_id"]) for p in calls[0]["pages"]] == [(4, "first"), (6, "last")]
    old, new = object(), object()
    leased = {"gateway": new}
    api.scan_finish_lease(leased, "gateway", old, lambda: False)
    api.scan_finish_lease(leased, "gateway", new, lambda: True)
    assert leased["gateway"] is new
    api.scan_finish_lease(leased, "gateway", new, lambda: False)
    assert not leased


def test_ocr_range_and_missing_layer_errors_remain_distinct(api):
    words = "many pages", "expected 1 to {}"
    assert api.scan_selection(4, (None, None, "4,2"), True, 2, ValueError, words) == [2, 4]
    with pytest.raises(ValueError) as failure:
        api.scan_selection(4, (None, None, ""), True, 2, ValueError, words)
    assert failure.value.args == ("many pages", 4)
    with pytest.raises(ValueError) as failure:
        api.scan_selection(4, (1, 5, ""), False, 2, ValueError, words)
    assert failure.value.args == ("expected 1 to 4", 4)
    reader = Record(proxied=False), "ocr"
    result = api.translation_read_plan(1, "x.PDF", (".pdf",), lambda *_: reader, HTTPException, "bad format")
    assert result[0] == "layer" and result[2] == reader
    layer = [("one", False), ("", True)]
    with pytest.raises(HTTPException) as problem:
        api.translation_read_layer(layer, reader, lambda c: "private", ("empty", "{} of {}"), HTTPException)
    assert problem.value.status_code == 422
    assert problem.value.detail == {"code": "scan", "message": "1 of 2; private"}


def test_repeat_after_ocr_prefers_current_text_and_rechecks_origin(api):
    row = dict(kind="file", name="x.pdf", source_media_id="file", scan_id="s", cleaner_used=1, has_source=1)
    body = Record(source_lang="ru", target_lang="en")
    limits = lambda sid: "абв", 3, HTTPException, "too long"
    params = api.translation_prior_input(None, "id", row, body, None, True, limits)
    assert params["source"] == "абв" and "blocks" not in params
    calls = []
    policy = Record(api_model_trusted=lambda c: False, record=lambda *a: True,
                    require_media=lambda *args: calls.append(args))
    cleaner = Record(refuse_ocr=lambda *args: calls.append(args))
    with pytest.raises(HTTPException) as problem:
        api.translation_reader_access(1, "id", row, None, ("engine", "ocr"), policy, cleaner, HTTPException)
    assert problem.value.detail["code"] == "protected" and not calls
    policy.api_model_trusted = lambda c: True
    api.translation_reader_access(1, "id", row, None, ("engine", "ocr"), policy, cleaner, HTTPException)
    assert calls == [(1, True, "file"), ("engine", True)]


class Pending:
    def __init__(self, value):
        self.value = value
        self.callbacks = []

    def done(self):
        return False

    def add_done_callback(self, function):
        self.callbacks.append(function)

    def complete(self):
        for callback in self.callbacks:
            callback(self)


def test_late_task_completion_cannot_remove_a_replacement(api):
    tasks = {}
    api.media_start_runner(tasks, (1, "file"), lambda *args: args, Pending, False)
    assert tasks[(1, "file")].value == (1, "file")
    api.media_start_runner(tasks, 4, lambda key: key, Pending, True)
    old = tasks[4]
    api.media_start_runner(tasks, 4, None, None, True)
    assert tasks[4] is old
    tasks[4] = object()
    old.complete()
    assert 4 in tasks
    first, second = api.video_start_tasks([(6, [1]), (7, [2])], tasks, Pending, lambda group: group[0])
    tasks[6] = object()
    first.complete()
    second.complete()
    assert 6 in tasks and 7 not in tasks


def test_video_upload_checks_protection_and_keeps_lost_response_status(api):
    body = Record(orientation="portrait", refine_motion=False)
    with pytest.raises(ValueError, match="защищённого"):
        api.video_edit_frame(5, "old", body, lambda uid, identifier: True, ValueError)
    body.orientation = "source"
    assert not api.video_edit_frame(5, "old", body, None, ValueError)
    answer = Record(status_code=502, is_success=False)
    _, problem, lost = api.video_submit_reply(answer, None, lambda r: {}, lambda r, conn: r.status_code, HTTPException)
    assert (problem, lost) == (502, True)
    answer.is_success = True
    _, problem, lost = api.video_submit_reply(answer, None, lambda r: {}, None, HTTPException)
    assert problem.detail["code"] == "gateway" and not lost


def test_publication_requires_its_own_transaction_and_requeues_only_after_entry(api):
    with closing(sqlite3.connect(":memory:", isolation_level=None)) as db:
        db.executescript("""
            CREATE TABLE media(id PRIMARY KEY, user_id, rel_path, mime, size, has_thumb, download_name, created);
            CREATE TABLE purge(media_id);
            INSERT INTO purge VALUES ('a');
        """)
        waiting = []

        def insert():
            actions = lambda uid: None, lambda: 10, lambda uid, rows: waiting.extend(rows)
            api.media_commit_record(db, api.WriteTransaction(db, False, nested=False),
                                    ("a", 9, "rel"), ("text/plain", 5, False, "name"), actions)

        db.execute("BEGIN")
        with pytest.raises(sqlite3.OperationalError):
            insert()
        assert db.in_transaction and not waiting
        db.rollback()
        insert()
        assert db.execute("SELECT * FROM purge").fetchone() is None
        with pytest.raises(sqlite3.IntegrityError):
            insert()
        assert not db.in_transaction and waiting == [("a", "rel")]


def test_media_stream_holds_pending_writes_and_rechecks_entire_directory(api):
    saving, writers = set(), set()
    row = api.media_begin_write(8, "mime", saving, lambda *_: ("id", "path"), lambda uid, paths: None)
    task = Pending(None)
    api.media_track_writer(writers, task)
    api.media_release_writer(saving, row[0], task)
    assert saving == {"id"} and writers == {task}
    task.complete()
    assert not saving and not writers
    held = ["a", "b"]
    checks = lambda digest, uid: digest == "ok", lambda uid, ids: "b" in ids
    api.media_archive_live("ok", 1, "p", {"p": ["a"]}, held, checks, RuntimeError)
    with pytest.raises(RuntimeError):
        api.media_archive_live("ok", 1, None, {}, held, checks, RuntimeError)


def test_worker_cancel_and_output_order_across_batches(api, tmp_path):
    folder = tmp_path / "job"
    folder.mkdir()
    assert not api.worker_confirm_start(folder, None)
    assert api.worker_confirm_start(folder, True)
    assert not api.worker_confirm_start(folder, False)
    assert not api.worker_confirm_start(folder, True)
    output = folder / "output"
    paths = [output / "z.mkv"] * 256 + [output / "a.mkv", output / "b.part", tmp_path / "outside"]
    spool = Record(work=lambda p: p, files=lambda p: iter(paths))
    assert api.worker_outputs(folder, spool) == [output / "a.mkv"] + [output / "z.mkv"] * 256
    assert api.worker_problem(FileNotFoundError(), False, RuntimeError, set()) == (False, "missing")
    assert api.worker_problem(OSError(28, "space"), False, RuntimeError, {28}) == (False, "space")


def test_speech_export_requires_the_same_unprotected_file_even_after_conversion(api):
    gluing = set()
    row = {"media_id": "id"}
    services = lambda uid, mid: False, lambda uid, mid: mid, lambda suffix: suffix
    assert api.speech_begin_export(7, row, "wav", gluing, services, HTTPException) == ("id", "id", ".wav")
    assert gluing == {7}
    with pytest.raises(HTTPException) as failure:
        api.speech_begin_join(7, [dict(state="done", media_id="id")], gluing, HTTPException)
    assert failure.value.status_code == 429
    with pytest.raises(HTTPException) as failure:
        api.speech_export_check(7, row, "id", lambda uid, mid: True, HTTPException)
    assert failure.value.detail["code"] == "changed"


def test_recording_chunks_and_cleanup_on_failure(api, tmp_path):
    recording = tmp_path / "source.mp3"
    recording.write_bytes(b"x" * (1 << 20) + b"yz")
    assert len(api.recording_playback_block(recording, 0)) == 1 << 20
    assert api.recording_playback_block(recording, 1 << 20) == b"yz"
    assert api.recording_discard(False, "copy", ["draft"]) == ["copy", "draft"]
    assert api.recording_discard(True, "copy", ["draft"]) == []
    with pytest.raises(ValueError, match="нет звука"):
        api.recording_probe(b"out_time_us=0", ValueError)
    with pytest.raises(HTTPException) as failure:
        api.recording_to_chat(dict(name="x", duration=0), "x" * 1001, 1000, HTTPException)
    assert "1 000" in failure.value.detail["message"]


def test_document_child_maps_public_errors_and_fails_closed(api):
    class BadFile(Exception):
        status = 415

    def run(handler):
        source = BytesIO(b'["text", [], [["a", 3]]]\nabc')
        header, data = api.document_child_request(source, Record(extract=handler), None)
        assert not data
        return json.loads(header)

    def bad(*args):
        raise BadFile("unsupported")

    assert run(lambda name, data: name + data.decode()) == ["json", "aabc"]
    assert run(bad) == ["error", ["unsupported", 415]]
    with pytest.raises(ZeroDivisionError):
        run(lambda *args: 1 / 0)


def test_queued_cancellation_releases_only_a_scan_still_needed_for_translation(api):
    row = dict(state="queued", scan_id="scan", has_source=False)
    finished = []
    for ready in (False, True):
        jobs = {"translation": object()}
        row["has_source"] = ready
        outcome = api.document_cancel_request(
            None, "translation", row, jobs, lambda *args: finished.append(args),
            ("stopped", "stopping"), True, HTTPException)
        assert outcome == ("cancelled", True, None if ready else "scan")
        assert not jobs
    assert finished == [("translation", "cancelled", "stopped")] * 2
    with pytest.raises(HTTPException) as failure:
        api.document_cancel_request(None, "scan", None, {}, None, ("", ""), False, HTTPException)
    assert failure.value.status_code == 404


def test_scan_translation_reads_only_after_view_is_ready_and_checks_text_budget(api):
    job = Record(id="t")
    saved = []

    def store(current, source, rows):
        assert current is job
        saved.append((source, len(rows)))

    words = "failed", "large"
    parts = lambda sid: None, lambda sid: "абв", store
    with pytest.raises(ValueError, match="large"):
        api.translation_read_scan(job, "s", parts, (2, 20), words, ValueError)
    with pytest.raises(ValueError, match="missing"):
        api.translation_read_scan(job, "s", (lambda sid: "missing", None, None), (3, 20), words, ValueError)
    assert saved == []
    assert api.translation_read_scan(job, "s", parts, (3, 20), words, ValueError) == (3, 1)
    assert saved == [("абв", 1)]


def test_photo_cancel_stops_the_whole_series_but_checks_owner_first(api):
    first = Record(user_id=7, state="done")
    last = Record(user_id=7, state="queued")
    first.series = [first, last]
    changed = []
    jobs = {"job": first}
    out = api.photo_cancel_series(8, "job", jobs, lambda: None, lambda *_: {"state": "gone"}, changed.append)
    assert out == {"state": "gone"} and not changed
    out = api.photo_cancel_series(7, "job", jobs, lambda: None, None, changed.append)
    assert out == {"state": "done"} and changed == [first, last]


def test_gateway_response_is_checked_before_decoding(api):
    gateway = Record(gateway_error=lambda reply, conn: "bad input", message=lambda reply: "")
    with pytest.raises(ValueError) as failure:
        api.photo_read_result(Record(status_code=422), None, gateway, None, False, ValueError)
    assert failure.value.args == ("http_422", "bad input")
    with pytest.raises(RuntimeError, match="карта занята"):
        api.scan_gateway_reply(Record(status_code=503), None, True, gateway, ("", ""),
                               (RuntimeError, ValueError, ValueError))


def test_dubbing_only_repeats_the_group_that_lost_numbering(api):
    cues = [(100 * i, 100 * i + 99, str(i)) for i in range(8)]
    plan = api.DubbingText(cues, "en")
    assert plan.current() == ("\n".join(f"[{i+1}] {i}" for i in range(6)), True)
    plan.append("\n".join(f"[{i+1}] answer{i}" for i in range(6)))
    assert plan.current() == ("[1] 6\n[2] 7", True)
    plan.append("[2] incomplete")
    assert plan.current() == ("6", False)
    with pytest.raises(ValueError):
        plan.finish()
    plan.append("six")
    assert plan.current() == ("7", False)
    plan.append("seven")
    assert plan.current() is None
    assert plan.finish() == [f"answer{i}" for i in range(6)] + ["six", "seven"]
    local = api.DubbingText(cues, "ru")
    assert local.current() is None and local.finish() == [str(i) for i in range(8)]


def test_dictation_resolution_checks_dialog_before_use_and_limits_are_cached(api):
    events = []
    conn = Record(kind="srvllm", base_url="https://example.test")

    def reject(uid, dialog, engine, *, chat_id):
        events.append((uid, dialog, engine, chat_id))
        raise HTTPException(409)

    with pytest.raises(HTTPException):
        api.dictation_source(6, 8, "chat", lambda *_: (conn, "model"), reject)
    assert events == [(6, 8, conn, "chat")]
    key, cached, fallback = api.speech_limit_lookup(
        conn, "model", lambda *_: {"max_audio_seconds": 55}, {}, (lambda: 7, 300), int, 120)
    assert (key, cached, fallback) == (None, 55, 120)
    with pytest.raises(ValueError, match="не вернула звук"):
        api.speech_sound(Record(content=b"{}", headers={"content-type": "application/json"}), "audio/wav", ValueError)


def test_disk_upload_checks_free_space_and_liveness_before_progress(api):
    def fail(status, code, message):
        raise HTTPException(status, code)

    budget = api.TransferBudget(7, 10)
    assert not api.disk_stage_chunk(budget, b"", None, None, fail)
    assert api.disk_stage_chunk(budget, b"abc", None, lambda _: Record(free=13), fail)
    with pytest.raises(HTTPException) as problem:
        api.disk_stage_chunk(budget, b"1234", None, lambda _: Record(free=13), fail)
    assert problem.value.status_code == 507
    progress = [9]
    request = Record(state=Record(digest="session", user=Record(id=4)))
    with pytest.raises(HTTPException) as problem:
        api.disk_stream_chunk(request, progress, 3, lambda *_: False, fail)
    assert problem.value.status_code == 423 and progress == [9]
    api.disk_stream_chunk(request, progress, 3, lambda *_: True, fail)
    assert progress == [12]


def test_disk_ticket_binds_account_and_selects_file_or_archive(api):
    downloads = {}
    row = dict(id=45, secret_enc=b"x")
    actions = api.DiskDownload, lambda n: str(n), lambda _: "stamp"
    for folder in (False, True):
        items = [(("item",), folder)]
        result = api.disk_store_download(downloads, 8, row, items, 10, actions, (60, 4))
        held = downloads[result["id"]]
        assert held.account == 45 and held.uid == 8 and held.connection == "stamp"
        stream, (mime, headers) = api.disk_stream_plan(
            held, row, None, lambda _: "auth", lambda: 15, (lambda *a: a[-1], lambda *a: a[-1]))
        assert stream == (items if folder else ("item",))
        assert mime == ("application/zip" if folder else "application/octet-stream")
        assert headers["X-Content-Type-Options"] == "nosniff"


def test_personal_ranges_and_inline_streams_reject_wrong_formats(api):
    def refuse(message, code="refused", status=502):
        return HTTPException(status, code)

    assert api.personal_request_range("bytes 0-5/6", 6, refuse) == (6, 6)
    with pytest.raises(HTTPException) as problem:
        api.personal_request_range("bytes 0-5/6", 5, refuse)
    assert problem.value.status_code == 413
    header = "bytes 0-524288/524289"
    headers, timeout = api.personal_chunk_request("a", header, {}, (524289, 524289),
                                                 {"max_upload": 900000}, 8, refuse)
    assert headers["Content-Range"] == header and timeout == 10
    encoded = Record(status_code=200, headers={"content-encoding": "gzip"})
    with pytest.raises(HTTPException):
        api.personal_stream_response(encoded, "a", "image/png", None, refuse, None)
    assert api.personal_utf8_preview(b"\xef\xbb\xbftext", refuse) == "text"
    with pytest.raises(HTTPException):
        api.personal_utf8_preview(b"\xff", refuse)


def test_personal_ticket_lookup_and_snapshot_revalidation_fail_closed(api):
    calls = []

    def gone():
        return HTTPException(404)

    with pytest.raises(HTTPException) as problem:
        api.personal_ticket_session(2, 1, "too-long", (2, 20), (None,) * 4, None, ((ValueError, TypeError), gone))
    assert problem.value.status_code == 404
    row = {"id": "link", "content_digest": "expected"}
    live = lambda lid, session: calls.append((lid, session))
    with pytest.raises(HTTPException):
        api.personal_snapshot_open(row, False, "wrong", str, "session", live, gone)
    assert not calls
    api.personal_snapshot_open(row, True, None, None, "session", live, gone)
    assert calls == [("link", "session")]
    ids, ips = set(), set()
    api.personal_open_slot((ids, ips), "link", "a", 3, {}, HTTPException)
    with pytest.raises(HTTPException) as problem:
        api.personal_open_slot((ids, ips), "other", "a", 3, {}, HTTPException)
    assert problem.value.status_code == 429 and problem.value.headers["Retry-After"] == "2"
    assert ids == {"link"} and ips == {"a"}


def test_recycle_only_removes_confirmed_group_members_and_counts_partial_groups(api):
    kind = object()
    members = ["a", "b"]

    def lookup(selected, uid, ident):
        assert (selected, uid, ident) == (kind, 1, "a")
        return list(members)

    held = api.recycle_confirmed_group(kind, 1, "a", lookup, HTTPException, {})
    members[:] = ["a", "new"]
    checks = []
    assert api.recycle_after_confirmation(kind, 1, "a", held, checks.append, lookup) == ["a"]
    assert checks == [1]
    assert api.recycle_outcome({"a", "b"}, {"a"}) == {"purged": 1, "left": 1}
    assert api.recycle_outcome({"b"}, set()) == {"purged": 1}
    assert api.cleanup_due(None, None, 10)
    assert api.cleanup_due({"at": 70}, lambda: 80, 10)
    assert not api.cleanup_due({"at": 71}, lambda: 80, 10)


def test_media_share_uses_the_remote_record_only_when_present(api):
    def remote(uid, ident):
        return {"id": ident} if ident == "remote" else None

    def output(row, *, with_chain=True):
        return row["id"], with_chain

    assert api.media_share_row(1, "remote", remote, output, None, True) == ("remote", False)
    assert api.media_share_row(1, "remote", remote, output, None, False) == ("remote", True)
    assert api.media_share_row(1, "local", remote, output, lambda u, i: (u, i), True) == (1, "local")
    request = Record(state=Record(user=Record(id=8)), headers={"range": "bytes=1-2"})
    assert api.media_viewer_access(1, "file", request, None) == (8, {"chat"})
    status, offset, length, headers = api.media_transfer_plan(request, 5, {"Cache-Control": "no-store"})
    assert (status, offset, length) == (206, 1, 2)
    assert headers["Content-Range"] == "bytes 1-2/5" and headers["Cache-Control"] == "no-store"


def test_tool_selection_is_disabled_by_default_and_releases_lock_after_error(api):
    from threading import Lock

    def failure(*args):
        assert lock.locked()
        raise ValueError()

    lock = Lock()
    tool = Record(select=failure)
    settings = 60, None, None
    assert api.workbench_tool("base", True, None, lock, tool, None, settings) == "base"
    with pytest.raises(ValueError):
        api.workbench_tool("base", True, "1", lock, tool, lambda: 10, settings)
    assert not lock.locked()


def test_pdf_child_and_local_reader_keep_the_scan_flag(api):
    local = Record(enabled=lambda: False)
    remote = Record(enabled=lambda: True, run=lambda kind, files: [[kind, files[0][1] == b"pdf"]])
    assert api.document_pdf_layers(b"pdf", False, remote, None, 40) == [("pdf_layer_pages", True)]
    assert api.document_pdf_layers(b"pdf", True, remote, None, 40) == [("pdf_scan_pages", True)]
    assert api.document_pdf_layers(b"pdf", True, local, lambda data, **kw: kw, 40) == {"scans": True, "threshold": 40}
