"""Сверка серверных сценариев независимо на расширении и эталоне."""
from contextlib import closing
from io import BytesIO, StringIO
from string import Formatter
from types import SimpleNamespace
from zoneinfo import ZoneInfo
import zipfile

from cryptography.fernet import Fernet
from fastapi import HTTPException
import pytest

import auth
import db
from studio_native import core, reference


@pytest.fixture(params=[reference] if core is reference else [reference, core])
def engine(request):
    return request.param


def test_workspace_uses_only_current_grants_without_per_tab_queries(engine, schema_db):
    with closing(db.connect(":memory:")) as conn:
        conn.deserialize(schema_db)
        conn.executemany("INSERT INTO users(id, login, name, pw_hash, created, disabled) VALUES (?, ?, 'n', 'x', 1, ?)",
                         [(1, "member", 0), (2, "owner", 0), (3, "disabled", 1)])
        conn.executemany("INSERT INTO agents(id, user_id, platform, name, key_hash, created) VALUES (?, ?, ?, 'n', ?, 1)",
                         [(1, 1, "android", "one"), (2, 2, None, "two"), (3, 2, "android", "three"), (4, 3, None, "four")])
        conn.execute("INSERT INTO code_place(user_id, panel_id, agent_id, project, pinned_projects)"
                     """ VALUES (1, 2, 2, 'old', '[{"aid":2,"pid":"live"},{"aid":3,"pid":"live"}]')""")
        conn.execute("INSERT INTO code_tabs(user_id, agent_id, project, touched) VALUES (1, 1, 'mine', 2)")
        for aid, pid, expires in [(2, "live", 11), (2, "old", 10), (3, "live", None), (4, "live", None)]:
            conn.execute("INSERT INTO project_members(agent_id, project, user_id, created, expires) VALUES (?, ?, 1, 1, ?)",
                         (aid, pid, expires))
            conn.execute("INSERT INTO code_member_tabs(user_id, agent_id, project, touched) VALUES (1, ?, ?, 3)", (aid, pid))
        statements = []
        conn.set_trace_callback(statements.append)
        view = engine.workspace_snapshot(conn, 1, 10)
        assert view["panel"] == 2 and view["place"] is None
        assert view["pins"] == [{"aid": 2, "pid": "live"}]
        assert [(p["aid"], p["pid"]) for p in view["projects"]] == [(2, "live"), (1, "mine")]
        if engine is not reference:
            assert len(statements) == 3
        expired = engine.workspace_snapshot(conn, 1, 11)
        assert expired["panel"] is None and "pins" not in expired
        assert [p["pid"] for p in expired["projects"]] == ["mine"]


@pytest.mark.parametrize(("day", "hours"), [("2026-03-29", 23), ("2026-10-25", 25)])
def test_end_of_local_day_accounts_for_clock_change(engine, day, hours):
    start, end = engine.search_interval(day, day, ZoneInfo("Europe/Berlin"), (2000, 2100), "years", HTTPException)
    assert end - start == 3600 * hours
    with pytest.raises(HTTPException) as caught:
        engine.search_interval(None, "2026-02-29", ZoneInfo("UTC"), (2000, 2100), "years", HTTPException)
    assert caught.value.status_code == 422


def test_archive_reads_one_page_at_a_time_and_keeps_source_checks(engine):
    seen = []

    def pages(table, uid):
        for index in (1, 2):
            seen.append((table, uid, index))
            yield [{"n": index}]

    def unrequested(*_):
        pytest.fail("unselected source was read")

    tables = {"ocr": ("scans", lambda uid, rows, files: rows), "photo": ("images", unrequested)}
    galleries = {"ocr": ("extras", "sql", unrequested, ())}
    index = engine.ArchiveIndex(1, {}, unrequested)
    rows = engine.ArchiveRecords(None, 1, ("ocr",), index, (tables, galleries, {"scans"}),
                                 (unrequested, unrequested, pages, lambda *_: iter(()), unrequested))
    assert seen == []
    assert next(rows) == ("scans/0001.json", [{"n": 1}], None, None, "scans")
    assert seen == [("scans", 1, 1)]
    assert list(rows) == [("scans/0002.json", [{"n": 2}], None, None, "scans")]
    assert list(rows) == []


