"""Ссылки учётки, сводка состояния и данные уведомлений."""
import json
import unicodedata

from .reference_notices import push_fields


def session_label(value):
    if any(unicodedata.category(c).startswith("C") for c in value):
        raise ValueError("имя не должно содержать управляющие символы")
    return value.strip()


def share_titles(row, items, feeds):
    kind, item, uid = row["item_kind"], row["item_id"], row["user_id"]
    if kind == "speech_chats":
        return [("SELECT substr(text, 1, 80) AS title, NOT EXISTS (SELECT 1 FROM speeches WHERE chat_id = ? AND user_id = ?"
                 " AND deleted IS NULL) AS trashed FROM speeches WHERE chat_id = ? AND user_id = ?"
                 " ORDER BY deleted IS NOT NULL, NOT (state = 'done' AND media_id IS NOT NULL), created, rowid LIMIT 1",
                 (item, uid, item, uid))]
    if kind not in items:
        return []
    column = {"images": "prompt", "videos": "prompt", "speeches": "text"}.get(kind, "name")
    queries = [(f"SELECT substr({column}, 1, 80) AS title, deleted IS NOT NULL AS trashed FROM {kind} WHERE id = ?", (item,))]
    if kind in feeds:
        queries.append(("SELECT substr(prompt, 1, 80) AS title, 0 AS trashed FROM (" + feeds[kind] + ")"
                        " WHERE user_id = ? AND media_id = ?", (uid, item)))
    return queries


def account_share(row, item, sections, owui, label):
    out = dict(row)
    blob = out.pop("label")
    kind = row["item_kind"]
    out["section"] = sections.get(kind)
    if kind == owui:
        out.update(title=label(blob), trashed=False)
    elif kind in sections:
        out.update(title=item["title"] if item else None, trashed=bool(item and item["trashed"]))
    elif not row["chat_id"]:
        out["title"] = label(blob)
    return out


def service_summary(storage, worker, cli, cleaner, expiring, failures, rehearsal):
    check = storage["check"]
    return {"share": storage["share"]["state"], "media_worker": worker["ready"], "media_pending": storage["pending"],
            "studio_cli": {"buffered_bytes": cli[0], "refusals": cli[1]},
            "cleaner_pending": dict(cleaner), "access_expiring": expiring, "failures_hour": dict(failures),
            "backup_check": {k: check[k] for k in ("ok", "at", "skipped")} if check else None, "rehearsal": rehearsal}


def backup_alert(row, now, limit):
    last = json.loads(row["value"]) if row else None
    if last is None:
        return None
    if limit is None:
        if last["notified"]:
            return None
        flag = "notified"
    else:
        if last.get("stale") or now - last["at"] <= limit:
            return None
        flag = "stale"
    return json.dumps(last | {flag: True}), last.get("problems")


def push_payload(title, body, lang, fallback, href, tag):
    return json.dumps(push_fields(title, body, lang, fallback, href, tag), ensure_ascii=False).encode()


def quiet_hours(start, end):
    if (start is None) != (end is None) or (start is not None and start == end):
        raise ValueError("quiet hours need a start and a different end")


def login_family(browser):
    return browser.rsplit(" ", 1)[0] if browser else None
