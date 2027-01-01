//! Content changes after server-side permission checks. Never lose MCP provenance
//! when a temporary file becomes a permanent personal copy.
use crate::knowledge_context::knowledge_intro_query;
use crate::knowledge_queries::{checked_groups, knowledge_filter};
use crate::retrieval::knowledge_dates;
use crate::sqlite::{Db, Obj};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet};
type Dict<'py> = Bound<'py, PyDict>;

#[pyfunction]
pub(super) fn content_groups<'py>(
    db: &Obj<'py>,
    kb_id: &Obj<'py>,
    groups: &Obj<'py>,
) -> PyResult<Bound<'py, PyList>> {
    let (clean, rules) = checked_groups(kb_id, groups, |ids| {
        db.run(
            "SELECT id FROM access_groups WHERE id IN (SELECT value FROM json_each(?))",
            (crate::agent_json::default_json(ids.as_any())?,),
        )
    })?;
    db.run("DELETE FROM kb_rules WHERE kb_id = ?", (kb_id,))?;
    db.batch("INSERT INTO kb_rules(kb_id, group_id) VALUES (?, ?)", rules)?;
    Ok(clean)
}

#[pyfunction]
pub(super) fn content_chat_bases<'py>(
    db: &Obj<'py>,
    chat_id: &Obj<'py>,
    rows: &Obj<'py>,
) -> PyResult<()> {
    db.run("DELETE FROM chat_kbs WHERE chat_id = ?", (chat_id,))?;
    db.batch("INSERT INTO chat_kbs(chat_id, kb_id) VALUES (?, ?)", rows)
}

#[pyfunction]
pub(super) fn content_selection<'py>(
    db: &Obj<'py>,
    docs: &Dict<'py>,
    opts: &Obj<'py>,
    uploaded: &Obj<'py>,
    candidates: usize,
) -> PyResult<(Dict<'py>, Dict<'py>, usize, Option<usize>)> {
    let (sql, args) = knowledge_intro_query(docs)?;
    let dates = knowledge_dates(&db.run(sql, args)?, docs.as_any(), opts, uploaded)?;
    let (subset, limit, recent) =
        knowledge_filter(opts, docs.as_any(), dates.as_any(), candidates)?;
    Ok((dates, subset, limit, recent))
}

#[pyfunction]
pub(super) fn content_available_name<'py>(
    db: &Obj<'py>,
    pid: &Obj<'py>,
    parent: &Obj<'py>,
    name: &Obj<'py>,
    maximum: usize,
) -> PyResult<Option<String>> {
    let exists = db.one(
        "SELECT 1 FROM chat_project_files WHERE project_id=? AND parent_id IS ? AND name_key=?",
        (pid, parent, name.call_method0("casefold")?),
    )?;
    if exists.is_none() {
        return Ok(Some(name.extract()?));
    }
    let names = PySet::empty(db.py())?;
    for row in db
        .run(
            "SELECT name_key FROM chat_project_files WHERE project_id=? AND parent_id IS ?",
            (pid, parent),
        )?
        .try_iter()?
    {
        names.add(row?.get_item(0)?)?;
    }
    crate::project_tree::available_project_name(name.extract()?, names.as_any(), maximum)
}

#[pyfunction]
pub(super) fn content_preserve<'py>(
    db: &Obj<'py>,
    row: &Obj<'py>,
    uid: i64,
    pid: &Obj<'py>,
    item_id: &Obj<'py>,
    title: &Obj<'py>,
    create: (Obj<'py>, Obj<'py>, Obj<'py>),
) -> PyResult<()> {
    let (copy_id, now, add) = create;
    add.call1((
        &copy_id,
        uid,
        pid,
        row.get_item("parent_id")?,
        title,
        now.call0()?,
        row.get_item("media_id")?,
        row.get_item("source_section")?,
        row.get_item("mtime")?,
    ))?;
    db.run(
        "INSERT INTO chat_project_mcp_sources(file_id,server_id) \
            SELECT ?,server_id FROM chat_project_mcp_sources WHERE file_id=?",
        (copy_id, item_id),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn content_summary<'py>(
    db: &Obj<'py>,
    chat: &Obj<'py>,
    upto: &Obj<'py>,
    summary: &Obj<'py>,
    clock: &Obj<'py>,
) -> PyResult<bool> {
    if db
        .one(
            "SELECT 1 FROM messages WHERE id = ? AND chat_id = ?",
            (upto, chat),
        )?
        .is_none()
    {
        return Ok(false);
    }
    db.run(
        "UPDATE chats SET summary = ?, summary_upto = ?, summary_at = ? WHERE id = ?",
        (summary, upto, clock.call0()?, chat),
    )?;
    Ok(true)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(content_groups, m)?)?;
    m.add_function(wrap_pyfunction!(content_chat_bases, m)?)?;
    m.add_function(wrap_pyfunction!(content_selection, m)?)?;
    m.add_function(wrap_pyfunction!(content_available_name, m)?)?;
    m.add_function(wrap_pyfunction!(content_preserve, m)?)?;
    m.add_function(wrap_pyfunction!(content_summary, m)?)?;
    Ok(())
}
