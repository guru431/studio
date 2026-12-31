//! Каталог личных файлов Studio, предпросмотр и выдача проверенного снимка по ссылке.
use crate::download_tickets::personal_link_range;
use crate::link_delivery::file_link_open;
use crate::personal_files::{personal_preview_name, personal_preview_text};
use crate::share_folders::project_link_listing;
use crate::sqlite::Obj;
use pyo3::exceptions::PyOSError;
use pyo3::prelude::*;
use pyo3::types::PyDict;

type Dict<'py> = Bound<'py, PyDict>;
type Pair<'py> = (Obj<'py>, Obj<'py>);
type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Range<'py> = (u16, u64, u64, Dict<'py>, Obj<'py>);

// Источники и ACL одни для списка, поиска по проекту и отбора файлов инструментов.
// Пользовательские значения подставляются отдельно через именованные параметры.
#[pyfunction]
fn studio_file_queries(
    photo_tools: &Obj<'_>,
    video_tools: &Obj<'_>,
    photo_result: &str,
    title_chars: usize,
    policy: &Obj<'_>,
) -> PyResult<(String, String)> {
    let titles = title_chars.saturating_add(1);
    let speeches = policy.call1(("speeches",))?;
    let transcripts = policy.call1(("transcripts",))?;
    let scans = policy.call1(("scans",))?;
    let translations = policy.call1(("translations",))?;
    let sources = format!(
        r#"
WITH section_files(id, section, protected, title, record_id) AS (
    SELECT f.media_id, j.section, COALESCE(s.protected, 1), NULL,
      CASE WHEN (j.section = 'photo' AND j.tool IN {photo_tools} AND m.mime LIKE 'image/%')
             OR (j.section = 'video' AND j.tool IN {video_tools} AND m.mime LIKE 'video/%')
      THEN f.media_id END
      FROM mcp_section_files f JOIN mcp_section_jobs j ON j.id = f.job_id
      JOIN media m ON m.id = f.media_id AND m.user_id = f.user_id
      LEFT JOIN mcp_servers s ON s.id = j.server_id
      WHERE f.user_id = :uid AND f.media_id IS NOT json_extract(j.result, '$.video.source_media_id')
      AND {photo_result}
      AND NOT EXISTS (SELECT 1 FROM mcp_gallery_trash g WHERE g.id = f.media_id AND g.user_id = f.user_id)
    UNION ALL SELECT media_id, 'photo', 0, NULL, id FROM images WHERE user_id = :uid AND deleted IS NULL
    UNION ALL SELECT media_id, 'video', 0, NULL, id FROM videos WHERE user_id = :uid AND deleted IS NULL
    UNION ALL SELECT media_id, 'speech', {speeches},
      substr(text, 1, {titles}), id FROM speeches WHERE user_id = :uid AND deleted IS NULL
    UNION ALL SELECT result_media_id, 'transcribe', {transcripts}, name, id
      FROM transcripts WHERE user_id = :uid AND deleted IS NULL
    UNION ALL SELECT f.media_id, 'transcribe', {transcripts}, NULL, transcripts.id
      FROM transcript_files f JOIN transcripts ON transcripts.id = f.transcript_id AND transcripts.user_id = f.user_id
      WHERE f.user_id = :uid AND transcripts.deleted IS NULL
    UNION ALL SELECT source_media_id, 'ocr', {scans}, NULL, id
      FROM scans WHERE user_id = :uid AND deleted IS NULL AND origin = 'section'
    UNION ALL SELECT source_media_id, 'translate', {translations}, NULL, id
      FROM translations WHERE user_id = :uid AND deleted IS NULL
), chat_files(id, project_id, protected) AS (
    SELECT a.media_id, c.project_id, c.protected_used FROM attachments a JOIN messages m ON m.id = a.message_id
      JOIN chats c ON c.id = m.chat_id WHERE a.user_id = :uid AND c.user_id = :uid AND c.deleted IS NULL
    UNION ALL SELECT f.media_id, c.project_id, c.protected_used FROM chat_media f JOIN chats c ON c.id = f.chat_id
      WHERE f.user_id = :uid AND c.user_id = :uid AND c.deleted IS NULL AND f.deleted IS NULL
), files(id, section, project_id, protected, title, record_id) AS (
    SELECT id, section, NULL, protected, title, record_id FROM section_files
    UNION ALL SELECT id, 'chat', project_id, protected, NULL, NULL FROM chat_files
)
"#
    );
    let mut listing = sources.clone();
    listing.push_str(r#"
SELECT m.id, m.download_name, m.mime, m.size, m.created, m.rel_path, MIN(f.section) AS section,
       MAX(f.protected) AS protected, MAX(f.title) AS title,
       json_group_array(DISTINCT f.record_id) FILTER (WHERE f.section = :section AND f.record_id IS NOT NULL) AS delete_ids
FROM files f
JOIN media m ON m.id = f.id AND m.user_id = :uid
{where}
GROUP BY m.id ORDER BY {order} LIMIT :limit
"#);
    Ok((sources, listing))
}

#[pyfunction]
pub(super) fn personal_document_preview<'py>(
    kind: &str,
    name: &str,
    content: &Obj<'py>,
    media: &Dict<'py>,
    text: &Obj<'py>,
    handlers: Pair<'py>,
) -> PyResult<(bool, Obj<'py>)> {
    let (render, extract) = handlers;
    if kind == "pdf" {
        return Ok((true, render.call1((content, 0))?));
    }
    let path = personal_preview_name(name, kind == "text", media, text)?;
    let value = extract.call1((path, content))?;
    Ok((false, personal_preview_text("text", &value)?))
}

