"""Ориентация пары зеркал, подготовка записи и сохранение полей при объединении копий."""
import hashlib

from .reference_copies import copy_state
from .reference_mirror_view import mirror_overview
from .reference_mirrors import grown_versions


def mirror_pair_write(x, y, blob_x, blob_y, when, only_new):
    a, b, state_a, state_b = (x, y, blob_x, blob_y) if x < y else (y, x, blob_y, blob_x)
    if only_new:
        column = "state_b" if y == b else "state_a"
        update = f"state_a=excluded.state_a, state_b=excluded.state_b WHERE mirror_pairs.{column} IS NULL"
    else:
        update = "state_a=excluded.state_a, state_b=excluded.state_b, synced=excluded.synced"
    return (
        "INSERT INTO mirror_pairs(a, b, state_a, state_b, synced) SELECT ?,?,?,?,?"
        " WHERE (SELECT count(*) FROM mirror_copies WHERE id IN (?, ?)) = 2"
        f" ON CONFLICT(a, b) DO UPDATE SET {update}", (a, b, state_a, state_b, when, a, b))


def mirror_pair_view(row, cid, decode, factory):
    if row is None:
        return factory(None, None, None, None)
    a, b = row["state_a"], row["state_b"]
    mine, theirs = (a, b) if row["a"] == cid else (b, a)
    return factory(decode(mine), decode(theirs), row["synced"],
                   hashlib.sha256(theirs).hexdigest() if theirs is not None else None)


def mirror_snapshot_query(x, y):
    mine, theirs = ("state_a", "state_b") if x < y else ("state_b", "state_a")
    return (f"SELECT p.{mine}, p.{theirs},"
            " (SELECT held FROM mirror_copies WHERE id=?), (SELECT held FROM mirror_copies WHERE id=?)"
            " FROM (SELECT 1) LEFT JOIN mirror_pairs p ON p.a=? AND p.b=?", (x, y, min(x, y), max(x, y)))


def mirror_seal_states(snap, x, y, decode, seal, limit):
    def grown(blob, previous, current):
        data = grown_versions(decode(blob) or {}, decode(previous) or {}, current, limit)
        return seal(data) if data else None

    old_x, old_y, held_x, held_y = snap
    return seal(x), seal(y), grown(held_x, old_x, x), grown(held_y, old_y, y)


def merge_copy_writes(keep, drop):
    k = keep["id"]
    result = [("DELETE FROM mirror_copies WHERE id=?", (drop["id"],))]
    if keep["project"] is None and drop["project"] is not None:
        result.append(("UPDATE mirror_copies SET project=? WHERE id=?", (drop["project"], k)))
    if keep["root"] is None and drop["root"] is not None:
        result.append(("UPDATE mirror_copies SET root=?, name_key=?, location=? WHERE id=?",
                       (drop["root"], drop["name_key"], drop["location"], k)))
    if keep["review_after_turn"] or drop["review_after_turn"]:
        result.append(("UPDATE mirror_copies SET auto=0, review_after_turn=1 WHERE id=?", (k,)))
    elif drop["auto"]:
        result.append(("UPDATE mirror_copies SET auto=1 WHERE id=?", (k,)))
    return result


def mirror_legacy_pair(sid, did, row):
    a, b = sorted((sid, did))
    states = (None, row["baseline"]) if a == sid else (row["baseline"], None)
    return [("INSERT OR IGNORE INTO mirror_pairs(a, b, state_a, state_b, synced) VALUES(?,?,?,?,?)",
             (a, b, *states, row["synced"])), ("INSERT INTO mirror_legacy(id) VALUES(?)", (row["id"],))]


def mirror_peers(rows, source):
    return [row for row in rows if row["agent"] != source and row["project"] is not None]


def mirror_status(row, place, inventories, path, choices):
    inventory = inventories.get(row["agent"], "unknown")
    status = copy_state(row["project"], place, inventory, path)
    suggested = status == "missing" and any(item["match"] == "name" for item in choices(row, place, inventory[0]))
    return status, suggested


def mirror_map(rows, inventories, locations, status, links, pairs, results):
    places = {row["id"]: locations(row) for row in rows}
    states = {row["id"]: status(row, places[row["id"]], inventories) for row in rows}
    times = {(a, b): synced for a, b, synced in pairs}
    return mirror_overview(rows, places, states, links, times, results)
