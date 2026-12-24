"""Планирование передачи и хранение последних версий. Эталон разработки без сборки Rust."""


SKIP = ["skip", "", 0, 0]
DIR = ["dir", "", 0, 0]


def _source_entry(new, old):
    if new is not None and new[0] == "file" and new[3] is None:
        # Windows не сообщает признак исполнения: сохраняем режим существующего файла POSIX.
        return [*new[:3], old[3] if old is not None and old[0] == "file" else 0]
    return new


def _held(old, new, versions):
    """Правило 3: запись копии `old` источник уже держал (`versions` — его записи по этому пути). Режим файла — часть
    записи: тот же файл с другим режимом проходит, только если новая запись сохраняет режим копии (источник Windows
    режима не знает и сохраняет его), — иначе замена молча сняла бы бит исполнения, поставленный в копии."""
    if old is None or old[0] == "skip":
        return False
    if tuple(old) in versions:
        return True
    return (old[0] == "file" and new is not None and new[0] == "file" and new[3] == old[3]
            and any(entry[:3] == tuple(old[:3]) for entry in versions))


def _unsafe_links(tree):
    for name, entry in tree.items():
        if entry[0] != "link":
            continue
        if entry[1].startswith("/"):
            yield name
            continue
        base = name.split("/")[:-1]
        parts = entry[1].split("/")
        hops = 0
        while parts:
            part = parts.pop(0)
            if part in ("", "."):
                continue
            if part == "..":
                if not base:
                    yield name
                    break
                base.pop()
                continue
            candidate = tree.get("/".join([*base, part]))
            if candidate and candidate[0] == "link":
                hops += 1
                if hops > 40 or candidate[1].startswith("/"):
                    yield name
                    break
                parts[:0] = candidate[1].split("/")
            else:
                base.append(part)


def mirror_plan(source, destination, baseline, windows, held, revised):
    """`held` — `{путь: {(вид, значение, размер, режим)}}`: что источник уже держал на момент своих синхронизаций
    (`mirror_groups.held`). Запись копии из этого набора — не локальное изменение (правило 3, `_held`)."""
    held = held or {}
    target = destination or {}
    previous = baseline or {}
    updates = {}
    remove = []
    changes = []
    conflicts = 0
    skipped = 0
    # Папка со специальным объектом не может быть удалена или заменена целиком.
    protected = set()
    ignored = {path for tree in (source, target) for path, entry in tree.items() if entry == SKIP}
    merged = {**source, **{path: target[path] for path in ignored if path in target}}
    ignored.update(_unsafe_links(merged))
    for path, entry in target.items():
        if path in ignored:
            while "/" in path:
                path = path.rsplit("/", 1)[0]
                protected.add(path)
    for path in sorted(source.keys() | target.keys()):
        old = target.get(path)
        new = _source_entry(source.get(path), old)
        parent = path
        while parent not in ignored and "/" in parent:
            parent = parent.rsplit("/", 1)[0]
        if parent in ignored or path in protected and new != DIR:
            skipped += 1
            changes.append([path, "skipped", False])
            continue
        if old == new:
            continue
        if new is not None:
            updates[path] = new
        deletion = old is not None and (new is None or old[0] != new[0])
        if deletion:
            remove.append(path)
        conflict = path in revised or old != previous.get(path) and not _held(old, new, held.get(path, ()))
        conflicts += int(conflict)
        text = all(entry is None or entry[0] == "file" and entry[2] <= 128 * 1024 for entry in (old, new))
        keepable = old is not None and old[0] == "file"
        change = [path, "removed" if new is None else "added" if old is None else "changed", conflict,
                  text, keepable, deletion]
        if windows and (key := path.casefold()) != path:
            change.append(key)
        changes.append(change)
    return updates, remove, changes, conflicts, skipped


def _ancestors(path):
    while "/" in path:
        path = path.rsplit("/", 1)[0]
        yield path


def mirror_selection(changes, indices, overwrite, updates, remove):
    keys = {change[0]: change[6] for change in changes if len(change) > 6}

    def key(path):
        return keys.get(path, path)

    keep = set()
    for index in indices:
        if index >= len(changes) or len(changes[index]) < 5 or not changes[index][4]:
            raise ValueError("keep")
        keep.add(key(changes[index][0]))
    protected = {parent for path in keep for parent in _ancestors(path)}

    def apply(path):
        path = key(path)
        return path not in keep and path not in protected and all(parent not in keep for parent in _ancestors(path))

    if any(conflict and apply(path) for path, _, conflict, *_ in changes) and not overwrite:
        # `local` — признак для окна («Отправить во все копии» помечает такую копию), слова переводит страница.
        raise ValueError("conflict")
    if keep:
        updates = {path: entry for path, entry in updates.items() if apply(path)}
        remove = [path for path in remove if apply(path)]
        if not updates and not remove:
            raise ValueError("empty")
    return updates, remove


def source_state(raw, previous, pending):
    """Состояние источника пары: его манифест до приведения к платформе, а для путей, не применённых в копии
    (`pending`), — прежняя запись пары, если она есть."""
    result = {path: entry for path, entry in raw.items() if path not in pending}
    result.update((path, previous[path]) for path in pending if previous and path in previous)
    return result


def next_baseline(source, current, previous, updates, remove):
    current = current or {}
    confirmed = {path: entry for path, entry in (previous or {}).items() if path in source or path in current}
    confirmed.update((path, entry) for path, entry in current.items()
                     if entry != SKIP and _source_entry(source.get(path), entry) == entry)
    for path in remove:
        confirmed.pop(path, None)
    confirmed.update(updates)
    return confirmed


def MirrorBatches(updates, chunk):
    reads = []
    left = chunk
    for path, (kind, _, size, _) in updates.items():
        if kind != "file":
            continue
        offset = 0
        while True:
            if len(reads) == 128 or left == 0:
                yield reads
                reads, left = [], chunk
            count = min(size - offset, left)
            reads.append([path, offset, count])
            offset += count
            left -= count
            if offset == size:
                break
    if reads:
        yield reads


def merge_versions(kept, items, multiple, limit):
    for path, values in items.items():
        for entry in values if multiple else [values]:
            if entry[0] != "skip":
                versions = [item for item in kept.get(path, ()) if item != list(entry)]
                kept[path] = [*versions, list(entry)][-limit:]


def grown_versions(kept, previous, current, limit):
    kept = kept.copy()
    merge_versions(kept, previous, False, limit)
    merge_versions(kept, current, False, limit)
    return {path: versions for path, versions in kept.items() if path in current}


def held_versions(kept, others):
    result = {}
    for path, versions in kept.items():
        result.setdefault(path, set()).update(tuple(entry) for entry in versions)
    for tree in others:
        for path, entry in tree.items():
            if entry[0] != "skip":
                result.setdefault(path, set()).add(tuple(entry))
    return result
