//! Пакеты строк распознавания, субтитров и переводов. Вызовы модели и SQLite остаются у сервера.
use crate::agent_json::{default_json, json_encode};
use crate::layout::{spot_blocks, spot_lines};
use crate::layout_editor::translation_batch;
use crate::scan_jobs::scan_corrections;
use crate::text::{numbered, parse_numbered};
use crate::translation_io::{scan_notice, subtitle_updates};
use crate::translation_pieces::translation_glossary_rows;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};
use std::collections::HashSet;

type Value<'py> = Bound<'py, PyAny>;
type List<'py> = Bound<'py, PyList>;
type Dict<'py> = Bound<'py, PyDict>;

#[pyfunction]
fn scan_spot_lines<'py>(content: &str, scale: u32, line: &Value<'py>) -> PyResult<Vec<Value<'py>>> {
    spot_lines(content, scale)
        .into_iter()
        .map(|row| line.call1(row))
        .collect()
}

#[pyfunction]
fn scan_spot_groups<'py>(lines: &Value<'py>, gap: f64, heights: f64) -> PyResult<Vec<Dict<'py>>> {
    let mut rows = Vec::new();
    for line in lines.try_iter()? {
        let line = line?;
        rows.push((
            line.getattr("text")?.extract()?,
            line.getattr("box")?.extract()?,
        ));
    }
    spot_blocks(rows, gap, heights)
        .into_iter()
        .map(|(text, (a, b, c, d))| Ok(obj!(lines.py(),"source"=>text,"box"=>vec![a,b,c,d])))
        .collect()
}

#[pyfunction]
pub(super) fn scan_saved_boxes<'py>(
    py: Python<'py>,
    content: &str,
    scale: u32,
) -> PyResult<Value<'py>> {
    let lines = spot_lines(content, scale);
    let rows = PyList::new(
        py,
        lines
            .into_iter()
            .map(|(text, (l, t, r, b))| (text, l, t, r, b)),
    )?;
    json_encode(&rows, false, true, false, None, None)
}

#[pyfunction]
fn scan_revision_rows<'py>(
    sid: &Value<'py>,
    pages: &List<'py>,
    fresh: HashSet<i64>,
    incomplete: &Value<'py>,
    warning: &Value<'py>,
) -> PyResult<(&'static str, List<'py>)> {
    let corrections = scan_corrections(pages, fresh, incomplete, warning)?;
    let rows = PyList::new(
        sid.py(),
        corrections
            .into_iter()
            .map(|(text, warning, n)| (text, warning, sid, n)),
    )?;
    Ok((
        concat!(
            "UPDATE scan_pages SET text = ?, recognized = coalesce(recognized, text), detail = ?",
            " WHERE scan_id = ? AND n = ?"
        ),
        rows,
    ))
}

#[pyfunction]
pub(super) fn scan_coordinates_query<'py>(
    sid: &Value<'py>,
    wanted: &str,
    probe: bool,
) -> (String, (Value<'py>,)) {
    let fields = if probe { "1" } else { "n, media_id" };
    let order = if probe { " LIMIT 1" } else { " ORDER BY n" };
    (
        format!("SELECT {fields} FROM scan_pages WHERE scan_id = ? AND {wanted}{order}"),
        (sid.clone(),),
    )
}

#[pyfunction]
pub(super) fn scan_waiting_count(pages: &Value<'_>) -> PyResult<usize> {
    let mut count = 0;
    for page in pages.try_iter()? {
        count += usize::from(page?.get_item("state")?.eq("waiting")?);
    }
    Ok(count)
}

#[pyfunction]
pub(super) fn translation_numbered(
    batch: &List<'_>,
    parts: usize,
) -> PyResult<(usize, usize, String, String)> {
    let (first, last, stage, sources) = translation_batch(batch, parts)?;
    Ok((first, last, stage, numbered(sources)))
}

#[pyfunction]
pub(super) fn translation_numbered_result(
    batch: &List<'_>,
    answer: &str,
) -> PyResult<Option<Vec<(i64, String)>>> {
    let Some(texts) = parse_numbered(answer, batch.len()) else {
        return Ok(None);
    };
    let mut result = Vec::new();
    for (row, text) in batch.iter().zip(texts) {
        result.push((row.get_item("n")?.extract()?, text));
    }
    Ok(Some(result))
}

#[pyfunction]
pub(super) fn translation_subtitle_updates(
    waiting: &Value<'_>,
    firsts: Vec<usize>,
    completed: &Value<'_>,
    lang: &str,
) -> PyResult<Vec<(usize, String, bool)>> {
    let cached = PyDict::new(completed.py());
    for row in completed.try_iter()? {
        let row = row?;
        cached.set_item(row.get_item("n")?, row.get_item("text")?)?;
    }
    subtitle_updates(waiting, firsts, &cached, lang)
}

#[pyfunction]
pub(super) fn translation_scan_notice<'py>(
    source: &str,
    scan: &Value<'py>,
    pages: &Value<'py>,
    review: &Value<'py>,
    unread: &Value<'py>,
) -> PyResult<Option<Value<'py>>> {
    let (count, check) = scan_notice(source, pages)?;
    if count == 0 {
        return Ok(None);
    }
    let words = if check { review } else { unread };
    words
        .call_method1("format", (count, scan.get_item("pages")?))
        .map(Some)
}

