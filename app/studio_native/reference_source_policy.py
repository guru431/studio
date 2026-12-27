"""SQL защиты уже сохранённых материалов. Имена полей и таблиц принадлежат серверу."""


def protected_source_sql(column: str) -> str:
    """Boolean expression for a stored MCP JSON source. SQL names always come from the caller's code."""
    sid = f"json_extract({column}, '$.server_id')"
    return (f"(CASE WHEN {column} IS NULL THEN 0 WHEN NOT json_valid({column}) THEN 1"
            f" WHEN json_type({column}) <> 'object' THEN 1"
            f" WHEN COALESCE(json_extract({column}, '$.protected'), 0) THEN 1"
            f" WHEN json_type({column}, '$.server_id') = 'integer' AND {sid} > 0"
            " THEN NOT EXISTS (SELECT 1 FROM mcp_servers AS policy_server"
            f" WHERE policy_server.id = {sid} AND NOT policy_server.protected) ELSE 1 END)")


def protected_record_sql(table: str) -> str:
    own_source = protected_source_sql(f"{table}.mcp_source")
    if table != "translations":
        return own_source
    return (f"({own_source} OR EXISTS (SELECT 1 FROM mcp_section_jobs j LEFT JOIN mcp_servers s ON s.id = j.server_id"
            " WHERE j.section = 'translate' AND j.user_id = translations.user_id AND j.id = translations.id"
            " AND json_extract(j.result, '$.translation_id') = translations.id AND (s.id IS NULL OR s.protected))"
            " OR EXISTS (SELECT 1 FROM scans WHERE scans.id = translations.scan_id"
            f" AND scans.user_id = translations.user_id AND {protected_source_sql('scans.mcp_source')}))")


def protected_media_sql(refs):
    return " UNION ALL ".join([
        *(f"SELECT {column} AS media_id, user_id FROM {table} WHERE {protected_record_sql(table)}"
          for table, columns in refs.items() for column in columns),
        "SELECT f.media_id, f.user_id FROM transcript_files f JOIN transcripts"
        f" ON transcripts.id = f.transcript_id AND transcripts.user_id = f.user_id WHERE {protected_record_sql('transcripts')}",
        "SELECT p.media_id, p.user_id FROM scan_pages p JOIN scans"
        f" ON scans.id = p.scan_id AND scans.user_id = p.user_id WHERE {protected_record_sql('scans')}",
    ])
