from pathlib import PurePosixPath
import re
from types import SimpleNamespace

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    expected = getattr(reference, name)(*args)
    result = getattr(core, name)(*args)
    assert result == expected, name
    return result


def test_verification_and_rotation_use_the_same_conditions():
    tables = (("old", "Label", (("a", "secret"), ("b", "data", "valid = 1"))),)
    reads, updates = same("backup_catalog", tables)
    assert "secret IS NOT NULL" in reads[0][2] and "valid = 1" in reads[0][2]
    assert updates[1].endswith("WHERE valid = 1")
    for ok, skipped, backup in [(True, False, "db"), (False, True, "db"), (False, False, None), (False, False, "db")]:
        values = []
        for api in (reference, core):
            result = dict(skipped=skipped, backup=backup, problems=[] if ok or skipped else ["fail"])
            api.backup_complete(result, 0.125)
            values.append((result, api.backup_status(result)))
        assert values[0] == values[1]


def test_daily_and_schema_copies_keep_the_newest():
    files = [PurePosixPath(f"studio-202610{n}.db") for n in ("09", "10", "11", "xx")]
    pattern = re.compile(r"schema-([0-9]+)")
    migrations = list(map(PurePosixPath, ["schema-001", "schema-002", "other"]))
    same("backup_selection", files, migrations, migrations[1], pattern)
    same("backup_listing", files, "studio-????????.db")
    same("backup_listing", [], "studio-????????.db")


def test_media_expected_paths_and_thumbnail_names():
    mid = "f" * 32
    assert same("backup_media", [(2, mid, "u2/./folder//file", 1)]) == {
        "u2/folder/file", f"u2/folder/{mid}.thumb.webp"}
    for path in ["", "u3/file", "u2/../x", "/u2/file"]:
        for api in (reference, core):
            with pytest.raises(ValueError, match="invalid media path"):
                api.backup_media([(2, mid, path, False)])


def test_service_counts_and_admin_effects():
    same("service_counters", 500)
    for admin in (None, True, False):
        changes = SimpleNamespace(is_admin=admin, password=None, disabled=False)
        same("admin_effects", dict(is_admin=0, ldap_guid=None), changes)
        changes.password = "example"
        for api in (reference, core):
            with pytest.raises(ValueError, match="ldap_password"):
                api.admin_effects({"is_admin": 0, "ldap_guid": "x"}, changes)
