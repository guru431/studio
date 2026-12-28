"""Операции с копиями зеркала на открытом соединении вызывающей транзакции."""
from .reference_mirror_catalog import _COLUMNS, mirror_get_copy
from .reference_mirror_changes import merge_copy_writes, mirror_legacy_pair, mirror_pair_write, mirror_snapshot_query
from .reference_mirror_transfer import mirror_relink, mirror_rules
from .reference_mirrors import merge_versions


def mirror_insert_copy(db, grp, agent, project, location, name_key, seal):
    root, name, folder = location
    return db.execute(
        "INSERT INTO mirror_copies(grp, agent, project, root, name_key, location) VALUES(?,?,?,?,?,?)",
        (grp, agent, project, root, name_key(name) if root is not None else None,
         seal({"name": name, "folder": folder}) if root is not None else None)).lastrowid


def mirror_exclusion_policy(db, grp, unseal):
    row = db.execute("SELECT exclude, exclude_patterns FROM mirror_groups WHERE id=?", (grp,)).fetchone()
    if row is None:
        raise LookupError(grp)
    if row[1] is not None:
        paths, patterns = unseal(row[1])
        return paths, patterns
    return unseal(row[0]) if row[0] is not None else [], []


def mirror_write_policy(db, grp, paths, patterns, marker, seal):
    old = marker if patterns else (seal(paths) if paths else None)
    new = seal([paths, patterns]) if patterns else None
    db.execute("UPDATE mirror_groups SET exclude=?, exclude_patterns=? WHERE id=?", (old, new, grp))


def mirror_merge_groups(db, into, other, read, write, errors, maximum):
    if into == other:
        return
    invalid, overflow = errors
    lists = []
    for grp in (into, other):
        try:
            lists.append(read(grp))
        except invalid:
            lists.append(None)
    try:
        combined = mirror_rules(*lists, maximum)
    except ValueError:
        raise overflow from None
    if combined is not None:
        write(into, *combined)
    db.execute("UPDATE mirror_copies SET grp=? WHERE grp=?", (into, other))
    db.execute("DELETE FROM mirror_groups WHERE id=?", (other,))


def mirror_remove_copy(db, cid, prune):
    row = db.execute("DELETE FROM mirror_copies WHERE id=? RETURNING grp", (cid,)).fetchone()
    if row is not None and prune:
        db.execute("DELETE FROM mirror_groups WHERE id=? AND (SELECT count(*) FROM mirror_copies WHERE grp=?) < 2",
                   (row[0], row[0]))


def mirror_held_blobs(db, cid):
    return [row[0] for row in db.execute(
        "SELECT (SELECT held FROM mirror_copies WHERE id=?)"
        " UNION ALL SELECT CASE WHEN a=? THEN state_a ELSE state_b END FROM mirror_pairs WHERE a=? OR b=?",
        (cid, cid, cid, cid))]


def mirror_commit_pair(db, x, y, snap, blobs, synced, only_new):
    if tuple(db.execute(*mirror_snapshot_query(x, y)).fetchone()) != snap:
        return None
    pair_x, pair_y, held_x, held_y = blobs
    if db.execute(*mirror_pair_write(x, y, pair_x, pair_y, synced, only_new)).rowcount <= 0:
        return False
    for cid, blob in ((x, held_x), (y, held_y)):
        db.execute("UPDATE mirror_copies SET held=? WHERE id=?", (blob, cid))
    return True


