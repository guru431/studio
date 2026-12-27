"""Выбор сохранённых копий и итоги проверок на уже прочитанных данных."""


def management_pairs(text):
    pairs = {}
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        pairs[key.strip()] = value
    return pairs


def backup_retired(daily, migrations, published):
    daily = sorted(daily)
    snapshots = sorted((stamp, p == published, p) for stamp, p in migrations)
    daily_keep = 1 if snapshots else 2
    migration_keep = 1 if daily else 2
    return daily[:-daily_keep] + [path for _, _, path in snapshots[:-migration_keep]]


def backup_integrity(out, verdict):
    out["integrity"] = "ok" if verdict == ["ok"] else "broken"
    if verdict != ["ok"]:
        out["problems"].append("копия повреждена или это не база SQLite")
        return False
    return True


def backup_schema(out, version, current):
    out["schema_from"] = version
    if version < 1:
        out["problems"].append("копия пуста: схемы студии в ней нет")
        return False
    if version > current:
        out["skipped"] = True
        return False
    return True


def backup_relations(out, version, violations, users):
    out["schema_to"] = version
    out["foreign_key_violations"] = sum(1 for _ in violations)
    if out["foreign_key_violations"]:
        out["problems"].append(f"Нарушены связи в базе: {out['foreign_key_violations']}")
    out["users"] = users
    if not users:
        out["problems"].append("в копии нет ни одной учётки")


def backup_secrets(out, name, words, checks):
    count = out[name]
    for ok in checks:
        count["ok" if ok else "failed"] += 1
    if count["failed"]:
        out["problems"].append(f"{words} не расшифрованы: {count['failed']} из "
                               f"{count['ok'] + count['failed']} — проверьте данные копии и STUDIO_DATA_KEY")


def backup_space(out, size, free, reserve):
    if free < size + max(reserve, size // 10):
        out["problems"].append("мало места на диске базы: копию проверить негде")
        return False
    return True


def backup_file(files, expected, actual, regular):
    if actual is None:
        files["missing"] += 1
    elif regular and actual == expected:
        files["present"] += 1
    else:
        files["mismatched"] += 1
    files["checked"] += 1
