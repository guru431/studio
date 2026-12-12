"""Контракты почты: приглашения, миграция, восстановление, коды и ошибки отправки."""
import json
import logging
import re
import sqlite3
from dataclasses import replace

import pytest
from fastapi import HTTPException

import account_mail
import auth
import db
import email_accounts as accounts
import manage
import security
import site_https
import state
from conftest import login, make_user, signin

PASSWORD = "password-123"


@pytest.fixture
def mail(monkeypatch):
    sent = []

    async def send(email, subject, body):
        sent.append((email, subject, body))

    monkeypatch.setattr(account_mail, "send", send)
    monkeypatch.setattr(account_mail, "configured", lambda config: True)    # почта настроена
    return sent


def token(mail):
    return re.search(r"https://testserver/account/\w+#([A-Za-z0-9_-]+)", mail[-1][2])[1]


def code(mail):
    return re.search(r"\b[0-9]{6}\b", mail[-1][2])[0]


def invite(studio, mail, email="friend@example.com", **extra):
    response = studio.c.post("/api/admin/invitations", json={"email": email, **extra})
    assert response.status_code == 201, response.text
    return response.json(), token(mail)


def admin(studio):
    uid = make_user(studio, "owner", is_admin=True)
    signin(studio, "owner")
    return uid


def test_invitation_registers_verified_email_and_self_selected_credentials(studio, mail, caplog):
    caplog.set_level(logging.INFO)
    admin(studio)
    invitation, secret = invite(studio, mail, email="Friend@Example.com", comment="Private admin note")
    assert invitation["email"] == "friend@example.com" and invitation["status"] == "pending"
    assert state.DB.execute("SELECT count(*) FROM users").fetchone()[0] == 1
    assert secret not in str(tuple(state.DB.execute("SELECT * FROM invitations").fetchone()))
    response = studio.c.post("/account/invite/check", json={"token": secret})
    assert response.json() == {"email": "friend@example.com"}
    assert "Private admin note" not in response.text
    response = studio.c.post("/account/invite/accept", json={"token": secret, "login": "Friend", "password": "friend1"})
    assert response.status_code == 422 and response.json()["detail"]["code"] == "short"
    response = studio.c.post("/account/invite/accept", json={"token": secret, "login": "Friend", "password": "friend12"})
    assert response.status_code == 201
    assert studio.c.post("/account/invite/accept", json={"token": secret, "login": "second", "password": PASSWORD}).status_code == 400
    assert login(studio, "FRIEND@EXAMPLE.COM", "friend12").status_code == 303
    me = studio.c.get("/api/me").json()
    assert me["login"] == "friend" and me["email"] == "friend@example.com" and me["email_codes"] is False
    assert studio.c.get("/api/admin/invitations").status_code == 403
    for private in (secret, PASSWORD, "friend1", "friend12", "friend@example.com", "Private admin note"):
        assert private not in caplog.text


def test_invitation_can_be_redeemed_on_the_configured_second_address(studio, mail, monkeypatch):
    alternate = "https://192.0.2.101:8443"
    host = {"Host": "192.0.2.101:8443"}
    admin(studio)
    monkeypatch.setattr(state, "CFG", replace(state.CFG, alternate_origin=alternate))
    _, secret = invite(studio, mail)
    assert alternate + "/account/invite#" + secret in mail[-1][2]

    path, body = "/account/invite/check", {"token": secret}
    assert studio.c.post(path, json=body, headers={**host, "Origin": alternate}).status_code == 200
    assert studio.c.post(path, json=body, headers={"Origin": alternate}).status_code == 403
    assert studio.c.post(path, json=body, headers={**host, "Origin": "https://testserver"}).status_code == 403
    assert studio.c.post(path, json=body, headers={**host, "Origin": "https://foreign.example"}).status_code == 403

    response = studio.c.post("/account/invite/accept", headers={**host, "Origin": alternate},
                             json={"token": secret, "login": "friend", "password": PASSWORD})
    assert response.status_code == 201
    assert studio.c.post(path, json=body).status_code == 400
    studio.c.cookies.clear()
    response = studio.c.post("/login", data={"login": "friend", "password": PASSWORD},
                             headers={**host, "Origin": alternate}, follow_redirects=False)
    assert response.status_code == 303


def test_account_links_that_follow_a_request_use_its_configured_address(studio, mail, monkeypatch):
    alternate = "https://192.0.2.101:8443"
    same_origin = {"Host": "192.0.2.101:8443", "Origin": alternate}
    admin(studio)
    monkeypatch.setattr(state, "CFG", replace(state.CFG, alternate_origin=alternate))
    response = studio.c.post("/api/me/email", headers=same_origin,
                             json={"email": "new@example.com", "password": PASSWORD})
    assert response.status_code == 200
    assert alternate + "/account/verify#" in mail[-1][2]

    response = studio.c.post("/account/forgot", headers=same_origin, json={"login": "owner"})
    assert response.status_code == 200
    assert alternate + "/account/reset#" in mail[-1][2]


def test_managed_https_domain_is_used_in_account_mail_from_a_legacy_address(studio, mail, monkeypatch, tmp_path):
    admin(studio)
    origin = "https://studio.example.net:8443"
    monkeypatch.setattr(state, "CFG", replace(state.CFG, managed_https=True, alternate_origin="https://192.0.2.101:8443"))
    monkeypatch.setattr(site_https, "HOST_DIR", tmp_path)
    (tmp_path / "status.json").write_text(json.dumps({"origin": origin}), encoding="utf-8")
    response = studio.c.post("/api/admin/invitations", json={"email": "new@example.com"})
    assert response.status_code == 201
    secret = re.search(re.escape(origin) + r"/account/invite#([A-Za-z0-9_-]+)", mail[-1][2])[1]
    assert "https://testserver" not in mail[-1][2]
    headers = {"Host": "studio.example.net:8443", "Origin": origin}
    assert studio.c.post("/account/invite/check", headers=headers, json={"token": secret}).status_code == 200
    assert studio.c.post("/account/invite/check", headers={**headers, "Origin": "https://foreign.example"},
                         json={"token": secret}).status_code == 403
    assert studio.c.post("/account/forgot", json={"login": "owner"}).status_code == 200
    assert origin + "/account/reset#" in mail[-1][2]
    assert studio.c.post("/api/me/email", json={"email": "changed@example.com", "password": PASSWORD}).status_code == 200
    assert origin + "/account/verify#" in mail[-1][2]


