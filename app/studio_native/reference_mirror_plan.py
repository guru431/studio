"""Контракт сверки ревизий, передачи файлов и объединения исключений."""
import re


def mirror_revised(current, revisions, known):
    if revisions is None:
        return set()
    return {path for path, entry in (current or {}).items() if entry[0] == "file"
            and (path not in revisions or revisions[path] != known.get(path))}


def mirror_bytes(updates):
    return sum(info[2] for info in updates.values())


def mirror_result(token, current, project, plan, reasons):
    updates, remove, changes, conflicts, skipped = plan
    return {"plan": token, "exists": current is not None, "project": project,
            "changes": changes, "conflicts": conflicts, "skipped": skipped, "deletions": len(remove),
            "bytes": mirror_bytes(updates), "reasons": reasons}


def mirror_chunk_bytes(reads, chunks):
    if (not isinstance(chunks, list) or len(chunks) != len(reads) or
            any(not isinstance(chunk, list) or len(chunk) != 3 or chunk[:2] != read[:2]
                or not isinstance(chunk[2], str) or len(chunk[2]) != ((read[2] + 2) // 3) * 4
                for chunk, read in zip(chunks, reads))):
        raise ValueError("chunk")
    return sum(read[2] for read in reads)


def mirror_confirmed(changes, updates, remove, state_y, revisions, reported):
    changed = {row[0] for row in changes}
    pending = changed - (set(updates) | set(remove))
    confirmed = {path: value for path, value in (revisions or {}).items()
                 if path in state_y and path not in changed}
    if revisions is not None and isinstance(reported, dict):
        confirmed.update((path, stamp) for path, stamp in reported.items() if path in updates
                         and updates[path][0] == "file" and isinstance(stamp, str)
                         and re.fullmatch(r"[0-9a-f]{32}", stamp))
    return pending, confirmed


def mirror_union(left, right, limit):
    merged = list(dict.fromkeys(left + right))
    if len(merged) > limit:
        raise ValueError("limit")
    return merged