def mirror_combine_copies(db, keep, drop, merge, codec, maximum):
    kept_for, decode, seal = codec
    if keep["grp"] != drop["grp"]:
        merge(keep["grp"], drop["grp"])
    k, d = keep["id"], drop["id"]
    kept = kept_for(k)
    merge_versions(kept, kept_for(d), True, maximum)

    def store(cid, data):
        db.execute("UPDATE mirror_copies SET held=? WHERE id=?", (seal(data) if data else None, cid))

    for row in db.execute("SELECT * FROM mirror_pairs WHERE a=? OR b=?", (d, d)).fetchall():
        other = row["b"] if row["a"] == d else row["a"]
        current = db.execute("SELECT * FROM mirror_pairs WHERE a=? AND b=?", tuple(sorted((k, other)))).fetchone()
        own, peer, replacement = mirror_relink(k, d, row, current)
        for blob in own:
            merge_versions(kept, decode(blob) or {}, False, maximum)
        if peer is not None:
            cid, blob = peer
            theirs = kept_for(cid)
            merge_versions(theirs, decode(blob) or {}, False, maximum)
            store(cid, theirs)
        if replacement is not None:
            db.execute(*mirror_pair_write(k, *replacement, False))
    store(k, kept)
    for query in merge_copy_writes(keep, drop):
        db.execute(*query)


def mirror_place(db, cid, project, location, name_key, seal, combine):
    row = mirror_get_copy(db, cid, False)
    if row is None:
        raise LookupError(cid)
    root, name, folder = location
    key = name_key(name) if root is not None else None
    while True:
        duplicate = db.execute(
            f"SELECT {_COLUMNS} FROM mirror_copies c WHERE agent=? AND id<>? AND (project=? OR root=? AND name_key=?)"
            " ORDER BY id LIMIT 1", (row["agent"], row["id"], project, root, key)).fetchone()
        if duplicate is None:
            break
        keep, drop = (row, duplicate) if row["root"] is not None else (duplicate, row)
        combine(keep, drop)
        row = mirror_get_copy(db, keep["id"], False)
    if project is not None:
        db.execute("UPDATE mirror_copies SET project=? WHERE id=?", (project, row["id"]))
    if root is not None:
        db.execute("UPDATE mirror_copies SET root=?, name_key=?, location=? WHERE id=?",
                   (root, key, seal({"name": name, "folder": folder}), row["id"]))
    return row["id"]


def mirror_adopt_row(db, row, codec, invalid, policy):
    unseal, seal = codec
    exclusions, union, write, merge = policy
    source = db.execute("SELECT grp,id FROM mirror_copies WHERE agent=? AND project=? ORDER BY id LIMIT 1",
                        (row["source"], row["project"])).fetchone()
    if source is None:
        grp = db.execute("INSERT INTO mirror_groups(user_id) VALUES(?)", (row["user_id"],)).lastrowid
        sid = db.execute("INSERT INTO mirror_copies(grp, agent, project) VALUES(?,?,?)",
                         (grp, row["source"], row["project"])).lastrowid
    else:
        grp, sid = source
    try:
        data = unseal(row["location"])
        exclude = data.pop("exclude", None) or []
        blob = seal(data)
    except invalid:
        blob, exclude = row["location"], []
    if exclude:
        try:
            joined = union(exclusions(grp), exclude)
        except invalid:
            joined = []
        if joined:
            write(grp, joined)
    target = db.execute("SELECT * FROM mirror_copies WHERE agent=? AND root=? AND name_key=?",
                        (row["destination"], row["root"], row["name_key"])).fetchone()
    if target is None:
        did = db.execute(
            "INSERT INTO mirror_copies(grp, agent, root, name_key, location) VALUES(?,?,?,?,?)",
            (grp, row["destination"], row["root"], row["name_key"], blob)).lastrowid
    else:
        merge(grp, target["grp"])
        did = target["id"]
    for query in mirror_legacy_pair(sid, did, row):
        db.execute(*query)


def mirror_adopt(db, adopt):
    moved = 0
    failed = []
    rows = db.execute(
        "SELECT m.*, a.user_id FROM project_mirrors m JOIN agents a ON a.id=m.source"
        " WHERE m.id NOT IN (SELECT id FROM mirror_legacy) ORDER BY m.id").fetchall()
    for row in rows:
        db.execute("SAVEPOINT adopt_row")
        try:
            adopt(row)
            moved += 1
        except Exception as error:
            db.execute("ROLLBACK TO adopt_row")
            failed.append(type(error).__name__)
        db.execute("RELEASE adopt_row")
    db.execute("DELETE FROM mirror_groups WHERE id NOT IN (SELECT grp FROM mirror_copies)")
    return moved, failed
