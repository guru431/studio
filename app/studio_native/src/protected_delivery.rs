//! Политика назначения и происхождения медиа, в том числе после удаления источника MCP.
use crate::{source_policy::protected_media_sql, sqlite::Obj};
use pyo3::prelude::*;
use pyo3::types::PyDict;

#[pyfunction]
fn protected_api_model(conn: &Obj<'_>, outside: &Obj<'_>) -> PyResult<bool> {
    Ok(!conn.is_none()
        && !conn.getattr("cleaner")?.is_truthy()?
        && !conn.getattr("routed")?.is_truthy()?
        && !outside.call1((conn,))?.is_truthy()?)
}

#[pyfunction]
fn protected_mcp_model(item: &Obj<'_>, outside: &Obj<'_>) -> PyResult<bool> {
    Ok(!item.is_none()
        && (item.get_item("protected")?.is_truthy()?
            || !outside.call1((item.get_item("url")?,))?.is_truthy()?))
}

const ATTACHED: &str = "
    SELECT a.media_id, c.user_id, c.project_id, c.protected_used, c.deleted
      FROM attachments a JOIN messages msg ON msg.id = a.message_id
      JOIN chats c ON c.id = msg.chat_id AND a.user_id = c.user_id
    UNION ALL
    SELECT cm.media_id, c.user_id, c.project_id, c.protected_used, COALESCE(c.deleted, cm.deleted)
      FROM chat_media cm JOIN chats c ON c.id = cm.chat_id AND cm.user_id = c.user_id
";

#[pyfunction]
fn protected_file_queries(py: Python<'_>) -> PyResult<(String, &'static str, String)> {
    let refs = obj!(py, "transcripts"=>("source_media_id","listen_media_id","result_media_id"),
                       "scans"=>("source_media_id",),"speeches"=>("media_id","previous_media_id"),
                       "translations"=>("source_media_id",));
    let sections = protected_media_sql(&refs)?;
    // Текущий флаг сервера применяется и к материалам, прикреплённым до его изменения.
    let protected = format!(
        "
    SELECT media_id, user_id FROM protected_chat_media
    UNION ALL
    SELECT media_id, user_id FROM (
{ATTACHED}
    ) WHERE protected_used = 1
    UNION ALL
    SELECT f.media_id, f.user_id FROM mcp_section_files f
      JOIN mcp_section_jobs j ON j.id = f.job_id AND j.user_id = f.user_id
      LEFT JOIN mcp_servers s ON s.id = j.server_id
      WHERE COALESCE(s.protected, 1) = 1
    UNION ALL
    SELECT f.media_id, f.user_id FROM chat_project_files f
      JOIN chat_project_mcp_sources source ON source.file_id = f.id
      LEFT JOIN mcp_servers s ON s.id = source.server_id
      WHERE COALESCE(s.protected, 1) = 1
    UNION ALL
SELECT f.media_id, f.user_id FROM project_file_trash f JOIN json_each(f.sources) source
LEFT JOIN mcp_servers s ON s.id = source.value WHERE COALESCE(s.protected, 1) = 1
UNION ALL
{sections}"
    );
    Ok((sections, ATTACHED, protected))
}

#[pyfunction]
fn protected_require_delivery(
    uid: &Obj<'_>,
    trusted: &Obj<'_>,
    ids: &Obj<'_>,
    check: &Obj<'_>,
    error: &Obj<'_>,
) -> PyResult<()> {
    if !trusted.is_truthy()? && check.call1((uid, ids))?.is_truthy()? {
        let detail = obj!(uid.py(),"code"=>"protected","message"=>"Нельзя отправить защищённый файл внешней модели");
        return Err(PyErr::from_value(error.call1((409, detail))?));
    }
    Ok(())
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(protected_api_model, m)?)?;
    m.add_function(wrap_pyfunction!(protected_mcp_model, m)?)?;
    m.add_function(wrap_pyfunction!(protected_file_queries, m)?)?;
    m.add_function(wrap_pyfunction!(protected_require_delivery, m)?)?;
    Ok(())
}
