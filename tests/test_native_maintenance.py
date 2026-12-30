from pathlib import PurePosixPath
import re
from types import SimpleNamespace

import pytest

from studio_native import core


def test_verification_and_rotation_use_the_same_conditions(golden):
    tables = (("old", "Label", (("a", "sealed"), ("b", "data", "valid = 1"))),)
    reads, updates = golden(core.backup_catalog, tables)
    assert "sealed IS NOT NULL" in reads[0][2] and "valid = 1" in reads[0][2]
    assert updates[1].endswith("WHERE valid = 1")
    for ok, skipped, backup in [(True, False, "db"), (False, True, "db"), (False, False, None), (False, False, "db")]:
        result = dict(skipped=skipped, backup=backup, problems=[] if ok or skipped else ["fail"])
        core.backup_complete(result, 0.125)
        golden.check("backup_complete", (result, core.backup_status(result)))


def test_daily_and_schema_copies_keep_the_newest(golden):
    files = [PurePosixPath(f"studio-202610{n}.db") for n in ("09", "10", "11", "xx")]
    pattern = re.compile(r"schema-([0-9]+)")
    migrations = list(map(PurePosixPath, ["schema-001", "schema-002", "other"]))
    golden(core.backup_selection, files, migrations, migrations[1], pattern)
    assert core.backup_listing(files, "studio-????????.db") == (4, 'studio-202610xx.db')
    assert core.backup_listing([], "studio-????????.db") == (0, None)


def test_media_expected_paths_and_thumbnail_names():
    mid = "f" * 32
    assert core.backup_media([(2, mid, "u2/./folder//file", 1)]) == {
        "u2/folder/file", f"u2/folder/{mid}.thumb.webp"}
    for path in ["", "u3/file", "u2/../x", "/u2/file"]:
        with pytest.raises(ValueError, match="invalid media path"):
            core.backup_media([(2, mid, path, False)])


def test_service_counts_and_admin_effects(golden):
    golden(core.service_counters, 500)
    for admin in (None, True, False):
        changes = SimpleNamespace(is_admin=admin, password=None, disabled=False)
        golden(core.admin_effects, dict(is_admin=0, ldap_guid=None), changes)
        changes.password = "example"
        with pytest.raises(ValueError, match="ldap_password"):
            core.admin_effects({"is_admin": 0, "ldap_guid": "x"}, changes)