def accept(studio, mail, email, name):
    studio.c.cookies.clear()
    secret = token(mail)
    assert studio.c.post("/account/invite/accept", json={"token": secret, "login": name, "password": PASSWORD}).status_code == 201
    signin(studio, "owner")
    return state.DB.execute("SELECT id FROM users WHERE login=?", (name,)).fetchone()[0]


def test_deleted_account_id_is_never_given_to_the_next_account(studio, mail):
    """users.id без AUTOINCREMENT: удалённая последней учётка отдала бы свой id новой — с хвостами (очереди
    удаления, Cleaner, паузы почты, каталог u<id>/). Новый id — после всех бывших, и после хвостов прежних удалений."""
    admin(studio)
    invite(studio, mail, email="bob@example.com")
    bob = accept(studio, mail, "bob@example.com", "bob")
    state.DB.execute("INSERT INTO cleaner_deletions(id,user_id,remote_id,base_url,token_enc,queued)"
                     " VALUES ('c1',?,'r','https://cleaner.bob.example',x'00',0)", (bob,))
    assert studio.c.delete(f"/api/admin/users/{bob}").status_code == 200
    state.DB.execute("DELETE FROM cleaner_deletions")              # хвоста нет — счёт держит settings
    invite(studio, mail, email="carol@example.com")
    carol = accept(studio, mail, "carol@example.com", "carol")
    assert carol == bob + 1
    state.DB.execute("INSERT INTO purge(media_id,user_id,rel_path,queued) VALUES ('m1',?,'u/x',0)", (carol + 5,))
    assert db.next_user_id(state.DB) == carol + 6                    # хвост удаления, сделанного до учёта


def test_account_letters_are_bilingual_russian_and_english(studio, mail):
    """Язык интерфейса сервер не знает: каждое письмо учётки — по-русски и по-английски, ссылка или код — один раз."""
    uid = admin(studio)
    invite(studio, mail)
    studio.c.post("/api/me/email", json={"email": "new@example.com", "password": PASSWORD})
    studio.c.post("/account/forgot", json={"login": "owner"})
    state.DB.execute("UPDATE users SET email_codes=1 WHERE id=?", (uid,))
    studio.c.cookies.clear()
    login(studio, "owner", PASSWORD)
    assert len(mail) == 4
    for _, subject, body in mail:
        assert re.search("[А-Яа-я]", subject) and "Studio" in subject
        assert re.search("[А-Яа-я]", body) and re.search(r"\b(?:link|code)\b", body)
        secret = re.findall(r"#[A-Za-z0-9_-]{20,}|\b[0-9]{6}\b", body)
        assert len(secret) == 1


def test_only_admin_can_invite_or_read_comments_and_csrf_is_required(studio, mail):
    admin(studio)
    assert studio.c.post("/api/admin/invitations", json={"email": "a@example.com"}, headers={auth.CSRF_HEADER: "bad"}).status_code == 403
    make_user(studio, "ordinary"); signin(studio, "ordinary")
    for method, path, body in [("GET", "/api/admin/invitations", None),
                               ("POST", "/api/admin/invitations", {"email": "a@example.com"}),
                               ("PATCH", "/api/admin/invitations/missing", {"comment": "x"}),
                               ("DELETE", "/api/admin/invitations/missing", None)]:
        assert studio.c.request(method, path, json=body).status_code == 403
    assert mail == []


def test_invitation_without_smtp_leaves_no_row_and_spends_no_attempt(studio, monkeypatch):
    """Ненастроенная почта — отказ до записи: ни строки «Письмо не отправлено», ни попытки из трёх за 15 минут."""
    admin(studio)
    for _ in range(4):
        response = studio.c.post("/api/admin/invitations", json={"email": "friend@example.com"})
        assert response.status_code == 503 and response.json()["detail"]["code"] == "smtp_unset"
    assert studio.c.get("/api/admin/invitations").json()["items"] == []
    sent = []

    async def send(email, subject, body):
        sent.append(email)
    monkeypatch.setattr(account_mail, "configured", lambda config: True)
    monkeypatch.setattr(account_mail, "send", send)
    assert studio.c.post("/api/admin/invitations", json={"email": "friend@example.com"}).status_code == 201
    assert sent == ["friend@example.com"]


@pytest.mark.parametrize("email", ["", "bad", "x@y", "x\r\nBcc:y@example.com", "a..b@example.com", "a@-example.com",
                                   "ſam@example.com", "sam@ınfo.example.com", "sam@example.ſite"])
def test_invalid_email_cannot_receive_invitation(studio, mail, email):
    admin(studio)
    assert studio.c.post("/api/admin/invitations", json={"email": email}).status_code == 422
    assert not mail


def test_resend_rotates_link_comment_persists_and_revoke_is_final(studio, mail):
    admin(studio)
    invitation, first = invite(studio, mail, comment="First")
    assert studio.c.patch(f"/api/admin/invitations/{invitation['id']}", json={"comment": "Changed"}).status_code == 200
    second_invitation, second = invite(studio, mail, comment="Changed")
    assert first != second and invitation["id"] == second_invitation["id"]
    assert studio.c.post("/account/invite/check", json={"token": first}).status_code == 400
    assert studio.c.post("/account/invite/check", json={"token": second}).status_code == 200
    assert studio.c.delete(f"/api/admin/invitations/{invitation['id']}").status_code == 204
    assert studio.c.post("/account/invite/accept", json={"token": second, "login": "friend", "password": PASSWORD}).status_code == 400
    listed = studio.c.get("/api/admin/invitations").json()["items"]
    assert listed[0]["status"] == "revoked" and listed[0]["comment"] == "Changed"


