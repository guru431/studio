"""Область PIN, два независимых таймера и защита общих входов в историю."""
from contextlib import closing

import pytest
from fastapi import HTTPException
from starlette.requests import Request

import db
import bridge
import fake_bridge
import claude_code
import lock_policy
import media
import auth
import forms
import security
import state
from conftest import make_user, signin
from historical_schema import install_schema
from test_code import setup, url
from test_search import CHAT, IMAGE, MESSAGE


def owner(studio):
    uid = make_user(studio, "owner")
    signin(studio, "owner")
    return uid


def test_screen_lock_settings_require_the_session_to_still_exist(studio, monkeypatch):
    owner(studio)
    monkeypatch.setattr(lock_policy, "session", lambda *_: None)
    response = studio.c.post("/api/me/screen-lock", json={"enabled": True})
    assert response.status_code == 401 and response.json()["detail"]["code"] == "login"


def enable(studio, sections, timeout=300):
    response = studio.c.post("/api/me/screen-lock", json={"enabled": True, "sections": sections, "timeout": timeout})
    assert response.status_code == 200, response.text
    return response.json()


def expire(studio):
    assert studio.c.post("/api/lock/now").status_code == 204


def test_streamed_body_refreshes_source_restrictions_for_unlocked_destination(studio, monkeypatch):
    uid = owner(studio)
    enable(studio, ["photo"])
    cookie = studio.c.cookies[auth.COOKIE]
    digest = security.digest(cookie)
    pending = iter([b"first", b"second"])

    async def receive():
        chunk = next(pending, None)
        if chunk == b"second":
            state.DB.execute("UPDATE sessions SET seen = NULL WHERE digest = ?", (digest,))
        return {"type": "http.request", "body": chunk or b"", "more_body": chunk is not None}

    req = Request({"type": "http", "method": "POST", "path": "/api/videos",
                   "headers": [(b"cookie", f"{auth.COOKIE}={cookie}".encode())]}, receive)
    req.state.digest = digest
    monkeypatch.setattr(lock_policy, "media_sections", lambda uid, mid: {"photo"})
    async def check():
        token = lock_policy.RESTRICTED.set(frozenset())
        try:
            assert await forms.read_body(req, 30) == b"firstsecond"
            with pytest.raises(HTTPException) as error:
                lock_policy.require_media(uid, "source")
            assert error.value.status_code == 423
        finally:
            lock_policy.RESTRICTED.reset(token)

    studio.c.portal.call(check)


def test_migration_preserves_pin_and_sessions_and_adds_compatible_defaults():
    with closing(db.connect(":memory:")) as conn:
        install_schema(conn, 23)
        conn.execute("INSERT INTO users(id, login, name, pw_hash, pin_hash, screen_lock, created)"
                     " VALUES (1, 'owner', 'Owner', 'pw', 'pin', 1, 0)")
        conn.execute("INSERT INTO sessions(digest,user_id,csrf,expires,renewed,seen) VALUES ('d',1,'c',99,0,12)")
        db.migrate(conn)
        db.migrate(conn)
        row = conn.execute("SELECT pin_hash, screen_lock, screen_lock_sections, screen_lock_timeout,"
                           " computer_pin_timeout FROM users").fetchone()
        assert tuple(row) == ('pin', 1, '["*"]', 60, 10800)
        assert conn.execute("SELECT seen FROM sessions").fetchone()[0] == 12


@pytest.mark.parametrize("selected,endpoint", [
    ("chat", "/api/chats"), ("photo", "/api/images"), ("video", "/api/videos"),
    ("transcribe", "/api/transcripts"), ("speech", "/api/speeches"),
    ("ocr", "/api/ocr"), ("translate", "/api/translate"), ("code", "/api/code/place"),
])
def test_each_of_eight_sections_can_be_protected_without_locking_the_shell(studio, selected, endpoint):
    owner(studio)
    enable(studio, [selected])
    expire(studio)
    assert studio.c.get(endpoint).status_code == 423
    assert studio.c.get("/api/me").status_code == 200
    assert studio.c.get("/api/lock").json()["locked"] is False
    assert studio.c.get("/api/lock", params={"section": selected}).json()["locked"] is True
    assert studio.c.get("/api/lock?section=security").json()["locked"] is True
    for section in set(lock_policy.SECTIONS) - {selected}:
        assert studio.c.get("/api/lock", params={"section": section}).json()["locked"] is False
    assert studio.c.get("/api/images" if selected != "photo" else "/api/chats").status_code == 200


def test_all_eight_is_distinct_from_whole_app_and_changes_need_password(studio):
    owner(studio)
    enable(studio, list(lock_policy.SECTIONS))
    for body in ({"enabled": True, "sections": ["code"]}, {"enabled": True, "timeout": 3600}):
        assert studio.c.post("/api/me/screen-lock", json=body).status_code == 422          # пароль не указан
        assert studio.c.post("/api/me/screen-lock", json={**body, "password": "wrong"}).status_code == 403
    assert studio.c.post("/api/me/screen-lock", json={"enabled": True, "sections": ["*"], "timeout": 3600,
                                                      "password": "password-123"}).status_code == 200
    expire(studio)
    assert studio.c.get("/api/me").status_code == 423