type Glossary = (
    (&'static str, (i64,)),
    (&'static str, Vec<(i64, usize, String, String)>),
    (&'static str, (String, i64)),
);
#[pyfunction]
pub(super) fn translation_set_glossary(uid: i64, body: &Value<'_>) -> PyResult<Glossary> {
    let pairs = translation_glossary_rows(uid, &body.getattr("glossary")?)?;
    Ok((
        ("DELETE FROM translate_glossary WHERE user_id = ?", (uid,)),
        (
            "INSERT INTO translate_glossary(user_id, n, term, translation) VALUES (?, ?, ?, ?)",
            pairs,
        ),
        (
            "UPDATE users SET translate_tone = ? WHERE id = ?",
            (body.getattr("tone")?.extract()?, uid),
        ),
    ))
}

type PreviewQuery<'py> = (&'static str, (Value<'py>,));
#[pyfunction]
pub(super) fn translation_previews_query<'py>(
    ids: &Value<'py>,
) -> PyResult<Option<PreviewQuery<'py>>> {
    if !ids.is_truthy()? {
        return Ok(None);
    }
    Ok(Some((
        concat!(
            "SELECT translation_id, state, source, text, sep FROM translation_parts",
            " WHERE translation_id IN (SELECT value FROM json_each(?)) ORDER BY translation_id, n"
        ),
        (default_json(ids)?,),
    )))
}

#[pyfunction]
pub(super) fn translation_restore_query<'py>(
    uid: i64,
    ids: &Value<'py>,
    condition: &str,
) -> PyResult<(String, (i64, Value<'py>))> {
    Ok((
        format!(
            "SELECT id FROM scans WHERE user_id = ? AND deleted IS NOT NULL AND {condition} AND id IN (SELECT scan_id FROM translations WHERE id IN (SELECT value FROM json_each(?)))"
        ),
        (uid, default_json(ids)?),
    ))
}

#[pyfunction]
pub(super) fn translation_expired_scan<'py>(
    row: &Value<'py>,
    expires: &Value<'py>,
    terminal: &Value<'py>,
    error: &Value<'py>,
) -> PyResult<Option<Value<'py>>> {
    if row.is_none() || !expires.is_none() && row.get_item("deleted")?.ge(expires)? {
        return Ok(None);
    }
    if !terminal.contains(row.get_item("state")?)? {
        let data = obj!(row.py(),"code"=>"running","message"=>"распознавание ещё останавливается — удалите чуть позже");
        return Err(PyErr::from_value(error.call1((409, data))?));
    }
    Ok(Some(row.clone()))
}

#[pyfunction]
pub(super) fn document_visible_query<'py>(
    uid: i64,
    id: &Value<'py>,
    columns: &str,
    translation: bool,
) -> (String, (Value<'py>, i64)) {
    let table = if translation { "translations" } else { "scans" };
    (
        format!("SELECT {columns} FROM {table} WHERE id = ? AND user_id = ? AND deleted IS NULL"),
        (id.clone(), uid),
    )
}

#[pyfunction]
pub(super) fn document_list_filter(hidden: Option<&str>) -> String {
    let mut filter = " AND deleted IS NULL".to_owned();
    if let Some(sql) = hidden.filter(|v| !v.is_empty()) {
        filter.push_str(" AND id NOT IN (");
        filter.push_str(sql);
        filter.push(')');
    }
    filter
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(scan_spot_lines, m)?)?;
    m.add_function(wrap_pyfunction!(scan_spot_groups, m)?)?;
    m.add_function(wrap_pyfunction!(scan_saved_boxes, m)?)?;
    m.add_function(wrap_pyfunction!(scan_revision_rows, m)?)?;
    m.add_function(wrap_pyfunction!(scan_coordinates_query, m)?)?;
    m.add_function(wrap_pyfunction!(scan_waiting_count, m)?)?;
    m.add_function(wrap_pyfunction!(translation_numbered, m)?)?;
    m.add_function(wrap_pyfunction!(translation_numbered_result, m)?)?;
    m.add_function(wrap_pyfunction!(translation_subtitle_updates, m)?)?;
    m.add_function(wrap_pyfunction!(translation_scan_notice, m)?)?;
    m.add_function(wrap_pyfunction!(translation_set_glossary, m)?)?;
    m.add_function(wrap_pyfunction!(translation_previews_query, m)?)?;
    m.add_function(wrap_pyfunction!(translation_restore_query, m)?)?;
    m.add_function(wrap_pyfunction!(translation_expired_scan, m)?)?;
    m.add_function(wrap_pyfunction!(document_visible_query, m)?)?;
    m.add_function(wrap_pyfunction!(document_list_filter, m)?)?;
    Ok(())
}
