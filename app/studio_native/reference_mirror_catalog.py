"""Каталог копий зеркала, выбор свободной папки и запуск сверок после хода."""
from .reference_mirror_changes import mirror_map
from .reference_mirror_transfer import mirror_running, mirror_started, mirror_targets
from .reference_mirror_view import copy_choices
from .reference_project_state import mirror_settings

_COLUMNS = "c.id, c.grp, c.agent, c.project, c.root, c.name_key, c.location, c.auto, c.review_after_turn"


def mirror_get_copy(db, cid, computer):
    if computer:
        return db.execute(f"SELECT {_COLUMNS}, a.name AS computer FROM mirror_copies c JOIN agents a ON a.id=c.agent"
                          " WHERE c.id=?", (cid,)).fetchone()
    return db.execute(f"SELECT {_COLUMNS} FROM mirror_copies c WHERE id=?", (cid,)).fetchone()


def mirror_find_copy(db, aid, project, location):
    if location is None:
        return db.execute(f"SELECT {_COLUMNS} FROM mirror_copies c WHERE agent=? AND project=? ORDER BY id LIMIT 1",
                          (aid, project)).fetchone()
    return db.execute(f"SELECT {_COLUMNS} FROM mirror_copies c"
                      " WHERE agent=? AND (root=? AND name_key=? OR project=?) ORDER BY id LIMIT 1",
                      (aid, *location, project)).fetchone()


def mirror_group_members(db, grp):
    return db.execute(f"SELECT {_COLUMNS}, a.name AS computer FROM mirror_copies c JOIN agents a ON a.id=c.agent"
                      " WHERE c.grp=? ORDER BY c.id", (grp,)).fetchall()


def mirror_unknown_copies(db, aid, names, projects):
    rows = db.execute(f"SELECT {_COLUMNS} FROM mirror_copies c WHERE agent=? AND (project IS NULL OR root IS NULL)"
                      " ORDER BY id", (aid,))
    return [row for row in rows if (names if row["root"] is None else projects)]


def mirror_project_counts(db, aid):
    return dict(db.execute(
        "SELECT mine.project, (SELECT count(*) - 1 FROM mirror_copies WHERE grp=mine.grp)"
        " FROM mirror_copies mine WHERE mine.id IN (SELECT min(id) FROM mirror_copies"
        " WHERE agent=? AND project IS NOT NULL GROUP BY project)", (aid,)))


def mirror_group_clashes(db, first, second):
    return [row[0] for row in db.execute(
        "SELECT a.name FROM agents a WHERE EXISTS (SELECT 1 FROM mirror_copies WHERE grp=? AND agent=a.id)"
        " AND EXISTS (SELECT 1 FROM mirror_copies WHERE grp=? AND agent=a.id) ORDER BY a.id", (first, second))]


def mirror_copy_data(db, cid, revisions, decode):
    field = "file_revisions" if revisions else "held"
    row = db.execute(f"SELECT {field} FROM mirror_copies WHERE id=?", (cid,)).fetchone()
    return (decode(row[0]) or {}) if row is not None else {}


def mirror_available_folders(db, row, name, path, items):
    aid = row["agent"]
    reserved = {r[0] for r in db.execute(
        "SELECT project FROM mirror_copies WHERE agent=? AND id<>?"
        " UNION SELECT project FROM project_members WHERE agent_id=?", (aid, row["id"], aid))}
    return copy_choices(name, path, items, reserved)


def mirror_account_map(db, uid, inventories, locations, status, links, results):
    rows = db.execute(
        f"SELECT {_COLUMNS}, a.name AS computer FROM mirror_copies c JOIN agents a ON a.id=c.agent"
        " JOIN mirror_groups g ON g.id=c.grp WHERE a.user_id=? AND g.user_id=? ORDER BY a.id, c.id", (uid, uid)).fetchall()
    pairs = db.execute(
        "SELECT p.a,p.b,p.synced FROM mirror_pairs p JOIN mirror_copies c ON c.id=p.a"
        " JOIN mirror_copies d ON d.id=p.b AND d.grp=c.grp JOIN mirror_groups g ON g.id=c.grp"
        " WHERE g.user_id=?", (uid,))
    return mirror_map(rows, inventories, locations, status, links, pairs, results)


def mirror_catalog_agents(db, uid):
    return db.execute(
        "SELECT id, name, user_id, has_pin FROM agents WHERE user_id=? AND id IN (SELECT agent FROM mirror_copies)"
        " ORDER BY id", (uid,)).fetchall()


def mirror_device_pair(db, source, destination):
    rows = {r["id"]: r for r in db.execute(
        "SELECT id, name, user_id, has_pin FROM agents WHERE id IN (?,?)", (source, destination))}
    return rows.get(source), rows.get(destination)


def mirror_transfer_config(db, results, cid, auto, review):
    if mirror_running(results, cid, True):
        raise ValueError("busy")
    if auto and review:
        raise ValueError("mode")
    db.execute("UPDATE mirror_copies SET auto=?, review_after_turn=? WHERE id=?",
               (int(auto), int(bool(review)), cid))
    return mirror_settings(cid, auto, review)


def mirror_reassign(db, row, project, found, key, place):
    cid = row["id"]
    if db.execute("SELECT 1 FROM mirror_copies WHERE agent=? AND id<>? AND"
                  " (project=? OR (root=? AND name_key=?))", (row["agent"], cid, project, found["root"],
                                                              key(found["name"]))).fetchone():
        return False
    place(cid, project=project, **found)
    return True


def mirror_after_turn(mine, rows, transfers, results, limits, live, expired):
    maximum, remembered = limits
    destinations = []
    for other in mirror_targets(mine, rows, transfers, maximum, live and not expired):
        progress = mirror_started(results, mine["id"], other["id"], remembered, {"auto": True})
        if expired or not live:
            progress.update(state="failed", error={"code": "closed", "message":
                "Срок автоматической сверки истёк" if expired else "Сессия исходного хода завершена"})
        else:
            destinations.append((other, progress))
    return destinations


def mirror_discovery_shared(db, uid):
    return {tuple(row) for row in db.execute(
        "SELECT m.agent_id, m.project FROM project_members m JOIN agents a ON a.id=m.agent_id WHERE a.user_id=?",
        (uid,))}