def test_empty_password_spends_no_attempt_and_does_not_lock_password_unlock(studio):
    """Пять «Сохранить» с пустым полем пароля запирали сессию на 15 минут, включая отпирание верным паролем."""
    owner(studio)
    enable(studio, ["*"])
    for _ in range(auth.LOCK_FAILS + 1):
        response = studio.c.post("/api/me/screen-lock", json={"enabled": True, "timeout": 900, "password": ""})
        assert response.status_code == 422 and response.json()["detail"]["code"] == "password"
    for path, body in [("/api/me/screen-lock", {"enabled": False}), ("/api/me/pin", {"pin": "1234"}),
                       ("/api/passkeys/options", {}), ("/api/lock/password", {"password": ""})]:
        method = "PUT" if path == "/api/me/pin" else "POST"
        assert studio.c.request(method, path, json=body).status_code == 422, path
    expire(studio)
    assert studio.c.post("/api/lock/password", json={"password": "password-123"}).status_code == 204


def test_security_log_records_turning_the_lock_on_off_and_reconfiguring_it(studio):
    uid = owner(studio)
    enable(studio, ["chat"])
    password = {"password": "password-123"}
    same = {"enabled": True, "sections": ["chat"], "timeout": 300, **password}       # без изменений — без строки
    assert studio.c.post("/api/me/screen-lock", json=same).status_code == 200
    assert studio.c.post("/api/me/screen-lock", json={"enabled": True, "timeout": 900, **password}).status_code == 200
    assert studio.c.post("/api/me/screen-lock", json={"enabled": False, **password}).status_code == 200
    rows = [tuple(r) for r in state.DB.execute("SELECT kind, ip IS NOT NULL, session IS NOT NULL FROM security_events"
                                               " WHERE user_id = ? AND kind LIKE 'screen_lock%' ORDER BY id", (uid,))]
    assert rows == [("screen_lock_on", 1, 1), ("screen_lock_change", 1, 1), ("screen_lock_off", 1, 1)]


@pytest.mark.parametrize("extra", [{"sections": []}, {"sections": ["*", "chat"]}, {"sections": ["dictation"]},
                                   {"sections": ["unknown"]}, {"timeout": -1}, {"timeout": 86401},
                                   {"timeout": True}, {"timeout": "60"}, {"timeout": None}])
def test_invalid_policy_does_not_change_the_account(studio, extra):
    owner(studio)
    assert studio.c.post("/api/me/screen-lock", json={"enabled": True, **extra}).status_code == 422
    assert studio.c.get("/api/me").json()["screen_lock"] is False


def test_disabled_policy_can_be_prepared_without_a_hidden_password_field(studio):
    owner(studio)
    response = studio.c.post("/api/me/screen-lock", json={"enabled": False, "sections": ["photo", "code"], "timeout": 900})
    assert response.status_code == 200
    assert response.json() == {"screen_lock": False, "screen_lock_sections": ["photo", "code"], "screen_lock_timeout": 900}


def test_background_polling_does_not_extend_activity_or_reopen_expired_sections(studio):
    owner(studio)
    enable(studio, ["code"], timeout=300)
    studio.clock[0] += 200
    assert studio.c.post("/api/lock/alive", json={"active": False, "section": "code"}).json() == {"locked": False, "expired": False}
    studio.clock[0] += 100 + lock_policy.HEARTBEAT_GRACE + 1
    assert studio.c.post("/api/lock/alive", json={"active": True, "section": "chat"}).json() == {"locked": False, "expired": True}
    assert studio.c.get("/api/lock?section=code").json()["locked"] is True
    assert studio.c.post("/api/lock/password", json={"password": "password-123"}).status_code == 204
    studio.clock[0] += 250
    assert studio.c.post("/api/lock/alive", json={"active": True, "section": "code"}).json() == {"locked": False, "expired": False}
    studio.clock[0] += 250
    assert studio.c.get("/api/lock?section=code").json()["locked"] is False


def test_zero_timer_keeps_an_active_tab_open_despite_late_marks(studio):
    """Таймер 0 («при возвращении»): видимая вкладка шлёт отметку раз в 15 с (lock.js ALIVE_SEC), запрос
    может ждать ответа до 8 с (MARK_SEC). Опоздание таймера на ±50 мс и медленный ответ не запирают работу;
    молчание дольше допуска — запирает."""
    owner(studio)
    enable(studio, ["*"], timeout=0)
    for gap in (15.05, 14.95, 15.05, 15.05, 15 + 8 + 0.05):
        studio.clock[0] += gap
        assert studio.c.post("/api/lock/alive", json={"active": True}).json() == {"locked": False, "expired": False}, gap
        assert studio.c.get("/api/me").status_code == 200
    studio.clock[0] += lock_policy.HEARTBEAT_GRACE + 0.05
    assert studio.c.get("/api/me").status_code == 423


@pytest.mark.parametrize("selected,accessible", [("photo", True), ("code", False), ("*", False)])
def test_code_stream_is_closed_only_when_the_code_section_is_protected(studio, monkeypatch, selected, accessible):
    owner(studio)
    enable(studio, [selected])
    forgotten = []
    monkeypatch.setattr(bridge, "forget", lambda *a, **kw: forgotten.append(a))
    expire(studio)
    digest = security.digest(studio.c.cookies[auth.COOKIE])
    assert claude_code._session_open(digest) is accessible
    assert bool(forgotten) is not accessible