def test_invitation_of_a_deleted_account_says_so_and_rows_can_be_removed(studio, mail):
    """Принятое удалённой учёткой — `deleted`, не «Зарегистрирован»; строку без живой учётки можно удалить,
    ожидающую — только отозвать (первое нажатие), принятую живой учёткой — нельзя."""
    admin(studio)
    invitation, secret = invite(studio, mail, is_admin=True, comment="About a person")
    pending, _ = invite(studio, mail, email="pending@example.com")
    assert studio.c.post("/account/invite/accept", json={"token": secret, "login": "friend", "password": PASSWORD}).status_code == 201
    uid = state.DB.execute("SELECT id FROM users WHERE login='friend'").fetchone()[0]
    assert studio.c.delete(f"/api/admin/invitations/{invitation['id']}").status_code == 409
    assert studio.c.delete(f"/api/admin/users/{uid}").status_code == 200
    listed = {x["id"]: x for x in studio.c.get("/api/admin/invitations").json()["items"]}
    assert listed[invitation["id"]]["status"] == "deleted" and listed[invitation["id"]]["is_admin"] is True
    assert studio.c.delete(f"/api/admin/invitations/{invitation['id']}").status_code == 204
    assert studio.c.delete(f"/api/admin/invitations/{pending['id']}").status_code == 204
    assert [x["status"] for x in studio.c.get("/api/admin/invitations").json()["items"]] == ["revoked"]
    assert studio.c.delete(f"/api/admin/invitations/{pending['id']}").status_code == 204
    assert studio.c.get("/api/admin/invitations").json()["items"] == []
    assert studio.c.delete(f"/api/admin/invitations/{pending['id']}").status_code == 409


@pytest.mark.parametrize("gone", ["deleted", "email_changed"])
def test_accepted_invitation_of_a_gone_address_can_be_sent_again(studio, mail, gone):
    admin(studio)
    _, secret = invite(studio, mail)
    assert studio.c.post("/account/invite/accept", json={"token": secret, "login": "friend", "password": PASSWORD}).status_code == 201
    uid = state.DB.execute("SELECT id FROM users WHERE login='friend'").fetchone()[0]
    assert studio.c.post("/api/admin/invitations", json={"email": "friend@example.com"}).status_code == 409
    if gone == "deleted":
        assert studio.c.delete(f"/api/admin/users/{uid}").status_code == 200
    else:
        state.DB.execute("UPDATE users SET email='moved@example.com' WHERE id=?", (uid,))
    invitation, again = invite(studio, mail)
    assert invitation["status"] == "pending" and invitation["user_id"] is None
    login_ = "friend2" if gone == "email_changed" else "friend"
    assert studio.c.post("/account/invite/accept", json={"token": again, "login": login_, "password": PASSWORD}).status_code == 201
    assert studio.c.post("/account/invite/accept", json={"token": secret, "login": "other", "password": PASSWORD}).status_code == 400


@pytest.mark.parametrize("change", ["demote", "disable", "delete"])
def test_pending_invitations_die_with_the_inviters_admin_rights(studio, mail, change):
    admin(studio)
    boss = make_user(studio, "boss", is_admin=True)
    signin(studio, "boss")
    invitation, secret = invite(studio, mail, is_admin=True)
    _, plain = invite(studio, mail, email="plain@example.com")
    signin(studio, "owner")
    if change == "delete":
        assert studio.c.delete(f"/api/admin/users/{boss}").status_code == 200
    else:
        patch = {"is_admin": False} if change == "demote" else {"disabled": True}
        assert studio.c.patch(f"/api/admin/users/{boss}", json=patch).status_code == 200
    for link_ in (secret, plain):
        assert studio.c.post("/account/invite/accept", json={"token": link_, "login": "friend", "password": PASSWORD}).status_code == 400
    assert {x["status"] for x in studio.c.get("/api/admin/invitations").json()["items"]} == {"revoked"}
    assert state.DB.execute("SELECT count(*) FROM users WHERE login='friend'").fetchone()[0] == 0
    # другой администратор отправляет приглашение снова — от своего имени
    _, again = invite(studio, mail, is_admin=True)
    assert studio.c.post("/account/invite/accept", json={"token": again, "login": "friend", "password": PASSWORD}).status_code == 201


def test_expired_invitation_and_conflicting_login_do_not_consume_other_invitations(studio, mail):
    admin(studio)
    _, secret = invite(studio, mail)
    assert studio.c.post("/account/invite/accept", json={"token": secret, "login": "owner", "password": PASSWORD}).status_code == 409
    assert studio.c.post("/account/invite/check", json={"token": secret}).status_code == 200
    studio.clock[0] += accounts.INVITE_SEC
    assert studio.c.post("/account/invite/accept", json={"token": secret, "login": "friend", "password": PASSWORD}).status_code == 400


def test_mail_failure_is_visible_and_does_not_cancel_a_previous_link(studio, mail, monkeypatch):
    admin(studio)
    _, secret = invite(studio, mail)

    async def failed(*args):
        raise HTTPException(503, {"code": "mail", "message": "Delivery failed"})

    monkeypatch.setattr(account_mail, "send", failed)
    assert studio.c.post("/api/admin/invitations", json={"email": "friend@example.com"}).status_code == 503
    assert studio.c.post("/account/invite/check", json={"token": secret}).status_code == 200
    assert studio.c.post("/api/admin/invitations", json={"email": "other@example.com"}).status_code == 503
    listed = studio.c.get("/api/admin/invitations").json()["items"]
    assert next(x for x in listed if x["email"] == "other@example.com")["status"] == "failed"


def shown(response) -> str:
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    return re.fullmatch(r"https://testserver/account/invite#([A-Za-z0-9_-]+)", response.json()["links"][0])[1]


def events(uid):
    return [tuple(r) for r in state.DB.execute("SELECT kind, detail FROM security_events WHERE user_id=? ORDER BY id", (uid,))]


def test_admin_shows_a_new_invitation_link_only_with_password_and_old_links_die(studio, mail, caplog):
    """«Показать ссылку»: пароль администратора, каждый показ — новый токен (прежний, письмом или показом, гаснет),
    в базе и журналах ни ссылки, ни адреса; принявший получает в журнал «почту вписал администратор»."""
    caplog.set_level(logging.INFO)
    owner = admin(studio)
    invitation, mailed = invite(studio, mail)
    path = f"/api/admin/invitations/{invitation['id']}/link"
    assert studio.c.post(path, json={"password": ""}).status_code == 422
    assert studio.c.post(path, json={"password": "wrong-password"}).status_code == 403
    assert studio.c.post(path, json={"password": PASSWORD}, headers={auth.CSRF_HEADER: "bad"}).status_code == 403
    assert studio.c.post("/account/invite/check", json={"token": mailed}).status_code == 200   # отказ ссылку не трогает
    first = shown(studio.c.post(path, json={"password": PASSWORD}))
    second = shown(studio.c.post(path, json={"password": PASSWORD}))
    assert len({mailed, first, second}) == 3 and len(mail) == 1
    for dead in (mailed, first):
        assert studio.c.post("/account/invite/check", json={"token": dead}).status_code == 400
    listed = studio.c.get("/api/admin/invitations").json()["items"][0]
    assert listed["status"] == "pending" and listed["expires"] == studio.clock[0] + accounts.INVITE_SEC
    assert events(owner)[-2:] == [("invite_link", None), ("invite_link", None)]
    stored = str([tuple(r) for r in state.DB.execute("SELECT * FROM invitations")]) \
        + str([tuple(r) for r in state.DB.execute("SELECT * FROM security_events")])
    make_user(studio, "ordinary"); signin(studio, "ordinary")
    assert studio.c.post(path, json={"password": PASSWORD}).status_code == 403
    studio.c.cookies.clear()
    assert studio.c.post("/account/invite/accept", json={"token": second, "login": "friend", "password": PASSWORD}).status_code == 201
    uid = state.DB.execute("SELECT id FROM users WHERE login='friend'").fetchone()[0]
    assert events(uid) == [("invite_accept", "admin")]
    for private in (mailed, first, second):
        assert private not in caplog.text and private not in stored
    assert "friend@example.com" not in caplog.text


