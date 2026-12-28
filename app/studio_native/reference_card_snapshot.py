"""Снимок GPU, фильтр ролей и кэш длительностей истории."""
from .reference_queue import typical_seconds


class CardEntries:
    def __init__(self, factory, url, local):
        self.factory = factory
        self.url = url
        self.local = local
        self.rows = []

    def __call__(self, section, job_id, conn, kind, model, phase, since, role=None):
        if conn is None or not (conn.kind == "srvllm" or getattr(conn, "s06", False)):
            return
        url = self.url(conn.base_url)
        if role is None or self.local(conn, role):
            self.rows.append(self.factory((section, job_id), (url.host, url.port), kind, model, phase, since))


def card_median(kind, model, history, cache, clock, lifetime, fetch):
    if kind not in history:
        return None
    now = clock()
    if (kept := cache.get((kind, model))) is not None and now - kept[0] < lifetime:
        return kept[1]
    table, column = history[kind]
    seconds = typical_seconds(fetch(table, column, model))
    cache[(kind, model)] = (now, seconds)
    return seconds


def card_tick(tick, task, status, section, job_id):
    if task is None:
        return None, status().get((section, job_id))
    if tick is not None and tick[0] is task:
        return None, tick[1].get((section, job_id))
    rows = status()
    return (task, rows), rows.get((section, job_id))


def card_mark(item, section, row, info):
    if row["finished"] is None and (queue := info(section, row["id"])) is not None:
        item["card"] = queue
    return item