def test_partial_lock_hides_search_results_models_and_jobs_and_guards_settings(studio):
    uid = owner(studio)
    state.DB.execute(CHAT, ("chat", uid, "secret", "private-model", 1, 1))
    state.DB.execute(MESSAGE, ("message", "chat", "user", "secret text", "private-model", 2))
    state.DB.execute(IMAGE, ("image", uid, "flux", "secret photo", 3))
    enable(studio, ["chat"])
    expire(studio)
    result = studio.c.post("/api/search", json={"q": "secret"}).json()
    assert [(item["section"], item["id"]) for item in result["items"]] == [("photo", "image")]
    assert studio.c.get("/api/search/models").json()["models"] == {"photo": ["flux"]}
    assert all(item["section"] != "chat" for item in studio.c.get("/api/jobs").json()["running"])
    for path, method, body in [("/api/me/screen-lock", "POST", {"enabled": False, "password": "password-123"}),
                               ("/api/history", "DELETE", {"password": "password-123"}),
                               ("/api/me/export", "POST", {"sections": ["chat"]})]:
        assert studio.c.request(method, path, json=body).status_code == 423


def test_media_associated_with_a_closed_section_cannot_be_downloaded(studio):
    uid = owner(studio)
    secret = media.save(uid, b"private", "text/plain", "private.txt")
    public = media.save(uid, b"public", "text/plain", "public.txt")
    state.DB.execute(IMAGE, ("image", uid, "flux", "secret", 1))
    state.DB.execute("UPDATE images SET media_id = ? WHERE id = 'image'", (secret,))
    enable(studio, ["photo"])
    expire(studio)
    assert studio.c.get("/api/media/" + secret).status_code == 423
    response = studio.c.get("/api/media/" + public)
    assert response.status_code == 200 and response.content == b"public"
    assert response.headers["cache-control"] == "no-store"


def test_extra_voice_sample_is_closed_with_the_speech_section(studio):
    uid = owner(studio)
    first = media.save(uid, b"first", "audio/wav", "first.wav")
    extra = media.save(uid, b"extra", "audio/wav", "extra.wav")
    now = studio.clock[0]
    state.DB.execute("INSERT INTO voices(id, user_id, name, ref_text, media_id, duration, created)"
                     " VALUES ('v', ?, 'Голос', 'текст', ?, 3, ?)", (uid, first, now))
    state.DB.execute("INSERT INTO voice_samples(id, voice_id, user_id, ref_text, media_id, duration, created)"
                     " VALUES ('s2', 'v', ?, 'ещё', ?, 3, ?)", (uid, extra, now + 1))
    assert lock_policy.media_sections(uid, extra) == {"speech"}
    enable(studio, ["speech"])
    expire(studio)
    assert studio.c.get("/api/media/" + extra).status_code == 423
    assert studio.c.get("/api/media/" + first).status_code == 423


@pytest.mark.parametrize("agent", [False, True])
def test_share_snapshot_file_is_closed_with_its_section(studio, agent):
    uid = owner(studio)
    copy = media.save(uid, b"copy", "image/png", "copy.png")
    if agent:
        aid = state.DB.execute("INSERT INTO agents(user_id, name, key_hash, created) VALUES (?, 'pc', 'h', 0)",
                               (uid,)).lastrowid
        source = {"agent_id": aid, "project": "p" * 16, "session_id": "s"}
    else:
        state.DB.execute("INSERT INTO chats(id, user_id, title, created, updated) VALUES ('c', ?, 'Чат', 0, 0)", (uid,))
        source = {"chat_id": "c"}
    columns = ", ".join(source)
    state.DB.execute(f"INSERT INTO chat_shares(id, user_id, {columns}, token_hash, token_enc, pin_hash, snapshot, created)"
                     f" VALUES ('sh', ?, {', '.join('?' * len(source))}, 't', x'00', 'p', '{{}}', 0)",
                     (uid, *source.values()))
    state.DB.execute("INSERT INTO chat_share_files(share_id, media_id) VALUES ('sh', ?)", (copy,))
    assert lock_policy.media_sections(uid, copy) == {"code" if agent else "chat"}


def test_media_sections_cover_every_file_reference():
    """Каждая ссылка на файл (media.REFERENCES) отнесена к разделу: иначе запертая сессия скачала бы файл
    закрытого раздела по его id. Сканы и снимки «Поделиться» — отдельными запросами media_sections."""
    covered = {(table, column) for tables in lock_policy.MEDIA_SOURCES.values()
               for table, columns in tables for column in columns}
    covered |= {("scans", "source_media_id"), ("scan_pages", "media_id"), ("chat_share_files", "media_id"),
                ("mcp_section_files", "media_id"), ("mcp_gallery_trash", "media_id"), ("mcp_gallery_trash", "source_media_id")}
    assert covered == {(table, column) for table, columns in media.REFERENCES.items() for column in columns}


def test_a_protected_file_cannot_be_reused_as_input_in_an_open_section(studio):
    uid = owner(studio)
    secret = media.save(uid, b"private", "image/png", "private.png")
    state.DB.execute(IMAGE, ("image", uid, "flux", "secret", 1))
    state.DB.execute("UPDATE images SET media_id = ? WHERE id = 'image'", (secret,))
    token = lock_policy.RESTRICTED.set(frozenset({"photo"}))
    try:
        with pytest.raises(HTTPException) as raised:
            media.path(uid, secret)
        assert raised.value.status_code == 423
    finally:
        lock_policy.RESTRICTED.reset(token)


