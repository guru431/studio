"""Восстановление записей, подтверждение удаления и сроки уборки."""
from .reference_agent_json import json_decode, json_encode
from .reference_history_sources import recycle_daily_usage, recycle_dialog_project, recycle_record_purge
from .reference_recycle_batch import recycle_reinstate
from .reference_recycle_store import recycle_listing
from .reference_service_records import service_setting


def recycle_kind(kinds, name, error, gone):
    if name not in kinds:
        raise error(404, gone)
    return kinds[name]


def recycle_page(db, uid, hidden, kinds, head, details, lifetime):
    items = recycle_listing(db, uid, hidden, kinds, head)
    return {"items": items, "days": lifetime // 86400} if details else items


def recycle_restore_item(db, uid, name, kind, ident, actions, errors):
    check, members, access, reindex = actions
    error, gone = errors
    check(uid)
    ids = members(kind, uid, ident, kind.live)
    if not ids:
        raise error(404, gone)
    if name == "chats":
        project = recycle_dialog_project(db, ident, uid)
        if project:
            access(uid, project, write=True)
    recycle_reinstate(db, kind, uid, ids, reindex)
    return len(ids)


def recycle_confirmed_group(kind, uid, ident, members, error, gone):
    confirmed = set(members(kind, uid, ident))
    if not confirmed:
        raise error(404, gone)
    return confirmed


def recycle_after_confirmation(kind, uid, ident, confirmed, check, members):
    check(uid)
    return [item for item in members(kind, uid, ident) if item in confirmed]


def recycle_outcome(done, left):
    result = {"purged": len(done - left)}
    if left:
        result["left"] = len(left)
    return result


def cleanup_report(db, key):
    row = service_setting(db, key)
    return json_decode(row["value"]) if row else None


def cleanup_due(last, now, period):
    return last is None or now() - last["at"] >= period


def recycle_complete(db, edge, done, expire, now, key):
    done += expire(edge)
    recycle_daily_usage(db, now() - 4 * 86400)
    recycle_record_purge(db, key, json_encode({"at": now(), "purged": done}))
    return done