#[pyfunction]
pub(super) fn personal_download_card<'py>(
    row: &Obj<'py>,
    name: &Obj<'py>,
    size: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let expires = row.get_item("expires")?;
    if let Ok(entries) = size.cast::<PyDict>() {
        return project_link_listing(name, &expires, &row.get_item("remaining")?, entries);
    }
    Ok(obj!(row.py(),"name"=>name,"size"=>size,"expires"=>expires))
}

#[pyfunction]
pub(super) fn personal_issue_cookie<'py>(
    row: &Obj<'py>,
    entries: &Obj<'py>,
    item: &Obj<'py>,
    cookie: &Obj<'py>,
    now: &Obj<'py>,
    lifetime: usize,
    handlers: (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>),
) -> PyResult<Obj<'py>> {
    let (digest, encrypt, gone, response) = handlers;
    let Some(ticket) = file_link_open(cookie, row, now, entries, item, &digest)? else {
        return Err(PyErr::from_value(gone.call0()?));
    };
    let opened = encrypt
        .call1((ticket,))?
        .call_method1("decode", ("ascii",))?;
    let options = obj!(row.py(),"max_age"=>lifetime,"path"=>"/f/file","secure"=>true,"httponly"=>true,"samesite"=>"strict");
    response.call_method("set_cookie", (cookie, opened), Some(&options))?;
    Ok(response)
}

#[pyfunction]
pub(super) fn personal_snapshot_range<'py>(
    request: &Obj<'py>,
    row: &Obj<'py>,
    name: &Obj<'py>,
    issued: &Obj<'py>,
    lifetime: &Obj<'py>,
    headers: &Dict<'py>,
    disposition: &Obj<'py>,
) -> PyResult<Range<'py>> {
    let value = request
        .getattr("headers")?
        .call_method1("get", ("range", ""))?;
    let (status, start, length, out) = personal_link_range(
        value.extract()?,
        row.get_item("size")?.extract()?,
        headers,
        &disposition.call1((name,))?,
    )?;
    let link = row.get_item("expires")?;
    let cookie = issued.add(lifetime)?;
    let expires = if cookie.lt(&link)? { cookie } else { link };
    Ok((status, start, length, out, expires))
}

#[pyfunction]
pub(super) fn personal_snapshot_sent(
    chunk: &Obj<'_>,
    remaining: u64,
    context: Triple<'_>,
) -> PyResult<u64> {
    let (lid, session, live) = context;
    live.call1((lid, session))?;
    let length = chunk.len()? as u64;
    if length == 0 {
        return Err(PyOSError::new_err("file snapshot ended early"));
    }
    remaining
        .checked_sub(length)
        .ok_or_else(|| PyOSError::new_err("file snapshot exceeds range"))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(studio_file_queries, m)?)?;
    m.add_function(wrap_pyfunction!(personal_document_preview, m)?)?;
    m.add_function(wrap_pyfunction!(personal_download_card, m)?)?;
    m.add_function(wrap_pyfunction!(personal_issue_cookie, m)?)?;
    m.add_function(wrap_pyfunction!(personal_snapshot_range, m)?)?;
    m.add_function(wrap_pyfunction!(personal_snapshot_sent, m)?)?;
    Ok(())
}