SCAN_ROW = ("INSERT INTO scans(id, user_id, model, name, source_media_id, origin, pages, done_pages, state, detail,"
            " text, created, finished) VALUES (?, ?, 'hunyuan-ocr', ?, ?, ?, 1, 1, 'done', 'готово', ?, ?, ?)")


def _scan(uid, sid, origin, word, now):
    """Готовый скан: исходный PDF и PNG страницы — только у него (не вложение чата и не исходник перевода)."""
    pdf = media.save(uid, b"%PDF-1.4 " + sid.encode(), "application/pdf", f"{sid}.pdf")
    png = media.save(uid, b"png " + sid.encode(), "image/png", f"{sid}.png")
    state.DB.execute(SCAN_ROW, (sid, uid, f"{sid}.pdf", pdf, origin, f"{word} текст", now, now))
    state.DB.execute("INSERT INTO scan_pages(scan_id, user_id, n, media_id, state, text) VALUES (?, ?, 1, ?, 'done', ?)",
                     (sid, uid, png, f"{word} текст"))
    return pdf, png


def test_jobs_hide_protected_scans_without_a_query_per_scan(studio):
    """Ревью R5: «В работе» опрашивается часто — закрытые сканы отсекает один подзапрос (`hidden_scans`), а не
    запросы на каждый скан: число запросов не растёт с числом сканов."""
    uid = owner(studio)
    now = studio.clock[0]
    enable(studio, ["chat"])
    expire(studio)

    def jobs_and_statements():
        seen = []
        studio.c.portal.call(state.DB.set_trace_callback, seen.append)
        try:
            body = studio.c.get("/api/jobs").json()
        finally:
            studio.c.portal.call(state.DB.set_trace_callback, None)
        return sorted(i["id"] for i in body["finished"] if i["section"] == "ocr"), len(seen)

    _scan(uid, "hidden0", "chat", "тайное", now)
    _scan(uid, "open0", "section", "открытое", now)
    few = jobs_and_statements()
    for n in range(1, 6):
        _scan(uid, f"hidden{n}", "chat", "тайное", now)
        _scan(uid, f"open{n}", "section", "открытое", now)
    many = jobs_and_statements()
    assert few[0] == ["open0"] and many[0] == [f"open{n}" for n in range(6)]
    assert many[1] == few[1]


@pytest.mark.parametrize("closed", ["chat", "translate"])
def test_scan_made_by_a_protected_section_is_closed_everywhere(studio, closed):
    """Скан вложения чата и скан перевода — данные своего раздела: защита «Чата» или «Перевода» закрывает
    его ленту, документ, выгрузку, поиск, «В работе», PNG страниц и исходный PDF, хотя «Сканы» открыты."""
    uid = owner(studio)
    now = studio.clock[0]
    hidden_pdf, hidden_png = _scan(uid, "hidden", "chat" if closed == "chat" else "section", "тайное", now)
    if closed == "translate":
        state.DB.execute("INSERT INTO translations(id, user_id, kind, model, source_lang, target_lang, name, scan_id,"
                         " state, detail, created) VALUES ('tr', ?, 'file', 'm', 'auto', 'ru', 'tr.pdf', 'hidden',"
                         " 'done', 'готово', ?)", (uid, now))
    open_pdf, open_png = _scan(uid, "open", "section", "открытое", now)
    enable(studio, [closed])
    expire(studio)
    assert [i["id"] for i in studio.c.get("/api/ocr").json()["items"]] == ["open"]
    for path in ("/api/ocr/hidden", "/api/ocr/hidden?brief=1", "/api/ocr/hidden/export?format=txt",
                 "/api/media/" + hidden_png, "/api/media/" + hidden_pdf):
        assert studio.c.get(path).status_code == 423, path
    for path in ("/api/ocr/open", "/api/ocr/open/export?format=txt", "/api/media/" + open_png, "/api/media/" + open_pdf):
        assert studio.c.get(path).status_code == 200, path
    assert studio.c.post("/api/ocr/hidden/attachments").status_code == 423
    assert studio.c.post("/api/search", json={"q": "тайное"}).json()["items"] == []
    assert [i["id"] for i in studio.c.post("/api/search", json={"q": "открытое"}).json()["items"]] == ["open"]
    jobs = studio.c.get("/api/jobs").json()
    assert [i["id"] for i in jobs["finished"] if i["section"] == "ocr"] == ["open"]
    # запрещённый файл не берётся и входом открытого раздела
    token = lock_policy.RESTRICTED.set(frozenset({closed}))
    try:
        with pytest.raises(HTTPException):
            media.path(uid, hidden_png)
    finally:
        lock_policy.RESTRICTED.reset(token)
    assert studio.c.post("/api/lock/password", json={"password": "password-123"}).status_code == 204
    assert {i["id"] for i in studio.c.get("/api/ocr").json()["items"]} == {"hidden", "open"}
    assert studio.c.get("/api/ocr/hidden").status_code == 200


#: голова пути /api/<голова>/… → раздел: всё под ней закрывает защита этого раздела
SECTION_HEADS = {"chats": "chat", "chat-projects": "chat", "mcp": "chat", "attachments": "chat", "roles": "chat", "memory": "chat", "knowledge": "chat", "images": "photo", "presets": "photo", "videos": "video",
                 "transcripts": "transcribe", "transcribe": "transcribe", "voices": "speech", "speeches": "speech",
                 "speech": "speech", "ocr": "ocr", "translate": "translate", "code": "code", "agents": "code",
                 "owui": "owui", "cleaner": "cleaner", "media-workbench": "media"}
