"""Каталог устройств, сводка доступных заданий, кэш просмотра и состояние потока SSE."""
from .reference_device_catalog import device_details
from .reference_event_feed import bridge_sse, bridge_event_line
from .reference_machines import machine_card
from .reference_turn_wire import turn_limits
from .reference_sessions import agent_activity


def agent_devices(rows, links, uid, allowed, studio, release, apk, legacy, maximum, engines):
    items = []
    for row in rows:
        owned = row["user_id"] == uid
        android = row["platform"] == "android"
        if android and not owned:
            continue
        link = links.get(row["id"])
        hello = link.hello if link is not None else {}
        card = machine_card(row, hello, link is not None, owned, release["version"] if release else None,
                            turn_limits(hello, legacy, maximum), engines)
        items.append(device_details(card, hello, owned, android, studio, row["user_id"] in allowed,
                                    getattr(link, "studio_warning", None), getattr(link, "studio_verified", None), apk))
    return {"items": items, **({"studio": studio} if studio else {}), **({"android_release": apk} if apk else {})}


def refresh_targets(rows, links, uid, engines):
    return [(link, engine) for row in rows
            if row["user_id"] == uid and (link := links.get(row["id"])) is not None
            for engine in engines if link.hello.get(engine + "_models")]


def device_events(rows, limit):
    items = [dict(row) for row in rows]
    return {"items": items, "next": items[-1]["id"] if len(items) == limit else None}


def activity_devices(rows, links):
    return [dict(row) for row in rows
            if (link := links.get(row["id"])) is not None and link.hello.get("project_activity")]


def activity_grants(rows, allowed):
    return {r[0]: r[1] for r in rows if r[0] in allowed}


def activity_sessions(data, hello, deepseek, opencode, unread, hidden):
    visible = [row for row in unread if row["chat"] not in hidden]
    items = agent_activity(data, hello, deepseek, opencode, visible)
    return items, {i["project"] for i in items.values()}


def activity_visible(items, allowed):
    return [i for i in items.values() if allowed is None or i["project"] in allowed]


def expire_agent_previews(cache, now, lifetime):
    for uid, kept in list(cache.items()):
        if (kept[-1] <= now if lifetime is None else now - kept[3] >= lifetime):
            del cache[uid]


def forget_agent_preview(cache, uid, session, pdf):
    kept = cache.get(uid)
    if kept and (kept[0][3] if pdf else kept[1]) == session:
        del cache[uid]


class AgentFeed:
    def __init__(self, live, shared, studio, now):
        self.waiting = live
        self.shared = shared
        self.studio = studio
        self.checked = now

    def needs_check(self, kind, now, interval):
        if self.studio or self.shared or kind == "ping" or kind == "ev" and now - self.checked >= interval:
            self.checked = now
            return True
        return False

    def emit(self, kind, event, uid):
        if kind == "ping":
            return ": ping\n\n", False
        if kind in ("offline", "online", "closed"):
            return bridge_sse(kind, {}), True
        if self.waiting and event["k"] not in ("snapshot", "done"):
            return None, False
        line = bridge_event_line(event, uid, self.shared)
        if line is None:
            return None, False
        self.waiting = False
        return line, event["k"] == "done"
