"""Панель администратора и журнал своей учётной записи."""
from .reference_account_actions import _admin_present_users
from .reference_account_view import account_events
from .reference_admin_view import admin_user, admin_users
from .reference_maintenance import service_counters, service_dashboard
from .reference_notification_store import notify_backup
from .reference_record_access import event_page


def admin_record(db, sql, uid):
    row = db.execute(sql + " WHERE u.id = ?", (uid,)).fetchone()
    return admin_user(row) if row is not None else None


def admin_directory(db, sql, busy, now, presence, recent, oidc):
    present = {row[0] for row in _admin_present_users(db, now, now - presence)}
    return admin_users(db.execute(sql + " ORDER BY u.id"), busy, present, now, recent, oidc)


def admin_dashboard(db, now, storage, worker, cli, rehearsal):
    counters = db.execute(*service_counters(now)).fetchone()
    return service_dashboard(storage, worker, cli, counters, rehearsal(db))


def admin_backup_notices(db, checks, now, stale, notify, title, warning):
    notified = set()
    for key, tag, templates in checks:
        alert = notify_backup(db, key, now, stale)
        if alert is None:
            continue
        admins, count = alert
        notice = ({lang: text.format(count) for lang, text in templates.items()}
                  if tag == "backup-check" else templates)
        for uid in admins:
            notify(uid, notice, "admin", tag, title=title)
        notified.update(admins)
        warning("%s: уведомлены администраторы (%d)", tag, len(admins))
    return len(notified)


def account_event_list(db, uid, current, before, limit):
    rows = db.execute(*event_page(uid, limit, before, None)).fetchall()
    return account_events(rows, current, limit)