def test_archive_rechecks_protected_file_before_header(engine):
    row = {"id": "m", "size": 7, "created": 10}
    files = engine.ArchiveIndex(1, {}, lambda *_: False)
    paths = {"m": "files/m.txt"}
    out = SimpleNamespace(entry=lambda *fields: fields)
    args = (1, files, row, paths, out)
    assert engine.archive_file_header(*args, (5, 7), lambda *_: True) is None
    assert engine.archive_file_header(*args, (5, 6), lambda *_: False) is None
    assert engine.archive_file_header(*args, (5, 7), lambda *_: False) == ("files/m.txt", 10, 5, 7)


def test_device_enrollment_requires_totp_before_email(engine):
    called = []
    account = SimpleNamespace(has_email=lambda _: True, bridge_code=lambda *a, **k: called.append("email"))
    factor = SimpleNamespace(enabled=lambda _: True, verify=lambda *a: called.append(a) or True)
    services = account, factor, lambda *args: HTTPException(args[1], args[2]), HTTPException
    with pytest.raises(HTTPException) as exc:
        engine.enrollment_needs_email(None, 1, None, "ip", "", services)
    assert exc.value.detail["code"] == "totp_code"
    assert not engine.enrollment_needs_email(None, 1, None, "ip", "123456", services)
    assert called == [(1, "123456", "bridge", "ip")]
    with pytest.raises(HTTPException) as exc:
        engine.enrollment_needs_email(None, 1, {"user_id": 2}, "ip", "123456", services)
    assert exc.value.status_code == 401 and len(called) == 1


def test_operator_login_normalization_and_password_length(engine):
    values = {"STUDIO_ADMIN_PASSWORD": "👋" * 8, "STUDIO_ADMIN_LOGIN": "\x1c Owner \x1d"}
    assert engine.operator_admin_input(values, auth.LOGIN_RE, 8, str) == ("owner", "👋" * 8, None)
    with pytest.raises(ValueError, match="короче"):
        engine.operator_admin_input(values, auth.LOGIN_RE, 9, str)


def test_package_rejects_replaced_zip_with_unexpected_length(engine, tmp_path):
    path = tmp_path / "package.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("studio_agent/__init__.py", '__version__ = "1.2.3"')
    size = path.stat().st_size
    for wrong in (size - 1, size + 1):
        with pytest.raises(ValueError, match="size"):
            engine.desktop_package_info(path, wrong)


def test_prompt_save_and_cli_keep_version_and_omit_bom(engine, tmp_path):
    rules = {"sample": (("lang",), ("lang",))}
    root = tmp_path / "catalogue"

    def save(name, value):
        return engine.prompt_save(name, value, rules, lambda: root, Formatter().parse, lambda _: "token")

    def command(action, version=None):
        args = SimpleNamespace(name="sample", action=action, version=version)
        stream = SimpleNamespace(buffer=BytesIO("\ufeffЯзык {lang}".encode()))
        return engine.prompt_command(args, rules, lambda: root, (save, stream, pytest.fail))

    assert command("set") == ["00000001"]
    assert command("show") == ["Язык {lang}"]
    assert command("reset") == ["00000002"]
    assert "-Язык {lang}" in command("diff", "00000001")[0]
    assert command("restore", "00000001") == ["00000003"]
    assert command("history") == ["00000001", "00000002", "00000003"]
    assert command("show") == ["Язык {lang}"]


def test_operator_checks_restore_target_before_record_and_does_not_read_input(engine, tmp_path):
    database = tmp_path / "live.db"
    database.touch()
    cfg = SimpleNamespace(db_path=database, media_dir=tmp_path)
    argv = ["rehearse-restore", "newest", "--record"]
    with pytest.raises(ValueError, match="separate"):
        engine.operator_command(argv, None, lambda: cfg, lambda _: database, pytest.fail)
    backup = tmp_path / "snapshot.db"
    backup.touch()
    command, args = engine.operator_command(argv, None, lambda: cfg, lambda _: backup, pytest.fail)
    assert (command, args) == ("rehearse-restore", (backup, database))
    assert engine.operator_command(["verify-backup", "file"], None, pytest.fail, pytest.fail, pytest.fail) == (
        "verify-backup", (["file"],))
    assert engine.operator_command(["create-admin", "unexpected"], None, pytest.fail, pytest.fail, pytest.fail) == (
        None, ())


