import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    result = getattr(core, name)(*args)
    assert result == getattr(reference, name)(*args), (name, args)
    return result


def test_section_filters_keep_direct_and_inherited_sources():
    refs = {"transcripts": ("source_media_id", "result_media_id"), "scans": ("source_media_id",),
            "translations": ("source_media_id",), "speeches": ("media_id",)}
    for table in refs:
        same("protected_source_sql", table + ".mcp_source")
        sql = same("protected_record_sql", table)
        assert ("scans.user_id = translations.user_id" in sql) == (table == "translations")
    same("protected_media_sql", refs)