def test_invitation_without_smtp_is_created_with_a_shown_link_after_password(studio, monkeypatch):
    """Почта не настроена: приглашение с паролем администратора создаётся без письма, ссылка — в ответе (no-store),
    отметка «вписал администратор»; без пароля и с неверным — ни строки, ни попытки."""
    owner = admin(studio)
    sent = []

    async def send(*args):
        sent.append(args)

    monkeypatch.setattr(account_mail, "send", send)
    body = {"email": "friend@example.com", "comment": "note", "is_admin": True}
    assert studio.c.post("/api/admin/invitations", json=body).json()["detail"]["code"] == "smtp_unset"
    assert studio.c.post("/api/admin/invitations", json={**body, "password": "wrong-password"}).status_code == 403
    assert studio.c.get("/api/admin/invitations").json()["items"] == []
    response = studio.c.post("/api/admin/invitations", json={**body, "password": PASSWORD})
    assert response.status_code == 201 and response.headers["cache-control"] == "no-store" and not sent
    created = response.json()
    assert created["status"] == "pending" and created["is_admin"] is True and created["comment"] == "note"
    secret = re.fullmatch(r"https://testserver/account/invite#([A-Za-z0-9_-]+)", created["links"][0])[1]
    assert events(owner)[-1] == ("invite_link", None)
    assert secret not in str([tuple(r) for r in state.DB.execute("SELECT * FROM invitations")])
    studio.c.cookies.clear()
    assert studio.c.post("/account/invite/accept", json={"token": secret, "login": "friend", "password": PASSWORD}).status_code == 201
    uid = state.DB.execute("SELECT id FROM users WHERE login='friend'").fetchone()[0]
    assert events(uid) == [("invite_accept", "admin")]
    assert state.DB.execute("SELECT is_admin FROM users WHERE id=?", (uid,)).fetchone()[0] == 1


def test_shown_link_rescues_an_unsent_invitation_and_mail_resend_is_marked_as_mail(studio, mail, monkeypatch):
    """Письмо не ушло — ссылку можно показать (строка становится ожидающей); отправка письмом после показа снимает
    отметку «вписал администратор»; принятое и отозванное приглашение ссылку не выпускают."""
    admin(studio)

    async def failed(*args):
        raise HTTPException(503, {"code": "mail", "message": "Delivery failed"})

    sender = account_mail.send
    monkeypatch.setattr(account_mail, "send", failed)
    assert studio.c.post("/api/admin/invitations", json={"email": "friend@example.com"}).status_code == 503
    iid = studio.c.get("/api/admin/invitations").json()["items"][0]["id"]
    # окно приглашения после сбоя письма: та же строка, ссылка — в ответе
    retried = studio.c.post("/api/admin/invitations", json={"email": "friend@example.com", "password": PASSWORD})
    assert retried.status_code == 201 and retried.json()["id"] == iid and len(retried.json()["links"]) == 1
    shown(studio.c.post(f"/api/admin/invitations/{iid}/link", json={"password": PASSWORD}))
    assert studio.c.get("/api/admin/invitations").json()["items"][0]["status"] == "pending"
    monkeypatch.setattr(account_mail, "send", sender)
    _, mailed = invite(studio, mail)
    studio.c.cookies.clear()
    assert studio.c.post("/account/invite/accept", json={"token": mailed, "login": "friend", "password": PASSWORD}).status_code == 201
    uid = state.DB.execute("SELECT id FROM users WHERE login='friend'").fetchone()[0]
    assert events(uid) == [("invite_accept", "mail")]
    signin(studio, "owner")
    assert studio.c.post(f"/api/admin/invitations/{iid}/link", json={"password": PASSWORD}).status_code == 409
    revoked, _ = invite(studio, mail, email="other@example.com")
    assert studio.c.delete(f"/api/admin/invitations/{revoked['id']}").status_code == 204
    response = studio.c.post(f"/api/admin/invitations/{revoked['id']}/link", json={"password": PASSWORD})
    assert response.status_code == 409 and response.json()["detail"]["code"] == "state"


def test_revoke_during_smtp_is_not_undone_by_the_completed_send(studio, monkeypatch):
    admin(studio)

    async def revoke_during_send(*args):
        state.DB.execute("UPDATE invitations SET revoked=?", (studio.clock[0],))

    monkeypatch.setattr(account_mail, "send", revoke_during_send)
    monkeypatch.setattr(account_mail, "configured", lambda config: True)
    response = studio.c.post("/api/admin/invitations", json={"email": "friend@example.com"})
    assert response.status_code == 400
    row = state.DB.execute("SELECT revoked,token_hash FROM invitations").fetchone()
    assert row["revoked"] and row["token_hash"] is None


def test_disable_during_smtp_does_not_issue_a_login_challenge(studio, monkeypatch):
    uid = make_user(studio, "owner")
    state.DB.execute("UPDATE users SET email_codes=1 WHERE id=?", (uid,))

    async def disable_during_send(*args):
        state.DB.execute("UPDATE users SET disabled=1 WHERE id=?", (uid,))

    monkeypatch.setattr(account_mail, "send", disable_during_send)
    monkeypatch.setattr(account_mail, "configured", lambda config: True)
    response = login(studio, "owner", PASSWORD)
    assert response.status_code == 400 and accounts.CHALLENGE_COOKIE not in studio.c.cookies
    assert state.DB.execute("SELECT count(*) FROM email_tokens").fetchone()[0] == 0


