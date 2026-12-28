"""Подготовка сверки, передача выбранных путей и контрольная запись пары."""
from .reference_agent_json import json_decode, mirror_digest
from .reference_mirror_catalog import mirror_get_copy
from .reference_mirror_plan import mirror_bytes, mirror_chunk_bytes
from .reference_mirror_store import mirror_commit_pair
from .reference_mirror_transfer import mirror_same_address, mirror_started, mirror_states
from .reference_mirrors import MirrorBatches


class MirrorTransfer:
    def __init__(self, comparison, selected, select, chunk):
        if comparison.result["plan"] != selected.plan:
            raise ValueError("plan")
        self.updates, self.remove = select(comparison.result, selected, comparison.updates, comparison.remove)
        if not chunk:
            raise ValueError("chunk")
        self.total = mirror_bytes(self.updates)
        self.submit = bool(self.updates or self.remove or comparison.current is None)
        self.batches = MirrorBatches(self.updates, chunk)

    def begin(self, progress):
        progress.update(bytes=0, total=self.total)
        return self.submit

    def __iter__(self):
        return self

    def __next__(self):
        return next(self.batches)

    @staticmethod
    def chunks(reads, data):
        chunks = data.get("chunks")
        return chunks, mirror_chunk_bytes(reads, chunks)

    def application(self, comparison, latest, parse, portable):
        fresh = portable(parse(latest), comparison.platform, comparison.source_platform)
        if fresh != comparison.entries:
            return None
        options = dict(expected=mirror_digest(comparison.current), updates=self.updates, remove=self.remove,
                       **comparison.to, **comparison.exclude)
        if comparison.revisions is not None:
            options["revisions"] = True
        return options

    def states(self, comparison, reported):
        return mirror_states(comparison, self.updates, self.remove, reported)


def mirror_pair_requests(mine, other, location, links, automatic, groups, helpers):
    exclude_for, reasons, revision_flag = helpers
    aid, source, destination = mine["agent"], mine["id"], other["agent"]
    cid = other["id"]
    to = {"root": other["root"], "name": location["name"]}
    exclude = exclude_for(mine["grp"], (aid, destination))
    pair = groups.pair(source, cid)
    peer = links.get(destination)
    collect = bool(peer and peer.hello.get(revision_flag) is True)
    known = groups.file_revisions(cid) if collect else {}
    held = None if automatic else groups.held_blobs(source)
    scan = dict(project=mine["project"], **exclude, **reasons(aid))
    target = dict(**to, **exclude, **reasons(destination))
    if collect:
        target["revisions"] = True
    return to, exclude, pair, (collect, known, held), scan, target


def mirror_record_sync(db, ids, prepared, settings, addresses, check, groups):
    x, y = ids
    synced, first, revisions = settings
    for row in addresses:
        check(row)
    if prepared[0] is None:
        snap = groups.snapshot(x, y)
        blobs = groups.compute(snap, *prepared[1])
    else:
        snap, blobs = prepared
    saved = mirror_commit_pair(db, x, y, snap, blobs, synced, first)
    if saved:
        groups.save_file_revisions(y, revisions)
    return saved


def mirror_begin_manual(mine, other, transfers, results, limits):
    maximum, remembered = limits
    if other["agent"] in transfers or len(transfers) >= maximum:
        return None
    return mirror_started(results, mine["id"], other["id"], remembered, {})


def mirror_resolution(db, row, update, place):
    current = mirror_get_copy(db, row["id"], False)
    if current is None:
        return None
    if not mirror_same_address(row, current):
        raise ValueError("changed")
    return place(row["id"], **update)


def mirror_discovery_query(row, metadata, where_):
    if row["root"] is None:
        return "mirror_identity", {"project": row["project"]}
    target = {"root": row["root"], "name": where_(row)["name"]}
    if metadata:
        target["metadata_only"] = True
    return "mirror_destination", target


def mirror_address(row, decrypt):
    if row["root"] is None:
        return None
    data = json_decode(decrypt(row["location"]))
    return {"name": data.get("name"), "folder": data.get("folder")}


def mirror_display_address(row, location, invalid):
    try:
        value = location(row)
    except invalid:
        return {"name": None, "folder": None, "reenter": True}
    return value if value is not None else {"name": None, "folder": None, "unknown": True}


def mirror_preview_destinations(items, read):
    return [read(aid) for aid in dict.fromkeys(item["destination"] for item in items)]


def mirror_destination_valid(target, project, expected, metadata):
    folder = target.get("folder")
    if target.get("pid") != project or folder != expected:
        raise ValueError("changed")
    if not (target.get("exists") is True if metadata else target.get("entries") is not None):
        raise ValueError("missing")
    return folder
