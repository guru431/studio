"""Web Push раздела «Claude Code» (app/push.py): ключ VAPID в базе шифром, шифрование RFC 8291 (aes128gcm),
подпись VAPID ES256, подписка устройства на сессию, поводы из `bridge.deliver` — только без наблюдателей чата."""
import asyncio
import base64
import dataclasses
import hashlib
import hmac
import json
import logging
import os
from types import SimpleNamespace

import httpx
import pytest
import bridge
from cryptography.exceptions import InvalidSignature
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

import images
import ocr
import push
import security
import speeches
import state
import transcripts
import translate
import videos
from conftest import T0, make_user, signin
from fake_bridge import FakeMachine, connect, drop, emit, enroll, pid
from test_chat import events_of

A = "0f8e2a52-5d0e-4b8e-9a51-2f3c4d5e6f70"
ALPHA = pid("alpha")
FCM = "https://fcm.googleapis.com/fcm/send/abc-endpoint-secret"


def b64(text: str) -> bytes:
    """base64url из RFC (пробелы переноса строк убраны)."""
    text = "".join(text.split())
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def test_encrypt_matches_rfc8291_appendix_a():
    # RFC 8291, Appendix A (входы) и раздел 5 (итог, на который ссылается Appendix A) — дословно
    plaintext = b64("V2hlbiBJIGdyb3cgdXAsIEkgd2FudCB0byBiZSBhIHdhdGVybWVsb24")
    as_private = b64("yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw")
    ua_public = b64("BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV- JvLexhqUzORcx aOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4")
    salt = b64("DGv6ra1nlYgDCS1FRnbzlw")
    auth_secret = b64("BTBZMqHH6r4Tts7J_aSIgg")
    result = ("DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27ml"
              "mlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A_yl95bQpu6cVPT"
              "pK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexSgSxsj_Qulcy4a-fN")
    assert plaintext == b"When I grow up, I want to be a watermelon"
    key = ec.derive_private_key(int.from_bytes(as_private, "big"), ec.SECP256R1())
    out = push.encrypt(plaintext, ua_public, auth_secret, salt=salt, private=key)
    assert out == push.unb64u(result)
    assert len(out) == 144                       # Content-Length 145 в примере RFC — с переводом строки
    assert push.b64u(b"\xfb\xff") == "-_8" and push.unb64u("-_8=") == push.unb64u("-_8") == b"\xfb\xff"


def test_vapid_header_is_a_valid_es256_jwt(studio):
    header = push.vapid_header("https://fcm.googleapis.com/fcm/send/x")
    scheme, rest = header.split(" ", 1)
    parts = dict(p.split("=", 1) for p in rest.split(", "))
    assert scheme == "vapid" and set(parts) == {"t", "k"} and parts["k"] == push.public_key()
    head, claims, sig = parts["t"].split(".")
    assert json.loads(push.unb64u(head)) == {"typ": "JWT", "alg": "ES256"}
    assert json.loads(push.unb64u(claims)) == {"aud": "https://fcm.googleapis.com", "exp": int(T0) + 43200,
                                               "sub": "https://testserver"}
    raw = push.unb64u(sig)
    assert len(raw) == 64
    public = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), push.unb64u(parts["k"]))
    der = encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big"))
    public.verify(der, f"{head}.{claims}".encode(), ec.ECDSA(hashes.SHA256()))
    try:
        public.verify(der, f"{head}.{claims}x".encode(), ec.ECDSA(hashes.SHA256()))
        raise AssertionError("подпись сошлась с чужим текстом")
    except InvalidSignature:
        pass
    assert len(push.unb64u(push.public_key())) == 65 and push.unb64u(push.public_key())[0] == 4
    assert push.JWT_SEC == 12 * 3600 and push.TTL_SEC == 3600 and push.ENDPOINT_MAX == 1024


class Device:
    """Браузер с подпиской: своя пара P-256 и auth — тест расшифрует то, что прислала служба."""

    def __init__(self, endpoint: str = FCM):
        self.endpoint = endpoint
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.public = self.key.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
        self.auth = os.urandom(16)

    def body(self) -> dict:
        return {"endpoint": self.endpoint, "keys": {"p256dh": push.b64u(self.public), "auth": push.b64u(self.auth)}}

    def decrypt(self, data: bytes) -> dict:
        """Обратный ход RFC 8291: ECDH своим закрытым ключом с ключом из заголовка записи."""
        salt, rs, idlen = data[:16], int.from_bytes(data[16:20], "big"), data[20]
        as_pub, cipher = data[21:21 + idlen], data[21 + idlen:]
        assert rs == 4096 and idlen == 65
        shared = self.key.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), as_pub))
        mac = lambda k, m: hmac.new(k, m, hashlib.sha256).digest()           # noqa: E731
        ikm = mac(mac(self.auth, shared), b"WebPush: info\x00" + self.public + as_pub + b"\x01")
        prk = mac(salt, ikm)
        cek = mac(prk, b"Content-Encoding: aes128gcm\x00\x01")[:16]
        nonce = mac(prk, b"Content-Encoding: nonce\x00\x01")[:12]
        plain = AESGCM(cek).decrypt(nonce, cipher, None)
        assert plain.endswith(b"\x02")
        return json.loads(plain[:-1])


def subs() -> list[dict]:
    return [dict(r) for r in state.DB.execute("SELECT endpoint, user_id, digest FROM push_subs ORDER BY created")]


def settle(s) -> None:
    """Дождаться фоновых отправок push (`push.TASKS`)."""
    async def wait():
        while push.TASKS:
            await asyncio.gather(*list(push.TASKS), return_exceptions=True)
            await asyncio.sleep(0)  # gather(done) can finish before the TASKS.discard callback runs.
    s.c.portal.call(wait)


