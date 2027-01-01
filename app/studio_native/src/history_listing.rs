//! Fetch one deduplicated FTS page, then load only that page's titles and snippets.
//! Membership and search scope come from the request handler.
use crate::history_search::{search_items, search_page};
use crate::record_visibility::{search_metadata, search_metadata_queries};
use crate::sqlite::{Db, Obj};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet, PyTuple};
type Dict<'py> = Bound<'py, PyDict>;
type Scope<'py> = (bool, Obj<'py>, (Option<f64>, Option<f64>));
type Display<'py> = (Dict<'py>, Dict<'py>, Obj<'py>, Obj<'py>, Obj<'py>, usize);

#[pyfunction]
pub(super) fn history_find<'py>(
    db: &Obj<'py>,
    uid: i64,
    body: &Obj<'py>,
    query: &Obj<'py>,
    scope: Scope<'py>,
    clauses: (String, String, String),
    display: Display<'py>,
) -> PyResult<Dict<'py>> {
    let py = db.py();
    let (access, hidden, interval) = scope;
    let (titles, thumbnails, sections, mark, tokens, maximum) = display;
    let (previous, sql, args) = crate::history_queries::search_queries(
        uid,
        body,
        query.extract()?,
        access,
        hidden.extract()?,
        interval,
        clauses,
    )?;
    let shown = PySet::empty(py)?;
    if let Some(previous) = previous {
        for row in db.run(&previous, &args)?.try_iter()? {
            shown.add(row?.get_item(0)?)?;
        }
    }
    let limit = body.getattr("limit")?.extract()?;
    let found = db.run(&sql, args)?;
    let result = search_page(&found, &shown, limit);
    found.call_method0("close")?;
    let (rows, more) = result?;
    let page = PyList::new(py, rows)?.into_any();
    let groups = PyList::empty(py);
    let owner = uid.into_pyobject(py)?.into_any();
    for plan in search_metadata_queries(&page, &owner, &titles, &thumbnails)? {
        groups.append(db.call_method1("execute", plan.cast::<PyTuple>()?)?)?;
    }
    let details = search_metadata(groups.as_any(), uid, &hidden, &sections)?;
    let snippets = if query.is_truthy()? && page.is_truthy()? {
        let (sql, args) = crate::record_pages::search_snippets(&page, &mark, &tokens, query)?;
        py.get_type::<PyDict>()
            .call1((db.run(&sql, args)?,))?
            .cast_into::<PyDict>()?
    } else {
        PyDict::new(py)
    };
    let items = search_items(&page, details.as_any(), &snippets, maximum)?;
    Ok(obj!(py,"items"=>items,"more"=>more))
}

#[pyfunction]
pub(super) fn project_history_read<'py>(
    db: &Obj<'py>,
    uid: i64,
    pid: &Obj<'py>,
    chat: &Obj<'py>,
) -> PyResult<Option<Dict<'py>>> {
    let row = db.one(
        "SELECT title FROM chats WHERE id = ? AND project_id = ? AND deleted IS NULL \
                    AND (protected_used = 0 OR user_id = ?)",
        (chat, pid, uid),
    )?;
    if row.is_none() {
        return Ok(None);
    }
    let messages = db.run(
        "SELECT role, content, skill FROM messages WHERE chat_id = ? AND unchosen = 0 \
        AND (role = 'user' OR status IN ('done', 'stopped')) ORDER BY created, rowid",
        (chat,),
    )?;
    Ok(Some(crate::chat_library::shared_dialog(
        &row.get_item("title")?,
        &messages,
    )?))
}

#[pyfunction]
pub(super) fn project_history_preview<'py>(
    db: &Obj<'py>,
    uid: i64,
    pid: &Obj<'py>,
    member: &Obj<'py>,
    body: &Obj<'py>,
    rules: (usize, &str),
    preview: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let (maximum, writable) = rules;
    let (count, page, params) =
        crate::dialog_queries::project_member_queries(pid, member, body, maximum, writable)?;
    let total = db.one(&count, &params)?.get_item(0)?.extract()?;
    let dialogs = db.run(&page, params)?;
    let files = preview.call1((uid, pid))?;
    crate::chat_library::chat_member_preview(
        &dialogs,
        files.cast::<PyList>()?,
        total,
        body.getattr("offset")?.extract()?,
        maximum,
        body.getattr("role")?.extract()?,
    )
}

#[pyfunction]
pub(super) fn project_history_save<'py>(
    db: &Obj<'py>,
    uid: i64,
    pid: &Obj<'py>,
    fields: &Obj<'py>,
    inbox: &Obj<'py>,
    memory: &Obj<'py>,
) -> PyResult<()> {
    db.run(
        "UPDATE chat_projects SET name = ?, description = ?, context = ?, memory_on = ? \
            WHERE id = ? AND user_id = ?",
        (
            fields.get_item(0)?,
            fields.get_item(1)?,
            fields.get_item(2)?,
            fields.get_item(3)?,
            pid,
            uid,
        ),
    )?;
    if inbox.is_truthy()? {
        db.run("UPDATE users SET memory_on = ? WHERE id = ?", (memory, uid))?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn project_history_revoke<'py>(db: &Obj<'py>, uid: Obj<'py>) -> PyResult<i64> {
    let ((pins, first), (members, second)) = crate::project_listing::chat_project_revoke(uid);
    db.run(pins, first)?;
    db.run(members, second)?.getattr("rowcount")?.extract()
}

#[pyfunction]
pub(super) fn project_history_expire(db: &Obj<'_>, now: f64) -> PyResult<()> {
    if !db.getattr("in_transaction")?.is_truthy()?
        && db
            .one(
                "SELECT 1 FROM chat_project_members WHERE expires <= ? LIMIT 1",
                (now,),
            )?
            .is_truthy()?
    {
        db.run(
            "DELETE FROM chat_project_members WHERE expires <= ?",
            (now,),
        )?;
    }
    Ok(())
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(history_find, m)?)?;
    m.add_function(wrap_pyfunction!(project_history_read, m)?)?;
    m.add_function(wrap_pyfunction!(project_history_preview, m)?)?;
    m.add_function(wrap_pyfunction!(project_history_save, m)?)?;
    m.add_function(wrap_pyfunction!(project_history_revoke, m)?)?;
    m.add_function(wrap_pyfunction!(project_history_expire, m)?)?;
    Ok(())
}
