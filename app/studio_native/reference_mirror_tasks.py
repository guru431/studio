"""Подбор копий, привязка групп и сверка деревьев зеркала."""
from .reference_copies import copy_computers, copy_groups
from .reference_mirror_transfer import mirror_listing
from .reference_mirror_view import mirror_peer
from .reference_project_state import mirror_candidates, mirror_compare, mirror_member


def mirror_list_copies(db, aid, mine, links, jobs, place, policy):
    if mine is None:
        pending = db.execute("SELECT 1 FROM mirror_copies WHERE agent=? AND (project IS NULL OR root IS NULL) LIMIT 1",
                             (aid,)).fetchone() is not None
        return mirror_listing(None, [], None, pending)
    cid = mine["id"]
    rows = db.execute(
        "SELECT c.id, c.agent, c.root, c.location, a.name AS computer, p.synced FROM mirror_copies c"
        " JOIN agents a ON a.id=c.agent LEFT JOIN mirror_pairs p ON p.a=min(c.id,?1) AND p.b=max(c.id,?1)"
        " WHERE c.grp=?2 AND c.id<>?1 ORDER BY c.id", (cid, mine["grp"]))
    items = [mirror_peer(row, row["agent"] in links, place(row), row["synced"], jobs.get((cid, row["id"])))
             for row in rows]
    return mirror_listing(mine, items, policy, False)


def mirror_discovery(db, uid, aid, pid, destination):
    mine = db.execute("SELECT grp FROM mirror_copies WHERE agent=? AND project=? ORDER BY id LIMIT 1",
                      (aid, pid)).fetchone()
    own = mine[0] if mine is not None else None
    copies = db.execute(
        "SELECT c.grp, c.agent, c.project, c.root, c.name_key, a.name AS computer FROM mirror_copies c"
        " JOIN agents a ON a.id=c.agent WHERE a.user_id=? ORDER BY c.id", (uid,)).fetchall()
    agents = mirror_candidates(copies, own, db.execute(
        "SELECT id, name, user_id, has_pin FROM agents WHERE user_id=? AND id<>? AND (? IS NULL OR id=?) ORDER BY id",
        (uid, aid, destination, destination)))
    return agents, own, copy_groups(copies) if agents else None


def mirror_forget_results(db, jobs, removed):
    present = {}
    for pair in list(jobs):
        if removed is not None:
            if removed in pair:
                del jobs[pair]
            continue
        for cid in pair:
            if cid not in present:
                present[cid] = db.execute("SELECT 1 FROM mirror_copies WHERE id=?", (cid,)).fetchone() is not None
            if not present[cid]:
                del jobs[pair]
                break


def mirror_attach(groups, source, target, helpers, transfers, messages):
    uid, aid, pid, found = source
    body, project, folder = target
    at, named, refuse = helpers
    changed, busy = messages
    current = groups.find(aid, pid)
    if current is None and found is not None:
        current = at(aid, found["root"], found["name"])
    if current is not None and found is not None:
        current = groups.get(groups.place(current["id"], project=pid, **found))
    if current is None and found is None:
        raise refuse(409, "conflict", changed)
    held = at(body.destination, body.root, body.name, project)
    if held is not None:
        held = groups.get(groups.place(held["id"], project=project, root=body.root, name=body.name, folder=folder))
        if current is not None:
            current = groups.get(current["id"])
    if held is not None and current is not None and held["grp"] == current["grp"]:
        raise refuse(409, "exists", "эта папка уже зеркало этого проекта")
    if held is None:
        there = mirror_member(groups.members(current["grp"]), body.destination) if current is not None else None
        if there is not None:
            raise refuse(409, "exists", "на этом компьютере уже есть копия проекта", **named(there))
        if current is None:
            current = groups.get(groups.add(groups.create_group(uid), aid, pid, **found))
        hid = groups.add(current["grp"], body.destination, project, body.root, body.name, folder)
        return (hid, current["id"], None), False, hid, current["grp"]
    group = groups.members(held["grp"])
    if not body.join:
        raise refuse(409, "grouped", "папка уже входит в группу копий", computers=copy_computers(group, held["agent"]))
    if current is None:
        former = mirror_member(group, aid)
        if former is not None:
            if not body.replace:
                raise refuse(409, "exists", "в группе уже есть прежняя копия этого компьютера", former=True,
                             **named(former))
            if aid in transfers:
                raise refuse(409, "busy", busy)
            groups.remove(former["id"], prune=False)
        cid = groups.add(held["grp"], aid, pid, **found)
        return (held["id"], cid, former["id"] if former is not None else None), False, cid, held["grp"]
    clash = groups.clashes(held["grp"], current["grp"])
    if clash:
        raise refuse(409, "conflict", "в обеих группах есть копии на одном компьютере — отвяжите лишнюю",
                     computers=clash)
    groups.merge(held["grp"], current["grp"])
    return (held["id"], current["id"], None), True, current["grp"], held["grp"]


def mirror_tree_plan(scope, trees, pair, platforms, history, handlers):
    source, target = trees
    platform, source_platform = platforms
    collect, known, held = history
    parse, portable, held_from = handlers
    reasons = {}
    raw = parse(source, reasons=reasons)
    entries = portable(dict(raw), platform, source_platform)
    revisions = {} if collect else None
    current = parse(target, missing=True, reasons=reasons, revisions=revisions)
    versions = held_from(held) if held is not None else None
    result, updates, remove = mirror_compare(scope, entries, current, pair, platform == "win32",
                                             versions, (revisions, known, reasons))
    return result, raw, entries, current, updates, remove, revisions


def mirror_checkpoint(mine, comparison, pair):
    if comparison.updates or comparison.remove:
        return None
    if comparison.pair.state_y is None and comparison.current is not None:
        return "seal"
    if (comparison.revisions is not None and comparison.current == comparison.pair.state_y
            and pair(mine, comparison.copy).mark == comparison.pair.mark):
        return "revisions"
    return None


def mirror_check_policy(agents, transfers, values, names, require):
    ids = list(dict.fromkeys(agents))
    if transfers is not None and any(aid in transfers for aid in ids):
        return False
    for value, name in zip(values, names):
        if value:
            for aid in ids:
                require(aid, name)
    return True


def mirror_copy_status(items, inventories, fetch, status):
    for item in items:
        item["folder_state"], item["suggested"] = status(fetch(item["id"]), item, inventories)


def mirror_inventory_error(reason):
    if reason in ("closed", "pin_needed", "pin_locked"):
        return "locked"
    return "offline" if reason == "offline" else "unknown"


def mirror_reminder(words, place, agent, mine, other):
    return ({lang: text.format(place, agent["name"]) for lang, text in words.items()},
            f"code/{mine['agent']}/{mine['project']}", f"mirror-{mine['id']}-{other['id']}")
