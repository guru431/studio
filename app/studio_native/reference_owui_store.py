"""Эталон сессий Open WebUI и запуска ответа."""
from .reference_agent_json import json_decode, json_encode
from .reference_owui_delivery import owui_secret, owui_registration, owui_token_put, owui_refresh, owui_watch_query
from .reference_owui_flow import owui_options
from .reference_owui_send import owui_payload
from .reference_owui_session import owui_identity
from .reference_owui_socket import owui_watcher_close


def owui_read_identity(row, decrypt, invalid):
    try:
        who = json_decode(decrypt(row["who_enc"]))
    except invalid:
        return {}
    return who if isinstance(who, dict) else {}


def owui_add_account(db, target, found, issue, handlers, cache, now):
    secret_type, encrypt = handlers
    tokens, duration = cache
    who = owui_identity(found)
    secret = secret_type(issue["session_id"], issue["refresh_token"], None)
    stamp = now()
    query = owui_registration(target, encrypt(json_encode(who)), encrypt(owui_secret(secret)), stamp)
    aid = db.execute(*query).lastrowid
    owui_token_put(tokens, aid, issue, stamp, duration)
    return aid


def owui_restore_session(db, acc, current, found, issue, handlers, cache):
    secret_type, save, encrypt, now = handlers
    tokens, duration = cache
    stamp = now()
    aid = acc.id
    save(aid, secret_type(issue["session_id"], issue["refresh_token"], None))
    if not current:
        db.execute("UPDATE owui_accounts SET who_enc = ? WHERE id = ?", (encrypt(json_encode(owui_identity(found))), aid))
    db.execute("UPDATE owui_accounts SET state = 'ok', version = ?, used = ? WHERE id = ?", (acc.version, stamp, aid))
    owui_token_put(tokens, aid, issue, stamp, duration)


def owui_begin_refresh(db, aid, force, stale, handlers):
    fresh, load, save, new_id = handlers
    row = db.execute("SELECT state FROM owui_accounts WHERE id=?", (aid,)).fetchone()
    if row is None or row["state"] == "relogin":
        return None
    if token := fresh(aid, force, stale):
        return token
    try:
        secret = load(aid)
    except KeyError:
        return None
    changed, payload = owui_refresh(secret, new_id)
    if changed:
        save(aid, secret)
    return secret.session_id, payload


def owui_complete_refresh(db, aid, session_id, body, handlers, cache):
    secret_type, save, now = handlers
    tokens, duration = cache
    stamp = now()
    if not save(aid, secret_type(session_id, body["refresh_token"], None)):
        return None
    db.execute("UPDATE owui_accounts SET used = ? WHERE id = ?", (stamp, aid))
    return owui_token_put(tokens, aid, body, stamp, duration)


def owui_guard_watch(db, digest, uid, aid, now, locked):
    row = db.execute(*owui_watch_query(digest, uid, aid)).fetchone()
    return row is not None and not row["disabled"] and row["expires"] > now() and not locked(digest, "owui")


def owui_forget_watchers(watches, uid, digest, unwatch, closed):
    for watch in watches.pop((uid, digest), ()):
        unwatch(watch.aid, watch.q)
        owui_watcher_close(watch.q, closed)


def owui_send_request(config, models, settings, fields, previous, items, handlers):
    model, text, sid, chat, parent = fields
    new_id, now, modes = handlers
    options = owui_options(models, settings, model)
    if options is None:
        return None
    meta, ui = options
    message_id, answer_id = str(new_id()), str(new_id())
    turn = (model, text, sid, chat, parent, message_id, answer_id, int(now()))
    return answer_id, owui_payload(config, meta, ui, turn, previous, items, modes)
