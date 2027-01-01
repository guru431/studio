//! FTS5 repairs use the same normalized text and triggers as ordinary writes.
use crate::history_search::search_nfc;
use crate::record_visibility::{index_document, search_index_writes};
use crate::sqlite::{Db, Obj, apply, write};
use pyo3::prelude::*;
use pyo3::types::PyDict;

type Filters<'py> = (String, String, Bound<'py, PyDict>);

/// Статические фрагменты запроса. Для FTS5 сохраняем внешний цикл по индексу,
/// а из выдачи исключаем и строки, повторно добавленные триггером после удаления.
#[pyfunction]
fn search_definitions<'py>(
    titles: &Bound<'py, PyDict>,
    characters: usize,
) -> PyResult<Filters<'py>> {
    let mut known = Vec::new();
    let mut trashed = Vec::new();
    let docs = PyDict::new(titles.py());
    let text = format!("substr(COALESCE(text, ''), 1, {characters})");
    for (section, columns) in titles.iter() {
        let name: &str = section.extract()?;
        let table = columns.get_item(0)?;
        let table: &str = table.extract()?;
        known.push(format!("'{name}'"));
        trashed.push(format!("NOT (d.section = '{name}' AND d.item IN (SELECT id FROM {table} WHERE user_id = ? AND deleted IS NOT NULL))"));
        if name == "chat" {
            docs.set_item(name, vec![
                "SELECT 'chat', id, 'title', user_id, model, created, title FROM chats WHERE id = ? AND title IS NOT NULL".to_owned(),
                "SELECT 'chat', m.chat_id, m.id, c.user_id, m.model, m.created, m.content FROM messages m JOIN chats c ON c.id = m.chat_id WHERE m.chat_id = ? AND m.status != 'streaming'".to_owned(),
                format!("SELECT 'chat', m.chat_id, a.id, a.user_id, m.model, m.created, a.name || ' ' || substr(a.text, 1, {characters}) FROM attachments a JOIN messages m ON m.id = a.message_id WHERE m.chat_id = ? AND a.kind = 'document' AND a.text IS NOT NULL")
            ])?;
            continue;
        }
        let body = match name {
            "ocr" | "transcribe" => format!("name || ' ' || {text}"),
            "translate" => format!(
                "name || ' ' || substr(COALESCE(source, ''), 1, {characters}) || ' ' || {text}"
            ),
            _ => columns.get_item(1)?.extract()?,
        };
        docs.set_item(
            name,
            vec![format!(
                "SELECT '{name}', id, '', user_id, model, created, {body} FROM {table} WHERE id = ?"
            )],
        )?;
    }
    Ok((
        format!("+d.section IN ({})", known.join(", ")),
        trashed.join(" AND "),
        docs,
    ))
}

#[pyfunction]
pub(super) fn search_rebuild(
    db: &Obj<'_>,
    titles: &Bound<'_, PyDict>,
    normalized: &str,
) -> PyResult<()> {
    write(db, false, || {
        apply(db, search_index_writes(titles, normalized)?)
    })
}

#[pyfunction]
pub(super) fn search_restore<'py>(
    db: &Obj<'py>,
    section: &str,
    item: &Obj<'py>,
    titles: &Bound<'py, PyDict>,
    docs: &Bound<'py, PyDict>,
) -> PyResult<()> {
    write(db, false, || {
        let ((delete, params), (live, key), writes) = index_document(section, item, titles, docs)?;
        db.run(&delete, params)?;
        if db.one(&live, key)?.is_truthy()? {
            apply(db, writes)?;
        }
        Ok(())
    })
}

#[pyfunction]
pub(super) fn search_compose(db: &Obj<'_>, flag: &str) -> PyResult<usize> {
    write(db, false, || compose(db, flag))
}

fn compose(db: &Obj<'_>, flag: &str) -> PyResult<usize> {
    if !db
        .one("SELECT 1 FROM settings WHERE key = ?", (flag,))?
        .is_none()
    {
        return Ok(0);
    }
    let stale = search_nfc(&db.run(
        "SELECT id, section, item, part, user_id, model, created, body FROM search_docs",
        (),
    )?)?;
    for row in &stale {
        // Delete with the original body before the corresponding insert updates FTS.
        db.run("DELETE FROM search_docs WHERE id = ?", (row.get_item(0)?,))?;
        db.run(
            "INSERT INTO search_docs(id, section, item, part, user_id, model, created, body) \
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            row,
        )?;
    }
    db.run("INSERT INTO settings(key, value) VALUES (?, '1')", (flag,))?;
    Ok(stale.len())
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(search_definitions, m)?)?;
    m.add_function(wrap_pyfunction!(search_rebuild, m)?)?;
    m.add_function(wrap_pyfunction!(search_restore, m)?)?;
    m.add_function(wrap_pyfunction!(search_compose, m)?)?;
    Ok(())
}