def test_login_with_email_uses_same_password_pause_as_login(studio):
    make_user(studio, "owner")
    for identity in ["owner", "owner@example.com", "OWNER@EXAMPLE.COM", "owner", "owner@example.com"]:
        assert login(studio, identity, "wrong").status_code == 401
    assert login(studio, "owner@example.com", PASSWORD).status_code == 429
    assert login(studio, "owner", PASSWORD).status_code == 429


def test_existing_account_must_confirm_email_before_using_api(studio, mail):
    uid = make_user(studio, "legacy")
    state.DB.execute("UPDATE users SET email=NULL WHERE id=?", (uid,))
    response = login(studio, "legacy", PASSWORD)
    assert response.headers["location"] == "/account/email"
    assert studio.c.get("/", follow_redirects=False).headers["location"] == "/account/email"
    assert studio.c.get("/api/chats").status_code == 428
    csrf = studio.c.get("/api/me").json()["csrf"]
    studio.c.headers[auth.CSRF_HEADER] = csrf
    response = studio.c.post("/api/me/email", json={"email": "legacy@example.com", "password": PASSWORD})
    assert response.status_code == 200
    secret = token(mail)
    assert state.DB.execute("SELECT email FROM users WHERE id=?", (uid,)).fetchone()[0] is None
    assert studio.c.post("/api/me/email/confirm", json={"token": secret}).status_code == 200
    assert studio.c.get("/api/chats").status_code == 200
    assert studio.c.post("/api/me/email/confirm", json={"token": secret}).status_code == 400


def test_legacy_account_can_unlock_while_email_is_missing(studio):
    uid = admin(studio)
    state.DB.execute("UPDATE users SET email=NULL,screen_lock=1 WHERE id=?", (uid,))
    state.DB.execute("UPDATE sessions SET seen=NULL WHERE user_id=?", (uid,))
    assert studio.c.get("/api/me").status_code == 423
    assert studio.c.get("/api/lock").status_code == 200
    assert studio.c.post("/api/lock/password", json={"password": PASSWORD}).status_code == 204
    assert studio.c.get("/api/me").status_code == 200
    assert studio.c.get("/api/chats").status_code == 428


def test_email_change_requires_password_and_link_for_same_account(studio, mail):
    admin(studio)
    assert studio.c.post("/api/me/email", json={"email": "new@example.com", "password": "wrong"}).status_code == 403
    assert not mail
    assert studio.c.post("/api/me/email", json={"email": "new@example.com", "password": PASSWORD}).status_code == 200
    secret = token(mail)
    make_user(studio, "friend"); signin(studio, "friend")
    assert studio.c.post("/api/me/email/confirm", json={"token": secret}).status_code == 400
    signin(studio, "owner")
    assert studio.c.post("/api/me/email/confirm", json={"token": secret}).status_code == 200
    assert studio.c.get("/api/me").json()["email"] == "new@example.com"


def test_confirmed_email_change_notifies_the_previous_address_without_details(studio, mail, monkeypatch, caplog):
    uid = admin(studio)
    assert studio.c.post("/api/me/email", json={"email": "new@example.com", "password": PASSWORD}).status_code == 200
    assert studio.c.post("/api/me/email/confirm", json={"token": token(mail)}).status_code == 200
    recipient, subject, body = mail[-1]
    assert recipient == "owner@example.com" and "Studio" in subject
    assert "new@example.com" not in body and "http" not in body and not re.search(r"\b[0-9]{6}\b", body)

    async def failed(*args):            # отказ почты смену не отменяет
        raise HTTPException(503, {"code": "mail", "message": "Delivery failed"})

    sent = len(mail)
    assert studio.c.post("/api/me/email", json={"email": "third@example.com", "password": PASSWORD}).status_code == 200
    secret = token(mail)
    monkeypatch.setattr(account_mail, "send", failed)
    caplog.set_level(logging.INFO)
    assert studio.c.post("/api/me/email/confirm", json={"token": secret}).status_code == 200
    assert studio.c.get("/api/me").json()["email"] == "third@example.com" and len(mail) == sent + 1
    # отказ фонового письма — в журнал id учётки и код, без адресов
    assert f"change notice for user {uid} failed (mail)" in caplog.text
    assert "@example.com" not in caplog.text


def test_first_email_confirmation_sends_no_change_notice(studio, mail):
    uid = admin(studio)
    state.DB.execute("UPDATE users SET email=NULL WHERE id=?", (uid,))
    assert studio.c.post("/api/me/email", json={"email": "first@example.com", "password": PASSWORD}).status_code == 200
    assert studio.c.post("/api/me/email/confirm", json={"token": token(mail)}).status_code == 200
    assert [m[0] for m in mail] == ["first@example.com"]


def test_probing_whose_email_is_registered_shares_the_email_change_pause(studio, mail):
    admin(studio)
    make_user(studio, "friend")
    for _ in range(3):
        assert studio.c.post("/api/me/email", json={"email": "friend@example.com", "password": PASSWORD}).status_code == 409
    assert studio.c.post("/api/me/email", json={"email": "friend@example.com", "password": PASSWORD}).status_code == 429
    assert studio.c.post("/api/me/email", json={"email": "new@example.com", "password": PASSWORD}).status_code == 429
    assert not mail


def test_unset_or_failing_mail_spends_no_code_or_email_change_attempt(studio, monkeypatch):
    """Как у приглашений: ненастроенная почта — отказ до пауз; отказ SMTP попытку возвращает. Иначе пять входов
    с верным паролем, пока почта лежит, запирали коды входа на 15 минут и после починки (и три — смену почты)."""
    uid = admin(studio)
    sent, failing = [], [True]

    async def send(email, subject, body):
        if failing[0]:
            raise HTTPException(503, {"code": "mail", "message": account_mail.FAILED_MESSAGE})
        sent.append(email)
    monkeypatch.setattr(account_mail, "send", send)
    for configured in (False, True):                     # не настроена, затем настроена, но SMTP отказывает
        monkeypatch.setattr(account_mail, "configured", lambda config, on=configured: on)
        for _ in range(6):
            assert studio.c.post("/api/me/email", json={"email": "new@example.com", "password": PASSWORD}).status_code == 503
    state.DB.execute("UPDATE users SET email_codes=1 WHERE id=?", (uid,))
    studio.c.cookies.clear()
    for configured in (False, True):
        monkeypatch.setattr(account_mail, "configured", lambda config, on=configured: on)
        for _ in range(6):
            assert login(studio, "owner", PASSWORD).status_code == 503
    failing[0] = False
    assert login(studio, "owner", PASSWORD).headers["location"] == "/account/code"
    state.DB.execute("UPDATE users SET email_codes=0 WHERE id=?", (uid,))
    signin(studio, "owner")
    assert studio.c.post("/api/me/email", json={"email": "new@example.com", "password": PASSWORD}).status_code == 200
    assert sent == ["owner@example.com", "new@example.com"]