def test_rotation_keeps_storage_type_and_rejects_non_utf8(engine):
    before, after = Fernet(Fernet.generate_key()), Fernet(Fernet.generate_key())
    rotate = engine.RotationCipher(before, after)
    token = before.encrypt("данные".encode())
    for data in (token, token.decode()):
        changed = rotate(data)
        assert type(changed) is type(data)
        assert after.decrypt(changed.encode() if isinstance(changed, str) else changed).decode() == "данные"
    with pytest.raises(UnicodeDecodeError):
        rotate(before.encrypt(b"\xff"))


def test_rehearsal_checks_cookie_and_content_after_a_transient_health_failure(engine):
    events = []
    meta = {"ok": False, "stage": "startup"}
    credentials = ("account", "temporary", "sample")
    expected = ("https://studio.example.com", "sid", b"sample")

    def get(path):
        if not events:
            events.append(path)
            raise ConnectionError
        events.append(path)
        return SimpleNamespace(json=lambda: {"status": "ok"}, content=b"sample", status_code=200)

    def post(path, *, data, headers):
        assert path == "/login" and headers == {"Origin": expected[0]}
        assert data == {"login": credentials[0], "password": credentials[1]}
        events.append(path)
        return SimpleNamespace(status_code=303, cookies={"sid": "test"})

    web = SimpleNamespace(poll=lambda: None)
    client = SimpleNamespace(get=get, post=post)
    services = lambda: 5, events.append, ConnectionError
    assert engine.rehearsal_probe(web, client, meta, credentials, expected, services)
    assert events == ["/health", 0.1, "/health", "/login", "/api/media/sample"]
    assert meta == {"ok": False, "stage": "file"}
    assert not engine.rehearsal_probe(web, client, meta, credentials, (*expected[:2], b"different"), services)
    client.post = lambda *_a, **_kw: SimpleNamespace(status_code=303, cookies={})
    assert not engine.rehearsal_probe(web, client, meta, credentials, expected, services)
    assert meta["stage"] == "login" and events[-1] == "/health"


def test_bridge_stale_completion_and_disconnect_do_not_need_a_request(engine):
    link = SimpleNamespace(agent_id=1)
    assert engine.bridge_reconnected(link, {"items": []}, ({1: object()}, {}), ({}, {}),
                                      (pytest.fail,) * 4, pytest.fail, (50, 60)) is None
    with pytest.raises(ConnectionError) as caught:
        engine.bridge_socket_frame({"type": "websocket.disconnect"}, link, (100, 50, 10), ConnectionError, ValueError)
    assert caught.value.args == (1000,)


def test_snapshot_failed_publish_never_rotates_and_drops_local_copy(engine, tmp_path):
    database = tmp_path / "live.db"
    with closing(db.connect(database)) as conn:
        conn.execute("CREATE TABLE sample(id INTEGER)")
    cfg = SimpleNamespace(db_path=database, media_dir=tmp_path)
    mount = lambda *_a, **_kw: SimpleNamespace(returncode=0, stdout="ext4")
    with pytest.raises(OSError):
        engine.snapshot_folder(cfg, True, mount)
    folder = engine.snapshot_folder(cfg, False, pytest.fail)
    folder.mkdir()
    previous = folder / "studio-20260101.db"
    previous.write_bytes(b"old")
    output, errors = StringIO(), StringIO()
    attempted = []

    def publish(local, target):
        assert local.is_file() and target == previous
        attempted.append(local)
        raise OSError("private path")

    operations = lambda _: folder, publish, pytest.fail
    assert engine.snapshot_daily(cfg, previous.name, operations, output, errors) == 1
    assert len(attempted) == 1 and not attempted[0].exists()
    assert previous.read_bytes() == b"old"
    assert output.getvalue() == "" and errors.getvalue() == "копия базы не сделана (OSError)\n"


def test_bridge_capability_requires_boolean_and_turn_receipt_matches(engine):
    link = SimpleNamespace(hello={"history_images": 1, "android_v1": True, "pi": {"features": ["steer"]}})

    def refuse(status, code, message):
        return HTTPException(status, {"code": code, "message": message})

    engine.workspace_require_feature(link, "pi", "steer", refuse)
    with pytest.raises(HTTPException) as exc:
        engine.workspace_require_feature(link, None, "history_images", refuse)
    assert exc.value.detail["code"] == "unsupported"
    with pytest.raises(HTTPException) as exc:
        engine.workspace_check_turn(link, {"studio_turn": "a"}, {"turn": "b"}, refuse)
    assert exc.value.detail["code"] == "conflict"
    engine.workspace_check_turn(link, {"studio_turn": "a"}, {"turn": "a"}, refuse)