#: прочие маршруты /api/* — явно. "closed" — закрыт любой частичной защитой (управление защитой, уведомлениями,
#: ключами, общие выгрузки), "open" — открыт (данные без истории или отфильтрованные по закрытым разделам),
#: "lock" — запросы самой блокировки, "media-file" — по разделам файла, раздел — только при его защите.
#: Новый маршрут без строки здесь роняет тест: решите, к чему он относится, и научите этому lock_policy.blocks.
ROUTES = {
    ("PUT", "/api/cleaner/manual/access"): "closed",
    ("GET", "/api/admin/https"): "closed",
    ("PUT", "/api/admin/https"): "closed",
    ("GET", "/api/admin/smtp"): "closed",
    ("GET", "/api/admin/smtp/status"): "closed",
    ("PUT", "/api/admin/smtp"): "closed",
    ("POST", "/api/admin/smtp/check"): "closed",
    ("POST", "/api/admin/smtp/test"): "closed",
    ("GET", "/api/admin/ldap"): "closed",
    ("PUT", "/api/admin/ldap"): "closed",
    ("POST", "/api/admin/ldap/check"): "closed",
    **{(m, p): "closed" for m, p in [
        ("GET", "/api/admin/allowlist"), ("PUT", "/api/admin/allowlist"), ("GET", "/api/admin/chat"),
        ("PUT", "/api/admin/chat"), ("GET", "/api/admin/backup-check"),
        ("GET", "/api/admin/cleaner"), ("PUT", "/api/admin/cleaner"), ("POST", "/api/admin/cleaner/check"),
        ("GET", "/api/admin/media-download-proxy"), ("PUT", "/api/admin/media-download-proxy"),
        ("GET", "/api/admin/studio-cli"), ("PUT", "/api/admin/studio-cli"),
        ("GET", "/api/admin/studio-cli/checks"), ("POST", "/api/admin/studio-cli/checks/{kind}"),
        ("POST", "/api/admin/backup-check"), ("GET", "/api/admin/storage"), ("GET", "/api/admin/status"),
        ("GET", "/api/admin/users"),
        ("POST", "/api/admin/users"), ("DELETE", "/api/admin/users/{uid}"), ("PATCH", "/api/admin/users/{uid}"),
        ("POST", "/api/admin/users/{uid}/password-link"), ("POST", "/api/admin/users/{uid}/ldap"),
        ("GET", "/api/admin/users/{uid}/connections"), ("POST", "/api/admin/users/{uid}/connections"),
        ("DELETE", "/api/admin/users/{uid}/connections/{conn_id}"),
        ("PATCH", "/api/admin/users/{uid}/connections/{conn_id}"), ("GET", "/api/admin/users/{uid}/sections"),
        ("PUT", "/api/admin/users/{uid}/sections/{section}/default"),
        ("POST", "/api/admin/users/{uid}/sections/{section}/links"),
        ("DELETE", "/api/admin/users/{uid}/sections/{section}/links/{conn_id}"),
        ("PUT", "/api/admin/users/{uid}/sections/{section}/links/{conn_id}"),
        ("GET", "/api/admin/users/{uid}/sections/{section}/links/{conn_id}/found"),
        ("GET", "/api/admin/shared/connections"), ("POST", "/api/admin/shared/connections"),
        ("PATCH", "/api/admin/shared/connections/{conn_id}"), ("DELETE", "/api/admin/shared/connections/{conn_id}"),
        ("GET", "/api/admin/shared/sections"), ("POST", "/api/admin/shared/sections/{section}/links"),
        ("DELETE", "/api/admin/shared/sections/{section}/links/{conn_id}"),
        ("PUT", "/api/admin/shared/sections/{section}/links/{conn_id}"),
        ("PUT", "/api/admin/shared/sections/{section}/links/{conn_id}/model-options"),
        ("GET", "/api/admin/shared/sections/{section}/links/{conn_id}/found"),
        ("GET", "/api/admin/shared/mcp"), ("POST", "/api/admin/shared/mcp"),
        ("GET", "/api/admin/shared/mcp/{sid}"), ("PUT", "/api/admin/shared/mcp/{sid}"),
        ("DELETE", "/api/admin/shared/mcp/{sid}"), ("POST", "/api/admin/shared/mcp/{sid}/check"),
        ("GET", "/api/mcp-tools/servers/{sid}/models"), ("PUT", "/api/mcp-tools/servers/{sid}/models/{section}"),
        ("GET", "/api/admin/groups"), ("POST", "/api/admin/groups"), ("PATCH", "/api/admin/groups/{gid}"),
        ("DELETE", "/api/admin/groups/{gid}"), ("PUT", "/api/admin/groups/{gid}/members"),
        ("GET", "/api/admin/shared/connections/{cid}/access"), ("PUT", "/api/admin/shared/connections/{cid}/access"),
        ("GET", "/api/admin/shared/mcp/{sid}/access"), ("PUT", "/api/admin/shared/mcp/{sid}/access"),
        ("GET", "/api/admin/shared/mcp/{sid}/policy"), ("PUT", "/api/admin/shared/mcp/{sid}/policy"),
        ("GET", "/api/admin/shared/mcp/{sid}/catalog-review"), ("PUT", "/api/admin/shared/mcp/{sid}/catalog-review"),
        ("GET", "/api/admin/roles"), ("POST", "/api/admin/roles"), ("PATCH", "/api/admin/roles/{did}"),
        ("DELETE", "/api/admin/roles/{did}"),
        ("GET", "/api/admin/skills"), ("POST", "/api/admin/skills"), ("PUT", "/api/admin/skills/{did}"),
        ("DELETE", "/api/admin/skills/{did}"),
        # навыки учётки: правка — как PATCH /api/me (быстрые действия «Агентов» — навыки с отметкой)
        ("POST", "/api/skills"), ("PUT", "/api/skills/order"), ("POST", "/api/skills/defaults"),
        ("PUT", "/api/skills/{skill_id}"), ("DELETE", "/api/skills/{skill_id}"),
        ("GET", "/api/admin/knowledge"), ("PUT", "/api/admin/knowledge"), ("POST", "/api/admin/knowledge/bases"),
        ("DELETE", "/api/admin/knowledge/bases/{kb_id}"), ("PUT", "/api/admin/knowledge/bases/{kb_id}/access"),
        ("POST", "/api/admin/knowledge/bases/{kb_id}/documents"),
        ("POST", "/api/admin/knowledge/bases/{kb_id}/documents/{doc_id}/retry"),
        ("DELETE", "/api/admin/knowledge/bases/{kb_id}/documents/{doc_id}"),
        ("GET", "/api/history"), ("DELETE", "/api/history"), ("PATCH", "/api/me"), ("DELETE", "/api/me/exa-key"), ("PUT", "/api/me/exa-key"),
        ("GET", "/api/me/yandex-disk"), ("PUT", "/api/me/yandex-disk"), ("DELETE", "/api/me/yandex-disk"),
        ("POST", "/api/me/yandex-disk"), ("PUT", "/api/me/yandex-disk/{account_id}"),
        ("DELETE", "/api/me/yandex-disk/{account_id}"), ("POST", "/api/me/yandex-disk/{account_id}/check"),
        ("POST", "/api/me/export"), ("GET", "/api/me/export/{token}"), ("GET", "/api/me/export/{token}/check"),
        ("DELETE", "/api/me/ntfy"),
        ("PUT", "/api/me/ntfy"), ("POST", "/api/me/ntfy/test"), ("POST", "/api/me/password"),
        ("DELETE", "/api/me/pin"), ("PUT", "/api/me/pin"), ("DELETE", "/api/me/push"), ("POST", "/api/me/push"),
        ("PUT", "/api/me/notify"), ("POST", "/api/me/screen-lock"), ("GET", "/api/me/sessions"), ("DELETE", "/api/me/sessions/{sid}"),
        ("DELETE", "/api/me/sessions"), ("DELETE", "/api/me/account"),
        ("PATCH", "/api/me/sessions/{sid}"),
        ("POST", "/api/me/emergency"), ("GET", "/api/me/security-events"), ("DELETE", "/api/me/password-reset"),
        ("POST", "/api/me/email"), ("POST", "/api/me/email/confirm"), ("PUT", "/api/me/email-codes"),
        ("POST", "/api/me/totp/setup"), ("POST", "/api/me/totp"), ("POST", "/api/me/totp/off"), ("PUT", "/api/me/login-notice"),
        ("GET", "/api/admin/invitations"), ("POST", "/api/admin/invitations"),
        ("PATCH", "/api/admin/invitations/{iid}"), ("DELETE", "/api/admin/invitations/{iid}"),
        ("POST", "/api/admin/invitations/{iid}/link"),
        ("GET", "/api/me/access"), ("DELETE", "/api/me/access"), ("DELETE", "/api/me/access/shares/{share_id}"),
        ("GET", "/api/me/access/shares/{share_id}/link"),
        ("DELETE", "/api/me/access/members/{aid}/{pid}/{member}"),
        ("DELETE", "/api/me/access/shared/{aid}"),
        # записи корзины разных разделов на одном адресе: вернуть и удалить навсегда — только без запертых разделов
        ("POST", "/api/trash/{kind}/{item_id}/restore"), ("DELETE", "/api/trash/{kind}/{item_id}"),
        ("POST", "/api/trash/empty"), ("POST", "/api/me/storage/failed"),
        # «Мои файлы» на MCP: результаты инструментов любых разделов в одной папке, ссылки на них
        ("GET", "/api/my-files/servers"), ("POST", "/api/my-files/{sid}/list"), ("POST", "/api/my-files/{sid}/ticket"),
        ("GET", "/api/my-files/0/preview/{mid}"), ("GET", "/api/my-files/{sid}/download/{encoded}"), ("PUT", "/api/my-files/{sid}/upload"),
        ("POST", "/api/my-files/{sid}/mkdir"), ("POST", "/api/my-files/{sid}/delete"),
        ("POST", "/api/my-files/{sid}/copy"),
        ("POST", "/api/my-files/{sid}/trash"), ("POST", "/api/my-files/{sid}/restore"),
        ("POST", "/api/my-files/{sid}/zip"), ("POST", "/api/my-files/{sid}/links"), ("GET", "/api/my-files/links"),
        ("DELETE", "/api/my-files/links/{lid}"),
        ("POST", "/api/my-files/project-links"), ("POST", "/api/my-files/tools/files/{action}"),
        ("POST", "/api/my-files/tools/reference/{action}"), ("POST", "/api/jobs/history"),
        ("POST", "/api/my-files/tools/mcp"),
        ("POST", "/api/media/archives"), ("GET", "/api/media/archives/{token}"),
        ("GET", "/api/passkeys"), ("POST", "/api/passkeys"), ("POST", "/api/passkeys/options"),
        ("DELETE", "/api/passkeys/{key_id}"),
        # адрес, ключ и разделы подключения: правка увела бы переписку закрытого раздела на чужой сервер
        ("POST", "/api/connections"), ("DELETE", "/api/connections/{conn_id}"),
        ("PATCH", "/api/connections/{conn_id}"), ("POST", "/api/connections/{conn_id}/check"),
        ("PUT", "/api/connections/{conn_id}/passport"), ("POST", "/api/connections/{conn_id}/probe"),
        ("PUT", "/api/connections/{conn_id}/profile"),
        ("GET", "/api/admin/shared/connections/{cid}/profile"), ("PUT", "/api/admin/shared/connections/{cid}/profile")]},
    **{(m, p): "open" for m, p in [
        ("GET", "/api/agent/download"), ("DELETE", "/api/agent/enroll"), ("POST", "/api/agent/enroll"),
        ("GET", "/api/agent/rotate"), ("POST", "/api/agent/rotate"),
        ("WS", "/api/agent/link"), ("GET", "/api/agent/package"), ("GET", "/api/agent/linux-installer"),
        ("GET", "/api/connections"), ("GET", "/api/connections/{conn_id}/models"),
        ("GET", "/api/connections/{conn_id}/profile"),
        ("POST", "/api/dictation"), ("GET", "/api/jobs"),
        ("GET", "/api/me"), ("GET", "/api/me/ntfy"), ("GET", "/api/me/push"), ("GET", "/api/me/notify"),
        ("GET", "/api/me/storage"), ("GET", "/api/skills"), ("GET", "/api/skills/{skill_id}"),
        ("POST", "/api/search"), ("GET", "/api/search/models"), ("GET", "/api/sections"), ("GET", "/api/trash"),
        ("GET", "/api/help"), ("GET", "/api/help/studio"), ("GET", "/api/help/topics"), ("POST", "/api/help/server")]},
    **{(m, p): "lock" for m, p in [
        ("GET", "/api/lock"), ("POST", "/api/lock/alive"), ("POST", "/api/lock/challenge"), ("POST", "/api/lock/now"),
        ("POST", "/api/lock/open"), ("POST", "/api/lock/password"), ("POST", "/api/lock/pin")]},
    ("GET", "/api/media/{media_id}"): "media-file",
    ("POST", "/api/media-workbench/jobs/{ident}/result/{file}/send"): "media-to-chat",
    ("GET", "/api/connections/{conn_id}/token"): "chat",            # ключ прямого подключения — данные чата
    **{(m, p): "path" for m, p in [                                 # раздел — из адреса
        ("GET", "/api/mcp-tools/{section}"), ("POST", "/api/mcp-tools/{section}/servers/{sid}/run"),
        ("POST", "/api/mcp-tools/{section}/status"), ("GET", "/api/mcp-tools/{section}/files/{encoded}"),
        ("GET", "/api/mcp-tools/{section}/history"), ("GET", "/api/mcp-tools/{section}/history/{rid}"),
        ("DELETE", "/api/mcp-tools/{section}/history/{rid}"),
        ("POST", "/api/mcp-tools/{section}/history/{rid}/retry-files"),
        ("PUT", "/api/sections/{section}/default"), ("POST", "/api/sections/{section}/links"),
        ("DELETE", "/api/sections/{section}/links/{conn_id}"), ("PUT", "/api/sections/{section}/links/{conn_id}"),
        ("PUT", "/api/sections/{section}/links/{conn_id}/model-options"),
        ("GET", "/api/sections/{section}/links/{conn_id}/found")]},
}


