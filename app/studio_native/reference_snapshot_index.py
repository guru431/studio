"""Обход каталога резервных копий."""
import os

from .reference_maintenance import backup_listing


def snapshot_directory(folder, pattern, glob):
    if glob:
        names = sorted(p.name for p in folder.glob(pattern))
        return len(names), names[-1] if names else None
    with os.scandir(folder) as entries:
        return backup_listing(entries, pattern)


def snapshot_parts(folder, missing_ok, migration):
    pattern = ".studio-????????.db.part" if migration is None else ".schema-*.db.part"
    for path in folder.glob(pattern):
        if migration is None or migration.fullmatch(path.name[1:-5]):
            path.unlink(missing_ok=missing_ok)
