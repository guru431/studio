"""Состояние вкладок и квитанции чатов с компьютером."""
import json


def workspace_doc(place, rows, allowed):
    pins = [item for item in json.loads(place["pinned_projects"]) if allowed(item["aid"], item["pid"])] if place else []
    return {"panel": place["panel_id"] if place and allowed(place["panel_id"]) else None,
            "place": ({"aid": place["agent_id"], "pid": place["project"], "view": place["view"]}
                      if place and allowed(place["agent_id"], place["project"]) else None),
            "projects": [{"aid": r["agent_id"], "pid": r["project"], "tabs": json.loads(r["tabs"]),
                          "active": r["active"]} for r in rows if allowed(r["agent_id"], r["project"])],
            **({"pins": pins} if pins else {})}


def workspace_pins(projects, aid, pid, pinned, maximum):
    project = {"aid": aid, "pid": pid}
    pins = [item for item in projects if item != project]
    if pinned:
        pins.insert(0, project)
    return pins[:maximum]


def tab_open(tabs, chat, limit):
    if chat not in tabs:
        tabs.append(chat)
        del tabs[:max(0, len(tabs) - limit)]         # новая — в конце и активна: уходят самые левые


def tab_close(tabs, chat, active):
    if chat not in tabs:
        return False, active
    i = tabs.index(chat)
    del tabs[i]
    if not tabs:
        return True, None
    if active == chat:
        active = tabs[min(i, len(tabs) - 1)]
    return True, active


def tab_move(tabs, chat, index):
    if chat not in tabs:
        return False
    tabs.remove(chat)
    tabs.insert(min(index, len(tabs)), chat)
    return True


def expire_receipts(receipts, now, seconds, maximum):
    for key in [key for key, held in receipts.items() if held.task.done() and now - held.at > seconds]:
        del receipts[key]
    extra = len(receipts) - maximum       # сверх предела — старейшие завершённые (идущие ждут их повторы)
    if extra > 0:
        for key in [key for key, held in receipts.items() if held.task.done()][:extra]:
            del receipts[key]