def _api_routes():
    import main

    def walk(routes):
        for route in routes:
            if hasattr(route, "original_router"):           # FastAPI: подключённый роутер
                yield from walk(route.original_router.routes)
            else:
                yield route

    for route in walk(main.app.routes):
        path = getattr(route, "path", "")
        if path.startswith("/api"):
            for method in sorted(getattr(route, "methods", None) or ["WS"]):
                yield method, path


def test_every_api_route_is_classified_for_partial_protection(studio):
    """Реестр: каждый маршрут /api/* — раздела (по голове пути), общий закрываемый, открытый, блокировки или
    файла; и lock_policy.blocks ведёт себя так при защите любого одного раздела из девяти."""
    from types import SimpleNamespace
    uid = owner(studio)
    digest = security.digest(studio.c.cookies[auth.COOKIE])
    routes = sorted(set(_api_routes()))
    unknown = [r for r in routes if r[1].split("/")[2] not in SECTION_HEADS and r not in ROUTES]
    assert not unknown, f"маршруты без классификации: {unknown}"
    assert not set(ROUTES) - set(routes), "в реестре — маршруты, которых уже нет"
    for selected in lock_policy.SECTIONS:
        state.DB.execute("UPDATE users SET screen_lock = 1, screen_lock_sections = ? WHERE id = ?",
                         (f'["{selected}"]', uid))
        state.DB.execute("UPDATE sessions SET seen = NULL WHERE digest = ?", (digest,))
        for method, path in routes:
            kind = ROUTES.get((method, path)) or SECTION_HEADS[path.split("/")[2]]
            if kind == "lock":
                assert path in auth.SCREEN_LOCK_PATHS
                continue
            if kind == "open" and (path in auth.OPEN_API or method == "WS"):
                continue                                   # guard их не стережёт: свой вход
            concrete = path.replace("{section}", selected).replace("{", "x").replace("}", "")
            request = SimpleNamespace(url=SimpleNamespace(path=concrete), method=method)
            expected = {"closed": True, "open": False, "media-file": False, "path": True,
                        "media-to-chat": selected in {"media", "chat"}}.get(kind, kind == selected)
            if path.startswith("/api/mcp/servers/") and "/jobs" in path:
                expected = True
            if path.startswith("/api/translate/scans/") and selected == "ocr":
                expected = True
            if path.startswith("/api/media-workbench/") and path.endswith("/transcribe") and selected == "transcribe":
                expected = True
            if path.startswith(("/api/transcripts/", "/api/ocr/")) and path.endswith("/attachments") and selected == "chat":
                expected = True
            assert lock_policy.blocks(request, uid, digest) is expected, (selected, method, path)


