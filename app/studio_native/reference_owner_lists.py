"""Фильтрация и выдача записей текущей учётной записи."""
from .reference_account_changes import account_history_counts
from .reference_activity_queries import takeout_media_query
from .reference_delivery_rules import ntfy_targets
from .reference_history_search import search_groups
from .reference_login_forms import oidc_token_write
from .reference_notification_plans import job_notice, job_notice_query, ntfy_recipients
from .reference_record_access import connection_rows
from .reference_record_pages import activity_typical, search_models
from .reference_record_visibility import scan_origins, scope_scans


def account_history_preview(db, uid, jobs, selected, summary):
    result = dict(db.execute(*account_history_counts(uid, len(jobs))).fetchone())
    if selected is not None:
        result["export"] = summary(uid, selected)
    return result


def export_media_rows(db, owner, sections, refs, extras, protected):
    query = takeout_media_query(sections, refs, extras, protected)
    if query is None:
        return []
    sql, count = query
    return db.execute(sql, (owner,) * count).fetchall()


def card_samples(db, table, column, model, recent):
    return db.execute(*activity_typical(table, column, model, recent)).fetchall()


def scan_source_sections(db, uid, sid):
    return scan_origins(db.execute(*scope_scans(uid, sid, None)))


def search_model_list(db, owner, trashed, unchosen, titles, hidden):
    rows = db.execute(*search_models(owner, trashed, unchosen))
    visible = (row for row in rows if row["section"] in titles and row["section"] not in hidden)
    return search_groups(visible, "model")


def completed_job_notice(db, table, item, now, status, notices, unread):
    row = db.execute(*job_notice_query(table, item, now, notices)).fetchone()
    return job_notice(row, table, item, *status, notices, unread)


def ntfy_devices(db, uid, now, test, digest, skip):
    rows = db.execute(*ntfy_recipients(uid, now, test, digest)).fetchall()
    return None if test and not rows else ntfy_targets(rows, skip)


def provider_list(db, cols, uid, gate, convert):
    rows = db.execute(*connection_rows(cols, uid, False, None, False, *gate))
    return [convert(row, uid) for row in rows]


def provider_get(db, cols, uid, cid, own, gate, convert):
    row = db.execute(*connection_rows(cols, uid, True, cid, own, *gate)).fetchone()
    return None if row is None else convert(row, uid)


def cleaner_renew_workspace(db, token, session, binding, source, now, lifetime):
    db.execute(*oidc_token_write(token, session, "workspace:" + binding, source, now, lifetime, True))
