"""Локальные команды восстановления учётной записи."""
from .reference_session_store import session_remove


def operator_email(db, login, email):
    row = db.execute("SELECT id,email FROM users WHERE login=?", (login,)).fetchone()
    if row is None or (row["email"] is not None and row["email"] != email):
        return None, "учётка не найдена или почта уже задана; используйте настройки"
    changed = db.execute("UPDATE users SET email=? WHERE id=? AND (email IS NULL OR email=?)",
                         (email, row["id"], email)).rowcount
    if not changed:
        return None, "почта уже изменена; используйте настройки"
    return row["id"], None


def operator_recover(db, uid, email, codes_off, totp_off, record):
    done = []
    if email is not None:
        db.execute("UPDATE users SET email=? WHERE id=?", (email, uid))
        record(uid, "email_change", detail="operator")
        done.append("почта заменена")
    if codes_off:
        db.execute("UPDATE users SET email_codes=0 WHERE id=?", (uid,))
        record(uid, "email_codes_off", detail="operator")
        done.append("коды входа выключены")
    if totp_off:
        db.execute("UPDATE users SET totp_secret=NULL, totp_step=0 WHERE id=?", (uid,))
        db.execute("DELETE FROM totp_backup WHERE user_id=?", (uid,))
        record(uid, "totp_reset", detail="operator")
        done.append("приложение-аутентификатор сброшено")
    db.execute("DELETE FROM email_tokens WHERE user_id=?", (uid,))
    session_remove(db, uid, None)
    return done


def operator_promote(db, uid, reset):
    if not db.execute("UPDATE users SET is_admin=1, disabled=0 WHERE id=? AND ldap_guid IS NULL",
                      (uid,)).rowcount:
        return False
    if reset is not None:
        db.execute("UPDATE users SET pw_hash = ? WHERE id = ?", (reset(), uid))
        db.execute("DELETE FROM sessions WHERE user_id = ?", (uid,))
    return True
