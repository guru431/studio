"""Операции с записями копий, сравнением и состояниями пары."""
import re

from .reference_mirror_catalog import (mirror_find_copy, mirror_get_copy, mirror_group_members,
                                       mirror_reassign, mirror_after_turn)
from .reference_mirror_changes import mirror_pair_view, mirror_seal_states, mirror_snapshot_query
from .reference_mirror_store import mirror_commit_pair, mirror_exclusion_policy, mirror_write_policy
from .reference_mirror_tasks import mirror_check_policy, mirror_list_copies
from .reference_mirror_transfer import mirror_same_address, mirror_running
from .reference_mirrors import held_versions
from .reference_project_state import mirror_pair_ok, mirror_policy


def mirror_new_group(db, uid):
    return db.execute("INSERT INTO mirror_groups(user_id) VALUES(?)", (uid,)).lastrowid


def mirror_set_policy(db, grp, paths, patterns, config):
    marker, unseal, seal, invalid = config
    if patterns is None:
        try:
            patterns = mirror_exclusion_policy(db, grp, unseal)[1]
        except invalid:
            patterns = []
    mirror_write_policy(db, grp, paths, patterns, marker, seal)


def mirror_save_revisions(db, cid, confirmed, seal):
    db.execute("UPDATE mirror_copies SET file_revisions=? WHERE id=?", (seal(confirmed or None), cid))


def mirror_read_pair(db, x, y, decode, factory):
    row = db.execute("SELECT * FROM mirror_pairs WHERE a=? AND b=?", tuple(sorted((x, y)))).fetchone()
    return mirror_pair_view(row, x, decode, factory)


def mirror_last_sync(db, x, y):
    row = db.execute("SELECT synced FROM mirror_pairs WHERE a=? AND b=?", tuple(sorted((x, y)))).fetchone()
    return row[0] if row is not None else None


def mirror_decode_versions(blobs, state):
    return held_versions(state(blobs[0]) or {}, (state(blob) or {} for blob in blobs[1:]))


def mirror_read_snapshot(db, x, y):
    return tuple(db.execute(*mirror_snapshot_query(x, y)).fetchone())


def mirror_write_snapshot(db, ids, values, synced, first, codec):
    snap = mirror_read_snapshot(db, *ids)
    blobs = mirror_seal_states(snap, *values, *codec)
    mirror_commit_pair(db, *ids, snap, blobs, synced, first)


def mirror_display_name(row, location, invalid):
    try:
        info = location(row)
    except invalid:
        return {}
    return {"name": info["name"]} if info is not None and isinstance(info.get("name"), str) else {}


def mirror_project_list(db, aid, pid, links, jobs, checks):
    place, read, invalid = checks
    mine = mirror_find_copy(db, aid, pid, None)
    try:
        policy = read(mine["grp"]) if mine is not None else None
    except invalid:
        policy = None
    return mirror_list_copies(db, aid, mine, links, jobs, place, policy)


def mirror_pair_access(db, request, aid, pid, cid, owner):
    mine, other = mirror_find_copy(db, aid, pid, None), mirror_get_copy(db, cid, True)
    if mirror_pair_ok(mine, other):
        owner(request, other["agent"])
        return mine, other


def mirror_owned_copy(db, request, cid, owner, http):
    row = mirror_get_copy(db, cid, True)
    if row is not None:
        try:
            owner(request, row["agent"])
        except http:
            return None
    return row


def mirror_is_busy(row, transfers, jobs):
    return row["agent"] in transfers or mirror_running(jobs, row["id"], False)


def mirror_transfer_policy(agents, exclude, patterns, limit, names, require):
    policy = mirror_policy(exclude, patterns, limit)
    mirror_check_policy(agents, None, (exclude, patterns), names, require)
    return policy


def mirror_validate_policy(db, grp, transfers, policy, names, require):
    agents = (row["agent"] for row in mirror_group_members(db, grp))
    return mirror_check_policy(agents, transfers, policy, names, require)


def mirror_target_id(target):
    pid = target.get("pid")
    if isinstance(pid, str) and re.fullmatch(r"[0-9a-f]{16}", pid):
        return pid


def mirror_private(db, aid, pid):
    return db.execute("SELECT 1 FROM project_members WHERE agent_id=? AND project=? LIMIT 1",
                      (aid, pid)).fetchone() is None


def mirror_compare_scope(mine, other, target, to, links, checks):
    pid, private = checks
    project = pid(target)
    private(other["agent"], project)
    link, source = links.get(other["agent"]), links.get(mine["agent"])
    if link is None or source is None:
        raise ValueError("offline")
    scope = mine["id"], mine["agent"], mine["project"], other["id"], to, project
    return project, scope, link.hello.get("platform"), source.hello.get("platform")


def mirror_update_folder(db, row, project, found, jobs, callbacks):
    private, key, place = callbacks
    if not mirror_same_address(row, mirror_get_copy(db, row["id"], False)):
        raise ValueError("changed")
    if mirror_is_busy(row, *jobs):
        raise ValueError("busy")
    private(row["agent"], project)
    if not mirror_reassign(db, row, project, found, key, place):
        raise ValueError("exists")


def mirror_agent_record(db, aid, name_only):
    query = "SELECT name FROM agents WHERE id=?" if name_only else "SELECT id, name, user_id, has_pin FROM agents WHERE id=?"
    return db.execute(query, (aid,)).fetchone()


def mirror_after_work(db, request, aid, pid, jobs, options, checks):
    owner, http, session = checks
    mine = mirror_find_copy(db, aid, pid, None)
    if mine is None or not (mine["auto"] or mine["review_after_turn"]):
        return None
    try:
        owner(request, aid)
    except http:
        return None
    live = session(request.state.digest, True)
    rows = mirror_group_members(db, mine["grp"])
    return mine, mirror_after_turn(mine, rows, *jobs, options[:2], live, options[2])