def test_codes_are_off_by_default_and_changing_option_requires_password(studio, mail):
    admin(studio)
    assert not studio.c.get("/api/me").json()["email_codes"]
    assert studio.c.put("/api/me/email-codes", json={"enabled": True, "password": "wrong"}).status_code == 403
    assert studio.c.put("/api/me/email-codes", json={"enabled": True, "password": PASSWORD}).json() == {"enabled": True}
    assert studio.c.get("/api/me").json()["email_codes"] is True
    assert not mail


def test_code_login_creates_session_only_after_browser_bound_one_time_code(studio, mail):
    uid = make_user(studio, "owner")
    state.DB.execute("UPDATE users SET email_codes=1 WHERE id=?", (uid,))
    response = studio.c.post("/login", data={"login": "owner@example.com", "password": PASSWORD, "next": "#/settings/security"},
                             follow_redirects=False)
    assert response.status_code == 303 and response.headers["location"] == "/account/code"
    assert auth.COOKIE not in studio.c.cookies
    challenge = studio.c.cookies.get(accounts.CHALLENGE_COOKIE)
    one_time = code(mail)
    assert challenge and one_time not in str(tuple(state.DB.execute("SELECT * FROM email_tokens").fetchone()))
    studio.c.cookies.clear()
    assert studio.c.post("/account/code", json={"code": one_time}).status_code == 400
    studio.c.cookies.set(accounts.CHALLENGE_COOKIE, challenge)
    # 200 с адресом, не 303: fetch страницы кода теряет фрагмент `Response.url` после перенаправления
    response = studio.c.post("/account/code", json={"code": one_time}, follow_redirects=False)
    assert response.status_code == 200 and response.json() == {"next": "/#/settings/security"}
    assert response.headers["cache-control"] == "no-store"
    assert studio.c.get("/api/me").json()["login"] == "owner"
    assert studio.c.post("/account/code", json={"code": one_time}).status_code == 400


@pytest.mark.parametrize("invalidate", ["attempts", "expiry", "password", "disabled", "email"])
def test_login_code_cannot_survive_invalidating_account_changes(studio, mail, invalidate):
    uid = make_user(studio, "owner")
    state.DB.execute("UPDATE users SET email_codes=1 WHERE id=?", (uid,))
    assert login(studio, "owner", PASSWORD).headers["location"] == "/account/code"
    one_time = code(mail)
    if invalidate == "attempts":
        wrong = "000000" if one_time != "000000" else "111111"
        for _ in range(accounts.CODE_ATTEMPTS):
            assert studio.c.post("/account/code", json={"code": wrong}).status_code == 400
    elif invalidate == "expiry":
        studio.clock[0] += accounts.CODE_SEC
    elif invalidate == "password":
        state.DB.execute("UPDATE users SET pw_hash=? WHERE id=?", (security.hash_password("other-password"), uid))
    elif invalidate == "disabled":
        state.DB.execute("UPDATE users SET disabled=1 WHERE id=?", (uid,))
    else:
        state.DB.execute("UPDATE users SET email='other@example.com' WHERE id=?", (uid,))
    assert studio.c.post("/account/code", json={"code": one_time}, follow_redirects=False).status_code == 400
    assert state.DB.execute("SELECT count(*) FROM sessions").fetchone()[0] == 0


def test_recovery_has_neutral_response_single_use_and_ends_sessions(studio, mail):
    uid = admin(studio)
    session = studio.c.cookies[auth.COOKIE]
    response = studio.c.post("/account/forgot", json={"login": "owner@example.com"})
    secret = token(mail)
    assert studio.c.post("/account/forgot", json={"login": "missing@example.com"}).json() == response.json()
    assert len(mail) == 1
    response = studio.c.post("/account/reset", json={"token": secret, "password": "reset12"})
    assert response.status_code == 422 and response.json()["detail"]["code"] == "short"
    assert auth.session_user(session) is not None
    response = studio.c.post("/account/reset", json={"token": secret, "password": "reset123"})
    assert response.status_code == 200
    assert auth.session_user(session) is None
    assert studio.c.post("/account/reset", json={"token": secret, "password": "different-password"}).status_code == 400
    assert login(studio, "owner", PASSWORD).status_code == 401
    assert login(studio, "owner@example.com", "reset123").status_code == 303
    assert not state.DB.execute("SELECT 1 FROM email_tokens WHERE user_id=?", (uid,)).fetchone()


def test_admin_sends_a_reset_link_without_ending_sessions_until_password_changes(studio, mail):
    uid = admin(studio)
    member = make_user(studio, "member")
    active, _ = auth.create_session(member)
    path = f"/api/admin/users/{member}/password-link"
    assert studio.c.post(f"/api/admin/users/{uid}/password-link").status_code == 409
    assert not mail
    assert studio.c.post(path).status_code == 204
    assert mail[-1][0] == "member@example.com"
    assert auth.session_user(active) is not None
    secret = token(mail)
    assert studio.c.post("/account/reset", json={"token": secret, "password": "new-password"}).status_code == 200
    assert auth.session_user(active) is None
    signin(studio, "owner")
    state.DB.execute("UPDATE users SET disabled=1 WHERE id=?", (member,))
    assert studio.c.post(path).status_code == 409
    assert len(mail) == 1


def test_admin_reset_link_failure_does_not_leave_a_token(studio, monkeypatch, mail):
    admin(studio)
    member = make_user(studio, "member")

    async def broken(*args):
        raise HTTPException(503, {"code": "mail", "message": "offline"})

    monkeypatch.setattr(account_mail, "send", broken)
    assert studio.c.post(f"/api/admin/users/{member}/password-link").status_code == 503
    assert not state.DB.execute("SELECT 1 FROM email_tokens WHERE user_id=?", (member,)).fetchone()