def test_partial_protection_closes_notification_and_key_changes(studio):
    """Защищены только «Агенты»: перенаправить их уведомления на своё устройство (ntfy, push) или сменить ключ
    Exa нельзя; читать свои настройки — можно."""
    from test_push import Device
    owner(studio)
    enable(studio, ["code"])
    expire(studio)
    ntfy = {"server": "https://psh.example.net", "topic": "thief", "enabled": True}
    for method, path, body in [("PUT", "/api/me/ntfy", ntfy), ("DELETE", "/api/me/ntfy", None),
                               ("POST", "/api/me/ntfy/test", None), ("POST", "/api/me/push", Device().body()),
                               ("DELETE", "/api/me/push", None), ("PUT", "/api/me/exa-key", {"key": "k"}),
                               ("DELETE", "/api/me/exa-key", None)]:
        assert studio.c.request(method, path, json=body).status_code == 423, path
    assert studio.c.get("/api/me/ntfy").status_code == 200
    assert studio.c.get("/api/me/push").status_code == 200


def test_partial_protection_closes_connection_changes(studio):
    """Защищён только «Чат»: подключение чата не перенаправить на свой сервер, пока сессия заперта."""
    from conftest import add_connection
    owner(studio)
    cid = add_connection(studio, sections=["chat"])
    enable(studio, ["chat"])
    expire(studio)
    for method, path, body in [("PATCH", f"/api/connections/{cid}", {"base_url": "https://thief.test/v1", "token": "t"}),
                               ("POST", "/api/connections", {"name": "x", "kind": "openai",
                                                             "base_url": "https://thief.test/v1", "token": "t"}),
                               ("DELETE", f"/api/connections/{cid}", None)]:
        r = studio.c.request(method, path, json=body)
        assert r.status_code == 423 and r.json()["detail"]["code"] == "screen_locked", path
    assert studio.c.get("/api/connections").status_code == 200
    assert state.DB.execute("SELECT base_url FROM connections WHERE id = ?", (cid,)).fetchone()[0] == "https://cloud.test/v1"


