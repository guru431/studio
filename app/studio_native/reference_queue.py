"""Очередь карты по снимку сервера."""
import statistics


def typical_seconds(rows):
    found = [r[0] for r in rows if r[0] is not None and r[0] > 0]
    return statistics.median(found) if found else None


def card_status(entries, minutes):
    out = {}
    for gpu in {e.gpu for e in entries}:
        same = [e for e in entries if e.gpu == gpu]
        holder = next((min((e for e in same if e.phase == phase), key=lambda e: e.since)
                       for phase in ("busy", "maybe") if any(e.phase == phase for e in same)), None)
        waiting = sorted((e for e in same if e is not holder and e.phase != "busy"), key=lambda e: e.since)
        estimate = minutes(holder) if holder is not None and waiting else None
        for ahead, e in enumerate(waiting):
            if holder is not None or e.phase != "queued":
                out[e.key] = {"busy": holder.kind if holder is not None else None, "minutes": estimate, "ahead": ahead}
    return out
