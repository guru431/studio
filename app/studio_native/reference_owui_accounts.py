"""Учётки Open WebUI, восстановление сессии и повторная проверка перед отправкой блока файла."""
from .reference_agent_json import json_decode
from .reference_owui_delivery import owui_duplicate, owui_file_current, owui_secret
from .reference_owui_flow import owui_account
from .reference_owui_session import owui_label


def owui_account_card(row, der, fingerprint, who):
    cert = fingerprint(der(row["cert_pem"])) if row["cert_pem"] else None
    return owui_account(row, who(row), cert)


def owui_account_list(db, uid, ordered, make):
    sql = "SELECT * FROM owui_accounts WHERE user_id = ?" + (" ORDER BY created, id" if ordered else "")
    return [make(row) for row in db.execute(sql, (uid,))]


def owui_duplicate_account(db, uid, base, account, skip, who):
    rows = db.execute("SELECT id, who_enc FROM owui_accounts WHERE user_id = ? AND base_url = ?", (uid, base))
    return owui_duplicate(rows, account, skip, who)


def owui_file_live(db, acc, digest, live):
    row = db.execute("SELECT base_url,cert_pem,state FROM owui_accounts WHERE id=? AND user_id=?",
                     (acc.id, acc.user_id)).fetchone()
    return live(digest, acc.user_id, {"owui"}) and owui_file_current(row, acc)


def owui_login_identity(who, email):
    known = who.get("owui_user_id")
    return known, (who.get("email") if known else None) or owui_label(email or "")


def owui_store_secret(db, aid, secret, encrypt):
    return db.execute("UPDATE owui_accounts SET secret_enc = ? WHERE id = ?",
                      (encrypt(owui_secret(secret)), aid)).rowcount > 0


def owui_load_secret(db, aid, decrypt, secret):
    row = db.execute("SELECT secret_enc FROM owui_accounts WHERE id = ?", (aid,)).fetchone()
    if row is None:
        raise KeyError(aid)
    return secret(**json_decode(decrypt(row["secret_enc"])))


def owui_require_login(db, aid, tokens):
    db.execute("UPDATE owui_accounts SET state = 'relogin' WHERE id = ?", (aid,))
    tokens.pop(aid, None)


def owui_checked_body(response, kind):
    try:
        body = json_decode(response.content)
    except ValueError:
        return None
    if response.status_code == 200 and isinstance(body, kind):
        return (body,)


def owui_owned_account(db, aid, uid):
    return db.execute("SELECT * FROM owui_accounts WHERE id = ? AND user_id = ?", (aid, uid)).fetchone()


def owui_forget_share(db, uid, kind, item):
    db.execute(
        "DELETE FROM chat_shares WHERE user_id = ? AND item_kind = ? AND item_id = ?",
        (uid, kind, item))


def owui_has_draft(db, aid, file):
    return db.execute("SELECT 1 FROM owui_file_drafts WHERE account_id = ? AND file_id = ?", (aid, file)).fetchone()


def owui_forget_draft(db, aid, file):
    db.execute("DELETE FROM owui_file_drafts WHERE account_id = ? AND file_id = ?", (aid, file))


def owui_add_draft(db, aid, file):
    db.execute(
        "INSERT OR IGNORE INTO owui_file_drafts(account_id, file_id) VALUES (?, ?)",
        (aid, file))


def owui_rename_account(db, label, aid, uid):
    db.execute("UPDATE owui_accounts SET label = ? WHERE id = ? AND user_id = ?", (label, aid, uid))


def owui_cert_set(db, pem, aid, uid):
    db.execute(
        "UPDATE owui_accounts SET cert_pem = ? WHERE id = ? AND user_id = ?",
        (pem, aid, uid))


def owui_remove_account(db, aid, uid):
    db.execute("DELETE FROM owui_accounts WHERE id = ? AND user_id = ?", (aid, uid))


def owui_account_version(db, version, aid):
    db.execute("UPDATE owui_accounts SET version = ? WHERE id = ?", (version, aid))