def test_mail_delivery_status_records_only_time_and_code_and_resets_after_edit(studio, monkeypatch):
    admin(studio)
    path = "/api/admin/smtp/status"
    config = {"host": "smtp.example.com", "port": 587, "sender": "studio@example.com", "password": "private-key"}
    saved = studio.c.put("/api/admin/smtp", json=config)
    assert saved.status_code == 200
    assert studio.c.get(path).json() == {"configured": True, "last": None}

    def deliver(*args):
        return None

    monkeypatch.setattr(account_mail, "_send", deliver)
    assert studio.c.post("/api/admin/smtp/test").status_code == 200
    assert studio.c.get(path).json() == {"configured": True, "last": {"at": studio.clock[0], "code": "ok"}}

    def fail(*args):
        raise OSError("private provider detail")

    monkeypatch.setattr(account_mail, "_send", fail)
    studio.clock[0] += 60
    assert studio.c.post("/api/admin/smtp/test").status_code == 503
    assert studio.c.get(path).json() == {"configured": True, "last": {"at": studio.clock[0], "code": "mail"}}
    changed = {**config, "port": 465}
    refusal = studio.c.put("/api/admin/smtp", json=changed)
    assert refusal.status_code == 422 and refusal.json()["detail"]["code"] == "password"
    assert studio.c.get(path).json()["last"] == {"at": studio.clock[0], "code": "mail"}
    assert studio.c.put("/api/admin/smtp", json={**changed, "admin_password": PASSWORD}).status_code == 200
    assert studio.c.get(path).json() == {"configured": True, "last": None}


def test_reset_link_expires_and_existing_password_still_works(studio, mail):
    make_user(studio, "owner")
    assert studio.c.post("/account/forgot", json={"login": "owner"}).status_code == 200
    secret = token(mail)
    studio.clock[0] += accounts.RESET_SEC
    assert studio.c.post("/account/reset", json={"token": secret, "password": "new-password-123"}).status_code == 400
    assert login(studio, "owner", PASSWORD).status_code == 303


def test_bridge_enrollment_also_requires_email_code(studio, mail):
    uid = make_user(studio, "owner")
    state.DB.execute("UPDATE users SET email_codes=1 WHERE id=?", (uid,))
    body = {"login": "owner@example.com", "password": PASSWORD, "name": "Computer"}
    response = studio.c.post("/api/agent/enroll", json=body)
    assert response.status_code == 428 and response.json()["detail"]["code"] == "email_code"
    one_time = code(mail)
    assert not state.DB.execute("SELECT 1 FROM agents").fetchone()
    response = studio.c.post("/api/agent/enroll", json={**body, "code": one_time})
    assert response.status_code == 201
    assert studio.c.post("/api/agent/enroll", json={**body, "code": one_time}).status_code == 400


def test_security_log_sees_sent_and_wrong_codes_with_address(studio, mail):
    """Знающий пароль подбирает код: в журнале учётки — «код отправлен» и свёрнутые неверные коды, с адресом."""
    uid = make_user(studio, "owner")
    state.DB.execute("UPDATE users SET email_codes=1 WHERE id=?", (uid,))
    assert login(studio, "owner", PASSWORD).headers["location"] == "/account/code"
    wrong = "000000" if code(mail) != "000000" else "111111"
    for _ in range(3):
        assert studio.c.post("/account/code", json={"code": wrong}).status_code == 400
    body = {"login": "owner", "password": PASSWORD, "name": "Computer"}
    assert studio.c.post("/api/agent/enroll", json=body).status_code == 428
    assert studio.c.post("/api/agent/enroll", json={**body, "code": wrong}).status_code == 400
    rows = [tuple(r) for r in state.DB.execute("SELECT kind,detail,count,ip IS NOT NULL FROM security_events"
                                               " WHERE user_id=? ORDER BY id", (uid,))]
    assert rows == [("login_code_sent", "login", 1, 1), ("login_code_fail", "login", 3, 1),
                    ("login_code_sent", "bridge", 1, 1), ("login_code_fail", "bridge", 1, 1)]
    state.DB.execute("UPDATE users SET email_codes=0 WHERE id=?", (uid,))
    signin(studio, "owner")
    assert studio.c.put("/api/me/email-codes", json={"enabled": True, "password": PASSWORD}).status_code == 200
    assert state.DB.execute("SELECT kind, ip IS NOT NULL FROM security_events ORDER BY id DESC LIMIT 1").fetchone()[:] \
        == ("email_codes_on", 1)


def test_wrong_code_tells_attempts_left_and_resend_replaces_the_code(studio, mail):
    uid = make_user(studio, "owner")
    state.DB.execute("UPDATE users SET email_codes=1 WHERE id=?", (uid,))
    response = studio.c.post("/login", data={"login": "owner", "password": PASSWORD, "next": "#/settings"},
                             follow_redirects=False)
    assert response.headers["location"] == "/account/code"
    first = code(mail)
    wrong = "000000" if first != "000000" else "111111"
    response = studio.c.post("/account/code", json={"code": wrong})
    assert response.status_code == 400 and response.json()["detail"]["code"] == "wrong_code"
    assert response.json()["detail"]["left"] == accounts.CODE_ATTEMPTS - 1
    assert studio.c.post("/account/code/resend", json={}).status_code == 204
    again = code(mail)
    assert len(mail) == 2
    if again != first:
        assert studio.c.post("/account/code", json={"code": first}).status_code == 400
    response = studio.c.post("/account/code", json={"code": again})
    assert response.status_code == 200 and response.json() == {"next": "/#/settings"}
    studio.c.cookies.clear()
    assert studio.c.post("/account/code/resend", json={}).status_code == 400        # без вызова — заново вход


def test_email_code_cannot_reserve_an_attempt_after_a_stale_read(studio, monkeypatch):
    uid = make_user(studio, "owner")
    actual = "123456"
    secret = accounts.new_token(uid, "login", "owner@example.com", accounts.CODE_SEC, code=actual)
    stale = accounts.token_row(secret, "login")
    state.DB.execute("UPDATE email_tokens SET attempts = ? WHERE digest = ?",
                     (accounts.CODE_ATTEMPTS, stale["digest"]))
    monkeypatch.setattr(accounts, "token_row", lambda *_: stale)
    with pytest.raises(HTTPException) as error:
        accounts.check_code(secret, actual)
    assert error.value.detail["code"] == "expired"
    assert state.DB.execute("SELECT attempts FROM email_tokens WHERE digest = ?",
                            (stale["digest"],)).fetchone()[0] == accounts.CODE_ATTEMPTS