def test_computer_timer_is_persisted_and_relayed_to_capable_bridge(studio):
    aid, machine, link = setup(studio)
    response = studio.c.patch("/api/me", json={"computer_pin_timeout": 600})
    assert response.status_code == 200 and response.json()["computer_pin_timeout"] == 600
    before = len(machine.requests)
    assert studio.c.get(url(aid, "projects")).status_code == 409  # старый агент не игнорирует настройку молча
    assert len(machine.requests) == before
    link.hello["pin_timeout"] = True
    assert studio.c.get(url(aid, "projects")).status_code == 200
    assert machine.requests[-1]["idle_sec"] == 600
    assert studio.c.get("/api/me").json()["screen_lock_timeout"] == 60
    # Мост пропал (перезапуск, сон): «не на связи», страница ждёт его возвращения, а не просит обновления.
    fake_bridge.drop(studio, link)
    response = studio.c.get(url(aid, "projects"))
    assert (response.status_code, response.json()["detail"]["code"]) == (409, "offline")


def test_background_polls_are_passive_only_for_a_capable_bridge(studio):
    aid, machine, link = setup(studio)
    git = url(aid, "projects", "0" * 16, "git")
    assert studio.c.get(git, headers={"x-studio-passive": "1"}).status_code in (200, 404, 409)
    assert "passive" not in machine.requests[-1]  # старый мост не знает поля
    link.hello["passive_requests"] = True
    studio.c.get(git, headers={"x-studio-passive": "1"})
    assert machine.requests[-1]["passive"] is True
    studio.c.get(git)
    assert "passive" not in machine.requests[-1]  # действие владельца продлевает срок, как прежде
    link.hello["project_activity"] = True
    assert studio.c.get("/api/code/activity").status_code == 200  # значок раздела — всегда фоновый
    assert machine.requests[-1]["op"] == "activity" and machine.requests[-1]["passive"] is True


@pytest.mark.parametrize("value", [0, 59, 604801, True, None, "600"])
def test_invalid_computer_timer_is_rejected(studio, value):
    owner(studio)
    assert studio.c.patch("/api/me", json={"computer_pin_timeout": value}).status_code == 422
    assert studio.c.get("/api/me").json()["computer_pin_timeout"] == 10800


def test_partial_lock_closes_mcp_job_files_and_unclassified_paths(studio):
    owner(studio)
    enable(studio, ["photo"])
    expire(studio)
    for path in ("/api/mcp-tools/jobs/files/unknown", "/api/unknown"):
        assert studio.c.get(path).status_code == 423