def test_vapid_key_is_stored_encrypted_and_replaced_when_unreadable(studio, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    make_user(studio, "owner")
    signin(studio, "owner")
    assert studio.c.post("/api/me/push", json=Device().body()).status_code == 204
    key = push.vapid_key()
    raw = key.private_numbers().private_value.to_bytes(32, "big")
    [stored] = state.DB.execute("SELECT value FROM settings WHERE key = 'vapid'").fetchone()
    assert push.b64u(raw) not in stored and raw.hex() not in stored
    assert security.decrypt(stored.encode()) == push.b64u(raw)
    push.KEY = None
    assert push.vapid_key().private_numbers() == key.private_numbers()        # из базы — тот же
    assert len(subs()) == 1
    monkeypatch.setattr(state, "CFG", dataclasses.replace(state.CFG, data_key=Fernet.generate_key().decode()))
    push.KEY = None
    fresh = push.vapid_key()
    assert fresh.private_numbers() != key.private_numbers()
    assert subs() == []
    assert "push: ключ VAPID заменён, подписки сброшены" in caplog.text
    [stored] = state.DB.execute("SELECT value FROM settings WHERE key = 'vapid'").fetchone()
    assert security.decrypt(stored.encode()) == push.b64u(fresh.private_numbers().private_value.to_bytes(32, "big"))
    assert studio.c.get("/api/me/push").json() == {"key": push.public_key(), "subscribed": False, "endpoint": None}


def test_only_known_push_hosts_are_accepted(studio):
    make_user(studio, "owner")
    signin(studio, "owner")
    for bad in ("http://fcm.googleapis.com/x", "https://fcm.googleapis.com.evil.io/x",
                "https://evil.io/fcm.googleapis.com", "https://u@fcm.googleapis.com/x",
                "https://fcm.googleapis.com:8443/x", "https://10.77.1.10/x", "https://push.apple.com/x",
                "https://fcm.googleapis.com/" + "x" * push.ENDPOINT_MAX, "https://fcm.googleapis.com/a b",
                "fcm.googleapis.com/x", ""):
        r = studio.c.post("/api/me/push", json=Device(bad).body())
        assert (r.status_code, r.json()["detail"]) == (
            422, {"code": "endpoint", "message": "адрес не известной службы push"}), bad
    for good in ("https://fcm.googleapis.com/fcm/send/a", "https://web.push.apple.com/b",
                 "https://updates.push.services.mozilla.com/wpush/v2/c", "https://db5p.notify.windows.com/w/?token=d"):
        r = studio.c.post("/api/me/push", json=Device(good).body())
        assert (r.status_code, r.content) == (204, b""), good
    d = Device("https://fcm.googleapis.com/fcm/send/keys")
    off_curve = b"\x04" + b"\x01" * 64
    for keys in ({"p256dh": push.b64u(d.public[1:]), "auth": push.b64u(d.auth)},
                 {"p256dh": push.b64u(b"\x02" + d.public[1:]), "auth": push.b64u(d.auth)},
                 {"p256dh": push.b64u(off_curve), "auth": push.b64u(d.auth)},
                 {"p256dh": push.b64u(d.public), "auth": push.b64u(d.auth[:15])},
                 {"p256dh": push.b64u(d.public), "auth": "не base64!"},
                 {"p256dh": "%%%", "auth": push.b64u(d.auth)}):
        r = studio.c.post("/api/me/push", json={"endpoint": d.endpoint, "keys": keys})
        assert (r.status_code, r.json()["detail"]) == (422, {"code": "keys", "message": "неверные ключи подписки"}), keys
    # подписка у сессии одна: каждая принятая заменяла прежнюю
    assert [r["endpoint"] for r in subs()] == ["https://db5p.notify.windows.com/w/?token=d"]


def test_subscription_lives_with_its_session(studio):
    uid = make_user(studio, "owner")
    signin(studio, "owner")
    first, second = Device(), Device("https://web.push.apple.com/second")
    assert studio.c.get("/api/me/push").json() == {"key": push.public_key(), "subscribed": False, "endpoint": None}
    assert studio.c.post("/api/me/push", json=first.body()).status_code == 204
    assert studio.c.get("/api/me/push").json()["subscribed"] is True
    [row] = subs()
    old_digest = row["digest"]
    studio.c.cookies.clear()
    signin(studio, "owner")                          # другая сессия того же браузера-учётки; прежняя жива
    assert studio.c.get("/api/me/push").json()["subscribed"] is False
    assert studio.c.post("/api/me/push", json=second.body()).status_code == 204
    assert studio.c.delete("/api/me/push").status_code == 204
    assert [r["endpoint"] for r in subs()] == [first.endpoint]          # только свои подписки сессии
    assert studio.c.post("/api/me/push", json=first.body()).status_code == 204   # адрес переходит этой сессии
    [row] = subs()
    assert row["digest"] != old_digest and row["user_id"] == uid
    assert studio.c.get("/api/me/push").json()["subscribed"] is True
    assert studio.c.post("/logout", follow_redirects=False).status_code == 303
    assert subs() == []


def test_page_can_tell_a_stale_subscription_and_replace_it_after_unlock(studio):
    """IDEAS «Сессии учётки», хвост: под частичной защитой pushsubscriptionchange не может сменить подписку (POST
    закрыт — 423, иначе запертая сессия увела бы уведомления), но GET отдаёт признак адреса — страница после отпирания
    видит, что он не тот, что у браузера, и отправляет новую. Сам адрес наружу не уходит."""
    uid = make_user(studio, "owner")
    signin(studio, "owner")
    old, new = Device(), Device("https://web.push.apple.com/renewed")
    assert studio.c.post("/api/me/push", json=old.body()).status_code == 204
    answer = studio.c.get("/api/me/push").json()
    assert answer["endpoint"] == hashlib.sha256(old.endpoint.encode()).hexdigest()[:16]
    assert old.endpoint not in str(answer)
    state.DB.execute("UPDATE users SET screen_lock = 1, screen_lock_sections = '[\"code\"]' WHERE id = ?", (uid,))
    state.DB.execute("UPDATE sessions SET seen = 0")
    assert studio.c.post("/api/me/push", json=new.body()).status_code == 423
    assert studio.c.get("/api/me/push").json()["endpoint"] == answer["endpoint"]     # сверка доступна и запертой
    state.DB.execute("UPDATE sessions SET seen = ?", (studio.clock[0],))           # отперли
    assert studio.c.post("/api/me/push", json=new.body()).status_code == 204
    assert studio.c.get("/api/me/push").json()["endpoint"] == hashlib.sha256(new.endpoint.encode()).hexdigest()[:16]


def test_notify_sends_an_encrypted_payload_and_forgets_gone_subscriptions(studio):
    uid = make_user(studio, "owner")
    signin(studio, "owner")
    d = Device()
    assert studio.c.post("/api/me/push", json=d.body()).status_code == 204
    studio.c.portal.call(push.notify, uid, "Рабочий ПК: вопрос", f"code/1/{ALPHA}/{A}", f"code-{A}")
    [req] = studio.gw.push_requests
    assert str(req.url) == d.endpoint and req.method == "POST"
    h = req.headers
    assert (h["ttl"], h["urgency"], h["content-encoding"], h["content-type"]) == (
        "3600", "high", "aes128gcm", "application/octet-stream")
    assert h["authorization"].startswith("vapid t=") and h["authorization"].endswith(f", k={push.public_key()}")
    assert d.decrypt(req.content) == {"title": "Агенты", "body": "Рабочий ПК: вопрос",
                                      "href": f"code/1/{ALPHA}/{A}", "tag": f"code-{A}"}
    assert studio.gw.requests == []                  # мимо шлюза
    studio.gw.push_status = 500
    studio.c.portal.call(push.notify, uid, "x", "code", "t")
    assert len(subs()) == 1                          # прочий отказ подписку не снимает
    for gone in (410, 404):
        assert studio.c.post("/api/me/push", json=d.body()).status_code == 204
        studio.gw.push_status = gone
        studio.c.portal.call(push.notify, uid, "x", "code", "t")
        assert subs() == []
    other = make_user(studio, "other")
    studio.c.portal.call(push.notify, other, "x", "code", "t")     # подписок нет — запросов нет
    assert len(studio.gw.push_requests) == 4


@pytest.mark.parametrize("revocation", ["expiry", "disabled"])
def test_notifications_skip_revoked_sessions_without_a_device_request(studio, revocation):
    from test_jobs import image

    uid = make_user(studio, "owner")
    signin(studio, "owner")
    device = Device()
    assert studio.c.post("/api/me/push", json=device.body()).status_code == 204
    aid, _ = enroll(studio)
    link = connect(studio, aid, FakeMachine({"alpha": {}}))
    if revocation == "expiry":
        state.DB.execute("UPDATE sessions SET expires = ?", (studio.clock[0] - 1,))
    else:
        state.DB.execute("UPDATE users SET disabled = 1 WHERE id = ?", (uid,))
    assert len(subs()) == 1  # no later HTTP request or cascade has removed it
    emit(studio, link, ALPHA, A, {"k": "done", "status": "done"})
    image(uid, "finished")
    state.DB.execute("UPDATE images SET state = 'done', finished = ? WHERE id = 'finished'", (T0,))
    studio.c.portal.call(push.job_finished, "images", "finished")
    settle(studio)
    assert studio.gw.push_requests == []


def test_notification_rechecks_eligibility_after_waiting_for_another_device(studio, monkeypatch):
    uid = make_user(studio, "owner")
    for suffix in ("first", "second"):
        studio.c.cookies.clear()
        signin(studio, "owner")
        assert studio.c.post("/api/me/push", json=Device(FCM + suffix).body()).status_code == 204
    original = state.HTTP.post

    async def revoke_after_first(*args, **kwargs):
        response = await original(*args, **kwargs)
        state.DB.execute("UPDATE users SET disabled = 1 WHERE id = ?", (uid,))
        return response

    monkeypatch.setattr(state.HTTP, "post", revoke_after_first)
    studio.c.portal.call(push.notify, uid, "done", "code", "t")
    assert len(studio.gw.push_requests) == 1


@pytest.mark.parametrize("table, section, done, error", [
    ("images", "photo", "картинка готова", "картинка не получилась"),
    ("videos", "video", "ролик готов", "ролик не получился"),
    ("transcripts", "transcribe", "расшифровка готова", "расшифровка не получилась"),
    ("scans", "ocr", "распознавание готово", "распознавание не получилось"),
    ("translations", "translate", "перевод готов", "перевод не получился"),
    ("speeches", "speech", "озвучка готова", "озвучка не получилась"),
])
def test_finished_jobs_push_once_to_the_owner_without_content(studio, table, section, done, error):
    """Настоящие точки сохранения итога: успех/ошибка — один push, отмена/чужое — тишина."""
    from test_jobs import image, scan, speech, transcript, translation, video

    uid = make_user(studio, "owner")
    other = make_user(studio, "other")
    signin(studio, "owner")
    device = Device()
    assert studio.c.post("/api/me/push", json=device.body()).status_code == 204
    assert studio.c.get("/api/jobs").json()["push"] is True
    prepare = {"images": image, "videos": video, "transcripts": transcript,
               "scans": scan, "translations": translation, "speeches": speech}[table]

    def finish(item_id, outcome):
        job = SimpleNamespace(id=item_id, kind="generation", state=outcome, detail="секретный текст",
                              seed=1, media_id=None, finished_at=T0)
        if table == "images":
            images._store(job)
        elif table == "videos":
            videos._settle(item_id, outcome, job.detail)
        elif table == "transcripts":
            transcripts._finish(item_id, outcome, job.detail)
        elif table == "scans":
            ocr._finish(item_id, outcome, job.detail)
        elif table == "translations":
            translate._finish(item_id, outcome, job.detail)
        else:
            speeches._finish(item_id, outcome, job.detail)

    for suffix, owner, outcome in (("done", uid, "done"), ("error", uid, "failed" if table == "videos" else "error"),
                                    ("cancel", uid, "cancelled"), ("other", other, "done")):
        item_id = f"{section}-{suffix}"
        prepare(owner, item_id)
        studio.c.portal.call(finish, item_id, outcome)
        studio.c.portal.call(finish, item_id, outcome)  # повторное сохранение — без второго push
    settle(studio)
    assert [device.decrypt(r.content) for r in studio.gw.push_requests] == [
        {"title": "Студия", "body": words, "href": f"{section}?id={section}-{suffix}", "tag": f"{section}-{suffix}"}
        for suffix, words in (("done", done), ("error", error))]
    # Подписка другой сессии той же учётки не выключает локальные уведомления этой сессии.
    studio.c.cookies.clear()
    signin(studio, "owner")
    assert studio.c.get("/api/jobs").json()["push"] is False


def test_finished_jobs_skip_a_session_whose_page_is_on_screen(studio):
    """FINDINGS 06:F6: готовность задания не шлётся сессии, чья страница сейчас на экране (опрос /api/jobs visible=1);
    ушла с экрана (visible=0) или отметка устарела — шлётся. Прочие уведомления (`quiet` нет) — как раньше."""
    from test_jobs import image

    uid = make_user(studio, "owner")
    signin(studio, "owner")
    device = Device()
    assert studio.c.post("/api/me/push", json=device.body()).status_code == 204

    def finish(item_id):
        image(uid, item_id, state_="done", finished=T0)
        studio.c.portal.call(push.job_finished, "images", item_id)
        settle(studio)

    assert studio.c.get("/api/jobs?visible=1").status_code == 200
    finish("seen")
    assert studio.gw.push_requests == []
    studio.c.portal.call(push.notify_later, uid, "Рабочий ПК: вопрос", "code", "t")   # не готовность задания
    settle(studio)
    assert len(studio.gw.push_requests) == 1
    studio.clock[0] += push.SCREEN_SEC                                             # телефон заснул без visible=0
    finish("asleep")
    assert device.decrypt(studio.gw.push_requests[-1].content)["tag"] == "asleep"
    assert studio.c.get("/api/jobs?visible=1").status_code == 200
    assert studio.c.get("/api/jobs?visible=0").status_code == 200                  # страницу скрыли
    finish("hidden")
    assert [device.decrypt(r.content)["tag"] for r in studio.gw.push_requests] == ["t", "asleep", "hidden"]


def test_trashed_job_and_chat_do_not_push(studio):
    """Запись в корзине (`deleted`): ни готовность задания (`push.job_finished`), ни ответ чата
    (`push.chat_answered`) уведомления не шлют; та же запись вне корзины — шлёт."""
    from conftest import add_gateway
    from test_chat import new_chat
    from test_jobs import image

    add_gateway(studio)
    device = Device()
    assert studio.c.post("/api/me/push", json=device.body()).status_code == 204
    cid = new_chat(studio)
    uid = state.DB.execute("SELECT user_id FROM chats WHERE id = ?", (cid,)).fetchone()[0]
    image(uid, "trashed", state_="done", finished=T0)
    state.DB.execute("UPDATE images SET deleted = ? WHERE id = 'trashed'", (T0,))
    state.DB.execute("UPDATE chats SET deleted = ? WHERE id = ?", (T0, cid))
    studio.c.portal.call(push.job_finished, "images", "trashed")
    studio.c.portal.call(push.chat_answered, uid, cid, "m-trashed", True)
    settle(studio)
    assert studio.gw.push_requests == []

    state.DB.execute("UPDATE images SET deleted = NULL WHERE id = 'trashed'")
    state.DB.execute("UPDATE chats SET deleted = NULL WHERE id = ?", (cid,))
    studio.c.portal.call(push.job_finished, "images", "trashed")
    studio.c.portal.call(push.chat_answered, uid, cid, "m-back", True)
    settle(studio)
    assert sorted(device.decrypt(r.content)["tag"] for r in studio.gw.push_requests) == ["m-back", "trashed"]


def test_scan_of_a_chat_attachment_does_not_push(studio):
    """FINDINGS 06:F5: скан вложения чата — часть хода; о нём говорит ответ чата, а не «распознавание готово»."""
    from test_jobs import scan

    uid = make_user(studio, "owner")
    signin(studio, "owner")
    device = Device()
    assert studio.c.post("/api/me/push", json=device.body()).status_code == 204
    scan(uid, "s-chat")
    state.DB.execute("UPDATE scans SET origin = 'chat' WHERE id = 's-chat'")
    studio.c.portal.call(ocr._finish, "s-chat", "done", "готово")
    settle(studio)
    assert studio.gw.push_requests == []


def test_done_scan_without_a_readable_page_is_announced_as_failed(studio, monkeypatch):
    """«Готовый» документ, где все страницы не распознаны (`ocr._readable` — 409 empty): push и ntfy говорят
    «не получилось», ссылка — та же, «Готово за час» — ошибка; документ, где прочитана хоть одна страница, — «готово»."""
    from test_jobs import scan

    uid = make_user(studio, "owner")
    signin(studio, "owner")
    device = Device()
    assert studio.c.post("/api/me/push", json=device.body()).status_code == 204
    sent = []

    async def fake_ntfy(user_id, body, href, **kwargs):
        sent.append((body, href))
    monkeypatch.setattr(push.ntfy, "notify", fake_ntfy)
    for sid, pages in (("s-none", ("failed", "failed")), ("s-some", ("failed", "done"))):
        scan(uid, sid)
        state.DB.executemany("INSERT INTO scan_pages(scan_id, user_id, n, state) VALUES (?, ?, ?, ?)",
                             [(sid, uid, n, page) for n, page in enumerate(pages)])
        studio.c.portal.call(ocr._finish, sid, "done", "готово")
    settle(studio)
    failed, ready = push.JOB_NOTICES["scans"][2], push.JOB_NOTICES["scans"][1]
    assert [(device.decrypt(r.content)["body"], device.decrypt(r.content)["href"]) for r in studio.gw.push_requests] == [
        (failed["ru"], "ocr?id=s-none"), (ready["ru"], "ocr?id=s-some")]
    assert sent == [(failed, "ocr?id=s-none"), (ready, "ocr?id=s-some")]
    # «Готово за час» (jobs._ocr) называет его так же: неудача со словами push, а не «готово»
    rows = {j["id"]: (j["state"], j["detail"]) for j in studio.c.get("/api/jobs").json()["finished"]}
    assert rows["s-none"] == ("error", failed["ru"]) and rows["s-some"][0] == "done"


def test_server_chat_answer_pushes_and_lands_in_ready_within_the_hour(studio):
    """FINDINGS 06:F5: ответ через сервер (рассуждение, очередь за картой) — как задание раздела: «ответ готов» в
    диалог, строка «Готово за час»; страница на экране — без push; «стоп» — без всего."""
    from conftest import add_gateway
    from test_chat import new_chat, turn, sse

    add_gateway(studio)
    device = Device()
    assert studio.c.post("/api/me/push", json=device.body()).status_code == 204
    cid = new_chat(studio)
    sse(turn(studio, cid))
    settle(studio)
    [sent] = [device.decrypt(r.content) for r in studio.gw.push_requests]
    assert sent["title"] == "Студия" and sent["body"] == "ответ готов" and sent["href"] == f"chat/{cid}"
    ready = studio.c.get("/api/jobs").json()["finished"]
    assert [(i["section"], i["state"], i["href"]) for i in ready] == [("chat", "done", f"chat/{cid}")]
    assert ready[0]["title"].startswith("Ответ · ")
    assert studio.c.get("/api/jobs?visible=1").status_code == 200
    sse(turn(studio, cid, "Ещё"))
    settle(studio)
    assert len(studio.gw.push_requests) == 1 and len(studio.c.get("/api/jobs").json()["finished"]) == 2
    assert studio.c.delete(f"/api/chats/{cid}").status_code == 204          # удалённый диалог — без строк
    assert studio.c.get("/api/jobs").json()["finished"] == []


def test_cards_and_ends_push_only_without_watchers(studio):
    make_user(studio, "owner")
    aid, _ = enroll(studio)
    signin(studio, "owner")
    d = Device()
    assert studio.c.post("/api/me/push", json=d.body()).status_code == 204
    m = FakeMachine({"alpha": {"files": {}, "git": None, "chats": {
        A: {"title": "Чат", "created": 1, "modified": 1, "tag": "studio", "messages": []}}}})
    link = connect(studio, aid, m)
    assert studio.c.post(f"/api/code/agents/{aid}/open", json={"pin": None}).status_code == 204
    ask = {"k": "ask", "request_id": "r1", "kind": "permission", "tool": "Bash", "input": {"command": "ls"},
           "always": False}
    emit(studio, link, ALPHA, A, ask)
    settle(studio)
    [req] = studio.gw.push_requests
    assert d.decrypt(req.content) == {"title": "Агенты", "body": "Рабочий ПК: ждёт подтверждения",
                                      "href": f"code/{aid}/{ALPHA}/{A}", "tag": f"code-{A}"}
    # ход идёт и карточку смотрит открытый поток: push не нужен
    m.script = [{"k": "text", "text": "При"}, ask]
    chat = f"/api/code/agents/{aid}/projects/{ALPHA}/chats/{A}"
    with studio.c.stream("POST", chat + "/turn", json={"text": "Привет"}) as r:
        events = events_of(r.iter_lines())
        assert [next(events)[0] for _ in range(3)] == ["turn", "text", "ask"]
    with studio.c.stream("GET", chat + "/live") as r:
        events = events_of(r.iter_lines())
        assert next(events)[0] == "snapshot"
        emit(studio, link, ALPHA, A, ask, {"k": "done", "status": "done"})
        assert [e for e, _ in events] == ["ask", "done"]
    settle(studio)
    assert len(studio.gw.push_requests) == 1
    question = {"k": "ask", "request_id": "q1", "kind": "question", "questions": []}
    emit(studio, link, ALPHA, A, {"k": "text", "text": "x"}, question, {"k": "done", "status": "stopped"},
         {"k": "done", "status": "error", "message": "сбой"}, {"k": "done", "status": "done"})
    settle(studio)
    assert [d.decrypt(r.content)["body"] for r in studio.gw.push_requests[1:]] == [
        "Рабочий ПК: вопрос", "Рабочий ПК: ход прерван", "Рабочий ПК: ошибка", "Рабочий ПК: ход окончен"]
    queue = {"k": "queue", "items": [{"text": "секрет-очереди"}], "paused": True}
    before = len(studio.gw.push_requests)
    emit(studio, link, ALPHA, A, queue, {**queue, "waiting": True})
    settle(studio)
    assert [d.decrypt(r.content)["body"] for r in studio.gw.push_requests[before:]] == ["Рабочий ПК: очередь ждёт вас"]


def test_agent_push_includes_project_name_and_no_chat_content(studio, caplog):
    make_user(studio, "owner")
    aid, _ = enroll(studio)
    signin(studio, "owner")
    device = Device()
    assert studio.c.post("/api/me/push", json=device.body()).status_code == 204
    link = connect(studio, aid, FakeMachine({"alpha": {}}))
    for event in ({"k": "ask", "kind": "question", "questions": ["private-question"]},
                  {"k": "done", "status": "done", "message": "private-answer"}):
        studio.c.portal.call(bridge.deliver, link, {"t": "ev", "project": ALPHA, "project_name": "private-project",
                                                   "chat": A, "e": event})
    settle(studio)
    messages = [device.decrypt(req.content) for req in studio.gw.push_requests]
    assert [message["body"] for message in messages] == ["Рабочий ПК · private-project: вопрос",
                                                         "Рабочий ПК · private-project: ход окончен"]
    assert all(message["href"] == f"code/{aid}/{ALPHA}/{A}" for message in messages)
    assert "private-question" not in json.dumps(messages) and "private-answer" not in json.dumps(messages)
    assert "private-project" not in caplog.text
    studio.c.portal.call(bridge.deliver, link, {"t": "ev", "project": ALPHA, "project_name": "../outside",
                                               "chat": A, "e": {"k": "done", "status": "error"}})
    settle(studio)
    assert device.decrypt(studio.gw.push_requests[-1].content)["body"] == "Рабочий ПК: ошибка"


def test_push_log_holds_no_endpoint(studio, caplog):
    caplog.set_level(logging.DEBUG)
    uid = make_user(studio, "owner")
    signin(studio, "owner")
    d = Device("https://fcm.googleapis.com/fcm/send/секрет-адреса-7319")
    assert studio.c.post("/api/me/push", json=d.body()).status_code == 204
    studio.gw.push_status = 500
    studio.c.portal.call(push.notify, uid, "Рабочий ПК: вопрос", "code/1", "code-1")
    studio.gw.push_raise = httpx.ConnectError
    studio.c.portal.call(push.notify, uid, "Рабочий ПК: вопрос", "code/1", "code-1")
    studio.gw.push_raise, studio.gw.push_status = None, 410
    studio.c.portal.call(push.notify, uid, "Рабочий ПК: вопрос", "code/1", "code-1")
    assert studio.c.post("/api/me/push", json=d.body()).status_code == 204
    assert studio.c.delete("/api/me/push").status_code == 204
    text = caplog.text
    assert "push: ответ 500" in text and "push: сбой сети" in text
    for secret in ("fcm.googleapis.com", "секрет-адреса", "7319", d.body()["keys"]["p256dh"],
                   d.body()["keys"]["auth"], "Рабочий ПК", "вопрос"):
        assert secret not in text, secret


def test_notifications_follow_the_interface_language_of_each_subscription(studio):
    """Решение владельца 2026-11-19: push — на языке интерфейса устройства. Сервер языка страницы не знает:
    страница передаёт его при подписке и после смены языка (`PATCH /api/me` `notify_lang`); служебный работник
    языка не знает — переподписка сохраняет прежний язык сессии. Пользовательские имена не переводятся."""
    from test_jobs import image

    uid = make_user(studio, "owner")
    signin(studio, "owner")
    ru = Device()
    assert studio.c.post("/api/me/push", json=ru.body()).status_code == 204       # прежняя страница — без языка
    assert studio.c.get("/api/me").json()["notify_langs"] == ["ru"]
    studio.c.cookies.clear()
    signin(studio, "owner")
    en = Device("https://web.push.apple.com/english")
    assert studio.c.post("/api/me/push", json={**en.body(), "lang": "de"}).status_code == 422
    assert studio.c.post("/api/me/push", json={**en.body(), "lang": "en"}).status_code == 204
    assert studio.c.get("/api/me").json()["notify_langs"] == ["en"]
    aid, _ = enroll(studio)
    link = connect(studio, aid, FakeMachine({"alpha": {}}))
    studio.c.portal.call(bridge.deliver, link, {"t": "ev", "project": ALPHA, "project_name": "Проект",
                                               "chat": A, "e": {"k": "done", "status": "done"}})
    settle(studio)
    image(uid, "finished")
    state.DB.execute("UPDATE images SET state = 'done', finished = ? WHERE id = 'finished'", (T0,))
    studio.c.portal.call(push.job_finished, "images", "finished")
    settle(studio)
    got = {}
    for req in studio.gw.push_requests:
        device = ru if str(req.url) == ru.endpoint else en
        message = device.decrypt(req.content)
        got.setdefault(device.endpoint, []).append((message["title"], message["body"]))
    assert got[ru.endpoint] == [("Агенты", "Рабочий ПК · Проект: ход окончен"), ("Студия", "картинка готова")]
    assert got[en.endpoint] == [("Agents", "Рабочий ПК · Проект: turn completed"), ("Studio", "image ready")]
    # служебный работник переподписывает без языка — язык сессии остаётся английским
    renewed = Device("https://web.push.apple.com/renewed")
    assert studio.c.post("/api/me/push", json=renewed.body()).status_code == 204
    assert state.DB.execute("SELECT lang FROM push_subs WHERE endpoint = ?", (renewed.endpoint,)).fetchone()[0] == "en"
    # смена языка интерфейса: страница при запуске сверяет `notify_langs` и правит только свою сессию
    assert studio.c.patch("/api/me", json={"notify_lang": "fr"}).status_code == 422
    answer = studio.c.patch("/api/me", json={"notify_lang": "ru"})
    assert answer.status_code == 200 and answer.json()["notify_langs"] == ["ru"]
    studio.c.portal.call(push.notify, uid, {"ru": "русский", "en": "english"}, "code", "t")
    assert [renewed.decrypt(r.content)["body"] for r in studio.gw.push_requests[-2:]
            if str(r.url) == renewed.endpoint] == ["русский"]


def got(studio, devices: dict, start: int = 0) -> list[tuple[str, str]]:
    """(устройство, метка) push-запросов начиная со `start`: адрес — какое устройство, расшифровка — его ключом."""
    by = {d.endpoint: (name, d) for name, d in devices.items()}
    return sorted((by[str(r.url)][0], by[str(r.url)][1].decrypt(r.content)["tag"])
                  for r in studio.gw.push_requests[start:])


def test_device_choice_mutes_kinds_and_quiet_hours_per_session(studio):
    """IDEAS 06:I6: «О чём уведомлять» — у сессии (телефон и компьютер отдельно): снятый вид и тихие часы по поясу
    учётки (и через полночь) глушат push этого устройства, другому — как прежде."""
    from test_jobs import image

    uid = make_user(studio, "owner")
    signin(studio, "owner")
    assert studio.c.get("/api/me/notify").json() == {"off": [], "quiet_from": None, "quiet_to": None,
                                                     "remind": 30, "timezone": "Europe/Moscow"}
    for bad in ({"off": ["chat"], "remind": 30}, {"off": [], "remind": 15}, {"off": [], "quiet_from": "22:00", "remind": 30},
                {"off": [], "quiet_from": "22:00", "quiet_to": "22:00", "remind": 30},
                {"off": [], "quiet_from": "24:00", "quiet_to": "08:00", "remind": 30}):
        assert studio.c.put("/api/me/notify", json=bad).status_code == 422, bad
    phone, laptop = Device(), Device("https://web.push.apple.com/laptop")
    devices = {"phone": phone, "laptop": laptop}
    assert studio.c.post("/api/me/push", json=phone.body()).status_code == 204
    r = studio.c.put("/api/me/notify", json={"off": ["jobs", "jobs"], "quiet_from": None, "quiet_to": None, "remind": 10})
    assert r.json() == {"off": ["jobs"], "quiet_from": None, "quiet_to": None, "remind": 10, "timezone": "Europe/Moscow"}
    studio.c.cookies.clear()
    signin(studio, "owner")
    assert studio.c.post("/api/me/push", json=laptop.body()).status_code == 204
    assert studio.c.get("/api/me/notify").json()["off"] == []                  # своя настройка у каждой сессии
    image(uid, "img", state_="done", finished=T0)
    studio.c.portal.call(push.job_finished, "images", "img")
    studio.c.portal.call(lambda: push.notify_later(uid, "вопрос", "code", "q1", kind="ask"))
    settle(studio)
    assert got(studio, devices) == [("laptop", "img"), ("laptop", "q1"), ("phone", "q1")]
    # T0 — 11:00 по Москве: тихие часы ноутбука 10:00–12:00
    assert studio.c.put("/api/me/notify", json={"off": [], "quiet_from": "10:00", "quiet_to": "12:00",
                                                "remind": 30}).json()["quiet_to"] == "12:00"
    sent = len(studio.gw.push_requests)
    studio.c.portal.call(lambda: push.notify_later(uid, "вопрос", "code", "q2", kind="ask"))
    settle(studio)
    assert got(studio, devices, sent) == [("phone", "q2")]
    state.DB.execute("UPDATE users SET timezone = 'UTC' WHERE id = ?", (uid,))   # 08:00 — вне 10:00–12:00
    studio.c.portal.call(lambda: push.notify_later(uid, "вопрос", "code", "q3", kind="ask"))
    settle(studio)
    assert got(studio, devices, sent) == [("laptop", "q3"), ("phone", "q2"), ("phone", "q3")]
    studio.c.put("/api/me/notify", json={"off": [], "quiet_from": "22:00", "quiet_to": "09:00", "remind": 30})
    sent = len(studio.gw.push_requests)
    studio.c.portal.call(lambda: push.notify_later(uid, "служебное", "admin", "s1"))   # вид по умолчанию — service
    settle(studio)
    assert got(studio, devices, sent) == [("phone", "s1")]                     # 08:00 — внутри 22:00–09:00


def test_waiting_card_is_reminded_per_device_until_closed(studio):
    """IDEAS 07:I5: карточка не закрыта и чат не смотрят — повтор push с той же меткой каждому устройству через его
    интервал, не больше `bridge.REMIND_TIMES`; взгляд на чат отсчитывает интервал заново; `asked` карточки закрывает."""
    uid = make_user(studio, "owner")
    aid, _ = enroll(studio)
    signin(studio, "owner")
    phone, laptop = Device(), Device("https://web.push.apple.com/laptop")
    devices = {"phone": phone, "laptop": laptop}
    assert studio.c.post("/api/me/push", json=phone.body()).status_code == 204
    studio.c.put("/api/me/notify", json={"off": [], "quiet_from": None, "quiet_to": None, "remind": 10})
    studio.c.cookies.clear()
    signin(studio, "owner")
    assert studio.c.post("/api/me/push", json=laptop.body()).status_code == 204      # интервал по умолчанию — 30
    link = connect(studio, aid, FakeMachine({"alpha": {}}))
    emit(studio, link, ALPHA, A, {"k": "ask", "request_id": "r1", "kind": "permission", "tool": "Bash",
                                  "input": {}, "always": False})
    settle(studio)
    tag = f"code-{A}"
    assert got(studio, devices) == [("laptop", tag), ("phone", tag)]
    start = len(studio.gw.push_requests)

    def tick(minutes):
        studio.clock[0] += minutes * 60
        studio.c.portal.call(bridge.remind)
        settle(studio)
        return [name for name, _ in got(studio, devices, start)]

    assert tick(9) == []
    assert tick(1) == ["phone"]
    assert tick(10) == ["phone", "phone"]
    assert tick(10) == ["laptop", "phone", "phone", "phone"]                    # 30 мин: ноутбук — первый повтор
    assert tick(10) == ["laptop", "phone", "phone", "phone"]                    # телефону — уже три
    assert tick(20) == ["laptop", "laptop", "phone", "phone", "phone"]          # 60 мин
    q = studio.c.portal.call(bridge.watch, aid, A, None, uid)
    assert tick(30) == ["laptop", "laptop", "phone", "phone", "phone"]          # смотрит — без повтора
    studio.c.portal.call(bridge.unwatch, aid, A, q)
    assert tick(20) == ["laptop", "laptop", "phone", "phone", "phone"]          # 20 мин после взгляда
    assert tick(10) == ["laptop", "laptop", "laptop", "phone", "phone", "phone"]
    assert {phone.decrypt(r.content)["body"] for r in studio.gw.push_requests if str(r.url) == phone.endpoint} == {
        "Рабочий ПК: ждёт подтверждения"}
    emit(studio, link, ALPHA, A, {"k": "asked", "request_id": "other"})
    assert (aid, ALPHA, A) in bridge.CARDS
    emit(studio, link, ALPHA, A, {"k": "asked", "request_id": "r1"})
    assert bridge.CARDS == {}


def test_reminder_waits_out_quiet_hours_and_follows_the_device_choice(studio):
    """Напоминание соблюдает «О чём уведомлять»: тихие часы его откладывают (не съедают), снятый вид «вопросы» и
    «не напоминать» глушат; без связи с компьютером — ждёт. Досланную мостом карточку (без `request_id`) закрывает
    любой `asked`; карточки закрывают и конец хода, и снимок без открытых карточек."""
    make_user(studio, "owner")
    aid, _ = enroll(studio)
    signin(studio, "owner")
    d = Device()
    assert studio.c.post("/api/me/push", json=d.body()).status_code == 204

    def prefs(**kw):
        body = {"off": [], "quiet_from": "11:00", "quiet_to": "11:45", "remind": 10} | kw   # T0 — 11:00 по Москве
        assert studio.c.put("/api/me/notify", json=body).status_code == 200

    def tick(minutes):
        studio.clock[0] += minutes * 60
        studio.c.portal.call(bridge.remind)
        settle(studio)
        return len(studio.gw.push_requests)

    prefs()
    machine = FakeMachine({"alpha": {}})
    machine.completions = True
    link = connect(studio, aid, machine)
    studio.c.portal.call(bridge.deliver, link, {"t": "completions", "items": [
        {"project": ALPHA, "chat": A, "status": "question", "ago": 5}]})
    settle(studio)
    assert len(studio.gw.push_requests) == 0                                    # тихие часы
    assert tick(30) == 0
    assert tick(15) == 1                                                        # 11:45 — сразу повтор
    prefs(off=["ask"])
    assert tick(10) == 1
    prefs(remind=0)
    assert tick(10) == 1
    prefs(remind=10)
    drop(studio, link)
    assert tick(10) == 1                                                        # компьютер не на связи
    link = connect(studio, aid, machine)
    assert tick(1) == 2
    emit(studio, link, ALPHA, A, {"k": "asked", "request_id": "any"})
    assert bridge.CARDS == {}
    ask = {"k": "ask", "request_id": "r2", "kind": "question", "questions": []}
    emit(studio, link, ALPHA, A, ask, {"k": "done", "status": "stopped"})
    emit(studio, link, ALPHA, A, ask)
    assert (aid, ALPHA, A) in bridge.CARDS
    emit(studio, link, ALPHA, A, {"k": "snapshot", "text": "", "steps": [], "asks": []})
    assert bridge.CARDS == {}


def test_card_closed_without_a_link_is_forgotten_by_the_next_link(studio):
    """Ревью R1-5: карточка закрылась, пока канала не было (перезапуск моста), — `asked` уже не придёт. Мост с
    `hello.open_asks` при новом канале присылает все открытые: не присланные карточки компьютера удаляются, присланная
    сохраняет счёт напоминаний; без кадра досылки (мосту нечего слать) неподтверждённые забываются за тик."""
    make_user(studio, "owner")
    aid, _ = enroll(studio)
    signin(studio, "owner")
    assert studio.c.post("/api/me/push", json=Device().body()).status_code == 204
    studio.c.put("/api/me/notify", json={"off": [], "quiet_from": None, "quiet_to": None, "remind": 10})
    machine = FakeMachine({"alpha": {}})
    machine.completions = machine.open_asks = True
    link = connect(studio, aid, machine)
    b = "1f8e2a52-5d0e-4b8e-9a51-2f3c4d5e6f71"
    for chat, rid in ((A, "r1"), (b, "r2")):
        emit(studio, link, ALPHA, chat, {"k": "ask", "request_id": rid, "kind": "question", "questions": []})
    bridge.CARDS[(aid, ALPHA, A)]["sent"]["d"] = (1, T0)
    drop(studio, link)
    link = connect(studio, aid, machine)
    studio.c.portal.call(bridge.deliver, link, {"t": "completions", "items": [
        {"project": ALPHA, "chat": A, "status": "question", "request_id": "r1", "known": True, "ago": 0}]})
    assert list(bridge.CARDS) == [(aid, ALPHA, A)] and bridge.CARDS[(aid, ALPHA, A)]["sent"] == {"d": (1, T0)}
    drop(studio, link)
    link = connect(studio, aid, machine)                 # и эта закрылась: кадра досылки нет
    sent = len(studio.gw.push_requests)
    studio.clock[0] += 59
    studio.c.portal.call(bridge.remind)
    assert (aid, ALPHA, A) in bridge.CARDS
    studio.clock[0] += 1
    studio.c.portal.call(bridge.remind)
    assert bridge.CARDS == {} and len(studio.gw.push_requests) == sent