def test_reset_link_is_checked_before_the_new_password_is_typed(studio, mail):
    make_user(studio, "owner")
    assert studio.c.post("/account/reset/check", json={"token": "missing"}).status_code == 400
    studio.c.post("/account/forgot", json={"login": "owner"})
    secret = token(mail)
    assert studio.c.post("/account/reset/check", json={"token": secret}).json() == {"ok": True}
    studio.clock[0] += accounts.RESET_SEC
    assert studio.c.post("/account/reset/check", json={"token": secret}).json()["detail"]["code"] == "expired"


def test_bad_or_own_email_get_their_own_words_and_spend_no_attempt(studio, mail):
    admin(studio)
    response = studio.c.post("/api/me/email", json={"email": "user@localhost", "password": PASSWORD})
    assert response.status_code == 422 and response.json()["detail"] == {"code": "email", "message": accounts.BAD_EMAIL}
    for _ in range(4):
        response = studio.c.post("/api/me/email", json={"email": "Owner@Example.com", "password": PASSWORD})
        assert response.status_code == 409 and response.json()["detail"]["code"] == "same"
    assert studio.c.post("/api/me/email", json={"email": "new@example.com", "password": PASSWORD}).status_code == 200
    assert studio.c.post("/api/admin/invitations", json={"email": "x@y"}).json()["detail"]["code"] == "email"


@pytest.mark.parametrize("path,body", [("/account/forgot", {"login": "owner"}), ("/account/code", {"code": "123456"}),
                                       ("/account/invite/accept", {"token": "secret"}), ("/account/reset", {"token": "secret"}),
                                       ("/account/reset/check", {"token": "secret"}), ("/account/code/resend", {})])
def test_public_account_posts_reject_foreign_origin_and_large_body(studio, path, body):
    assert studio.c.post(path, json=body, headers={"Origin": "https://foreign.example"}).status_code == 403
    assert studio.c.post(path, content=b"x" * (auth.LOGIN_BODY_MAX + 1)).status_code == 413
    assert studio.c.get("/account/reset").headers["referrer-policy"] == "no-referrer"


@pytest.mark.file_db
def test_operator_adds_missing_email_without_resetting_password_or_sessions(studio):
    uid = admin(studio)
    state.DB.execute("UPDATE users SET email=NULL WHERE id=?", (uid,))
    before = state.DB.execute("SELECT pw_hash FROM users WHERE id=?", (uid,)).fetchone()[0]
    assert manage.set_email({"STUDIO_ACCOUNT_LOGIN": "owner", "STUDIO_ACCOUNT_EMAIL": "Owner@Example.com"}) == 0
    assert state.DB.execute("SELECT email,pw_hash FROM users WHERE id=?", (uid,)).fetchone()[:] == ("owner@example.com", before)
    assert studio.c.get("/api/me").status_code == 200
    assert manage.set_email({"STUDIO_ACCOUNT_LOGIN": "owner", "STUDIO_ACCOUNT_EMAIL": "other@example.com"}) == 2


@pytest.mark.file_db
def test_operator_replaces_email_and_turns_codes_off_without_mailbox_access(studio, mail, capsys):
    uid = admin(studio)
    make_user(studio, "friend")
    signin(studio, "owner")
    state.DB.execute("UPDATE users SET email_codes=1 WHERE id=?", (uid,))
    accounts.new_token(uid, "reset", "owner@example.com", accounts.RESET_SEC)
    assert manage.recover_email({"STUDIO_ACCOUNT_LOGIN": "owner"}) == 2
    assert manage.recover_email({"STUDIO_ACCOUNT_LOGIN": "owner", "STUDIO_ACCOUNT_EMAIL": "friend@example.com"}) == 2
    assert state.DB.execute("SELECT email FROM users WHERE id=?", (uid,)).fetchone()[0] == "owner@example.com"
    capsys.readouterr()
    assert manage.recover_email({"STUDIO_ACCOUNT_LOGIN": "Owner", "STUDIO_ACCOUNT_EMAIL": "Fresh@Example.com",
                                 "STUDIO_EMAIL_CODES": "off"}) == 0
    out = capsys.readouterr().out
    assert f"пользователь {uid}" in out and "fresh@example.com" not in out
    assert state.DB.execute("SELECT email,email_codes FROM users WHERE id=?", (uid,)).fetchone()[:] == ("fresh@example.com", 0)
    assert not state.DB.execute("SELECT 1 FROM email_tokens WHERE user_id=?", (uid,)).fetchone()
    assert not state.DB.execute("SELECT 1 FROM sessions WHERE user_id=?", (uid,)).fetchone()
    kinds = [tuple(r) for r in state.DB.execute("SELECT kind,detail FROM security_events WHERE user_id=? ORDER BY id", (uid,))]
    assert kinds[-2:] == [("email_change", "operator"), ("email_codes_off", "operator")]
    assert login(studio, "fresh@example.com", PASSWORD).status_code == 303
    assert not mail


def test_migration_39_to_40_preserves_accounts_sessions_and_unique_email(env):
    connection = db.connect(env.db_path)
    connection.executescript(db.SCHEMA.split(db.SPEECH_45, 1)[0].removesuffix(db.MEDIA_44).removesuffix(db.MCP_43).removesuffix(db.VOICE_42).removesuffix(db.CODE_41).removesuffix(db.EMAIL_40) + "\nPRAGMA user_version=39;")
    connection.execute("INSERT INTO users(id,login,name,pw_hash,created) VALUES(1,'old','Old','hash',0)")
    connection.execute("INSERT INTO sessions(digest,user_id,csrf,expires,renewed) VALUES('d',1,'c',100,0)")
    db.migrate(connection); db.migrate(connection)
    assert connection.execute("SELECT email,email_codes,pw_hash FROM users").fetchone()[:] == (None, 0, "hash")
    assert connection.execute("SELECT digest FROM sessions").fetchone()[0] == "d"
    connection.execute("UPDATE users SET email='old@example.com'")
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute("INSERT INTO users(login,name,pw_hash,email,created) VALUES('new','New','hash','OLD@example.com',0)")
    connection.close()
