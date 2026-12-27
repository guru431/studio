"""Слияние копий, сверка и применение плана зеркала."""
from .reference_copies import copy_candidates
from .reference_mirror_plan import mirror_confirmed, mirror_union
from .reference_mirrors import source_state, next_baseline


def mirror_rules(left, right, maximum):
    if left is None or right is None:
        return right
    return tuple(mirror_union(a, b, maximum) for a, b in zip(left, right))


def mirror_relink(keep, drop, row, current):
    def sides(pair, cid):
        return (pair["state_a"], pair["state_b"]) if pair["a"] == cid else (pair["state_b"], pair["state_a"])

    other = row["b"] if row["a"] == drop else row["a"]
    mine, theirs = sides(row, drop)
    if other == keep:
        return [mine, theirs], None, None
    if current is None or row["synced"] is not None and (current["synced"] is None or row["synced"] > current["synced"]):
        replacement = (other, mine, theirs, row["synced"])
        if current is None:
            return [mine], None, replacement
        own, peer = sides(current, keep)
        return [mine, own], (other, peer), replacement
    return [mine], (other, theirs), None


def mirror_listing(mine, items, policy, pending):
    if mine is None:
        return {"copy": None, "items": [], "exclude": [], "pending": pending}
    result = {"copy": mine["id"], "pending": mine["root"] is None, "auto": bool(mine["auto"]), "items": items}
    if mine["review_after_turn"]:
        result["review"] = True
    if policy is None:
        result.update(exclude=[], exclude_reenter=True)
    else:
        result["exclude"], patterns = policy
        if patterns:
            result["patterns"] = patterns
    return result


def mirror_probe(agent, status, data, groups, shared, own, name_key):
    target = agent["id"]
    result = {"id": target, "computer": agent["name"], "items": []}
    if data is None:
        reason = status.get("code") if isinstance(status, dict) else status
        stage = ("locked" if reason in ("closed", "pin_needed", "pin_locked")
                 else "offline" if reason == "offline" else "unsupported" if status == "unsupported" else "error")
        return {**result, "state": stage}
    return {**result, "state": "ready", "complete": data.get("complete") is True,
            "items": copy_candidates(data, target, groups, shared, own, name_key)}


def mirror_states(comparison, updates, remove, reported):
    state_y = next_baseline(comparison.entries, comparison.current or {}, comparison.pair.state_y or {}, updates, remove)
    pending, confirmed = mirror_confirmed(comparison.result["changes"], updates, remove, state_y,
                                         comparison.revisions, reported)
    return source_state(comparison.raw, comparison.pair.state_x or {}, pending), state_y, confirmed


def mirror_auto_action(mine, source, comparison):
    if source is None or not (source["auto"] or source["review_after_turn"]):
        return "done"
    plan = comparison.result
    review = bool(mine["review_after_turn"] or source["review_after_turn"])
    differs = comparison.updates or comparison.remove or not plan["exists"]
    if review and not differs:
        return "reviewed"
    if review or plan["conflicts"] or plan["deletions"] or not plan["exists"]:
        return "differs"
    return "sync"


def mirror_started(results, source, target, maximum, extra):
    progress = {"state": "running", **extra}
    if len(results) >= maximum:
        for key, value in results.copy().items():
            if value["state"] != "running":
                del results[key]
                break
    results[(source, target)] = progress
    return progress


def mirror_running(results, cid, outgoing):
    return any((key[0] == cid if outgoing else cid in key) and job["state"] == "running"
               for key, job in results.items())


def mirror_targets(mine, rows, transfers, limit, running):
    targets = []
    occupied = set(transfers)
    for row in rows:
        destination = row["agent"]
        if row["id"] == mine["id"] or destination in occupied or len(occupied) >= limit:
            continue
        targets.append(row)
        if running:
            occupied.add(destination)
    return targets


def mirror_same_address(row, latest):
    return latest is not None and all(row[k] == latest[k] for k in ("grp", "project", "root", "name_key", "location"))


def mirror_destination(target, metadata):
    folder = target.get("folder")
    if not isinstance(folder, str) or not 1 <= len(folder) <= 4096:
        raise ValueError("folder")
    exists = target.get("exists") is True if metadata else target.get("entries") is not None
    return folder, exists
