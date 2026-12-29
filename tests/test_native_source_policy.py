from studio_native import core


def test_section_filters_keep_direct_and_inherited_sources(golden):
    refs = {"transcripts": ("source_media_id", "result_media_id"), "scans": ("source_media_id",),
            "translations": ("source_media_id",), "speeches": ("media_id",)}
    for table in refs:
        golden(core.protected_source_sql, table + ".mcp_source")
        sql = golden(core.protected_record_sql, table)
        assert ("scans.user_id = translations.user_id" in sql) == (table == "translations")
    golden(core.protected_media_sql, refs)
