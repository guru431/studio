//! Статические фрагменты SQL для проверки происхождения файлов, включая перевод существующего скана.
use pyo3::prelude::*;
use pyo3::types::PyDict;

#[pyfunction]
pub(super) fn protected_source_sql(column: &str) -> String {
    let sid = format!("json_extract({column}, '$.server_id')");
    format!(
        "(CASE WHEN {column} IS NULL THEN 0 WHEN NOT json_valid({column}) THEN 1 \
             WHEN json_type({column}) <> 'object' THEN 1 \
             WHEN COALESCE(json_extract({column}, '$.protected'), 0) THEN 1 \
             WHEN json_type({column}, '$.server_id') = 'integer' AND {sid} > 0 \
             THEN NOT EXISTS (SELECT 1 FROM mcp_servers AS policy_server \
             WHERE policy_server.id = {sid} AND NOT policy_server.protected) ELSE 1 END)"
    )
}

#[pyfunction]
pub(super) fn protected_record_sql(table: &str) -> String {
    let own = protected_source_sql(&format!("{table}.mcp_source"));
    if table != "translations" {
        return own;
    }
    let scan = protected_source_sql("scans.mcp_source");
    format!(
        "({own} OR EXISTS (SELECT 1 FROM mcp_section_jobs j LEFT JOIN mcp_servers s ON s.id = j.server_id \
             WHERE j.section = 'translate' AND j.user_id = translations.user_id AND j.id = translations.id \
             AND json_extract(j.result, '$.translation_id') = translations.id AND (s.id IS NULL OR s.protected)) \
             OR EXISTS (SELECT 1 FROM scans WHERE scans.id = translations.scan_id \
             AND scans.user_id = translations.user_id AND {scan}))"
    )
}

#[pyfunction]
pub(super) fn protected_media_sql(refs: &Bound<'_, PyDict>) -> PyResult<String> {
    let mut parts = Vec::new();
    for (table, columns) in refs {
        let table = table.extract::<&str>()?;
        let expr = protected_record_sql(table);
        for col in columns.extract::<Vec<String>>()? {
            parts.push(format!(
                "SELECT {col} AS media_id, user_id FROM {table} WHERE {expr}"
            ));
        }
    }
    parts.push(format!(
        "SELECT f.media_id, f.user_id FROM transcript_files f JOIN transcripts \
        ON transcripts.id = f.transcript_id AND transcripts.user_id = f.user_id WHERE {}",
        protected_record_sql("transcripts")
    ));
    parts.push(format!(
        "SELECT p.media_id, p.user_id FROM scan_pages p JOIN scans \
        ON scans.id = p.scan_id AND scans.user_id = p.user_id WHERE {}",
        protected_record_sql("scans")
    ));
    Ok(parts.join(" UNION ALL "))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(protected_source_sql, m)?)?;
    m.add_function(wrap_pyfunction!(protected_record_sql, m)?)?;
    m.add_function(wrap_pyfunction!(protected_media_sql, m)?)?;
    Ok(())
}
