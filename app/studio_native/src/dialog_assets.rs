//! Статистика и страницы чата, состав архива, вложения и группы корзины личного проекта.
use crate::chat_library::{project_file_bindings, project_trash_bindings};
use crate::conversation::{attachment_views, conversation_page, scan_groups};
use crate::counters::{chat_stats, prior_dialog};
use crate::dialog_delivery::dialog_prior_queries;
use crate::dialog_exports::{
    dialog_archive_queries, dialog_budget_query, dialog_file_queries, dialog_stats_queries,
    dialog_version_queries,
};
use crate::dialog_mutations::{dialog_consent_query, draft_query};
use crate::dialog_output::chat_archive_results;
use crate::dialog_queries::{dialog_dependencies_query, dialog_page_query, project_trash_queries};
use crate::dialog_rows::usage_budget;
use crate::project_listing::{project_folder_hidden, project_folder_query};
use crate::project_tree::project_totals;
use crate::reasoning::dialog_attachments;
use crate::reply_export::chat_archive_size;
use crate::sqlite::{Db, Obj};
use crate::versions::{dialog_files, session_versions};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet, PyString, PyTuple};
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Pair<'py> = (Obj<'py>, Obj<'py>);
type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Page<'py> = (List<'py>, Option<Obj<'py>>);
type Archive<'py> = (List<'py>, List<'py>);

fn execute<'py>(db: &Obj<'py>, query: Obj<'py>) -> PyResult<Obj<'py>> {
    db.call_method1("execute", query.cast_into::<PyTuple>()?)
}

#[pyfunction]
pub(super) fn dialog_usage<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    by: &str,
    zone: &Obj<'py>,
    period: Pair<'py>,
    projects: (String, String),
    budget: Option<Pair<'py>>,
) -> PyResult<Dict<'py>> {
    let queries = dialog_stats_queries(uid, by, &period.0, &period.1, &projects.0, &projects.1)?;
    let names = queries.get_item(0)?;
    let known = PyDict::new(db.py());
    if !names.is_none() {
        for row in execute(db, names)?.try_iter()? {
            let row = row?;
            known.set_item(row.get_item(0)?, row.get_item(1)?)?;
        }
    }
    let out = chat_stats(&execute(db, queries.get_item(1)?)?, &known, by, zone)?;
    if let Some((midnight, end)) = budget {
        let row =
            execute(db, dialog_budget_query(uid, &midnight, &end)?)?.call_method0("fetchone")?;
        out.set_item(
            "budget",
            usage_budget(&row.get_item(0)?, &row.get_item(1)?)?,
        )?;
    }
    Ok(out)
}

#[pyfunction]
fn dialog_assets<'py>(db: &Obj<'py>, chat: &Obj<'py>, resolve: &Obj<'py>) -> PyResult<List<'py>> {
    let (attachments, stored, history) = asset_rows(db, chat)?;
    dialog_files(&attachments, &stored, chat.extract()?, &history, resolve)
}

pub(super) fn asset_rows<'py>(db: &Obj<'py>, chat: &Obj<'py>) -> PyResult<Triple<'py>> {
    let queries = dialog_file_queries(chat)?;
    let attachments = execute(db, queries.get_item(0)?)?;
    let stored = execute(db, queries.get_item(1)?)?;
    let history = execute(db, queries.get_item(2)?)?.call_method0("fetchall")?;
    Ok((attachments, stored, history))
}

#[pyfunction]
pub(super) fn dialog_version_groups<'py>(
    db: &Obj<'py>,
    chat: &Obj<'py>,
    uid: &Obj<'py>,
    maximum: usize,
) -> PyResult<(List<'py>, bool)> {
    let queries = dialog_version_queries(chat, uid, maximum)?;
    let recent = execute(db, queries.get_item(0)?)?.call_method0("fetchall")?;
    let messages = execute(db, queries.get_item(1)?)?;
    session_versions(recent.cast::<PyList>()?, &messages, maximum)
}

#[pyfunction]
pub(super) fn dialog_archive_plan<'py>(
    db: &Obj<'py>,
    chat: &Obj<'py>,
    uid: &Obj<'py>,
    text: &Obj<'py>,
    maximum: usize,
    require: &Obj<'py>,
    resolve: &Obj<'py>,
) -> PyResult<Option<Archive<'py>>> {
    let queries = dialog_archive_queries(chat, uid)?;
    let args = PyList::empty(db.py());
    args.append(uid)?;
    args.append(false)?;
    for item in execute(db, queries.get_item(0)?)?.try_iter()? {
        args.append(item?.get_item(0)?)?;
    }
    require.call1(args.to_tuple())?;
    let local = PyList::empty(db.py());
    for i in [1, 2] {
        for entry in execute(db, queries.get_item(i)?)?.try_iter()? {
            let row = entry?;
            local.append((
                row.get_item(0)?,
                row.get_item(1)?,
                row.get_item(2)?,
                row.get_item(3)?,
            ))?;
        }
    }
    let history = execute(db, queries.get_item(3)?)?;
    let (copies, results) = chat_archive_results(&history, resolve)?;
    local.call_method1("extend", (copies,))?;
    if chat_archive_size(text, &local)?.gt(maximum)? {
        return Ok(None);
    }
    Ok(Some((local, results)))
}

#[pyfunction]
pub(super) fn dialog_page_rows<'py>(
    db: &Obj<'py>,
    chat: &Obj<'py>,
    limit: usize,
    before: &Obj<'py>,
    since: &Obj<'py>,
) -> PyResult<Option<Page<'py>>> {
    let none = db.py().None().into_bound(db.py());
    let point = if before.is_none() && since.is_none() {
        none.clone()
    } else {
        let boundary = if before.is_none() { since } else { before };
        db.one(
            "SELECT created, rowid FROM messages WHERE chat_id = ? AND id = ? \
                AND role = 'user' AND unchosen = 0",
            (chat, boundary),
        )?
    };
    let Some((sql, args, current)) = dialog_page_query(chat, before, since, &point)? else {
        return Ok(None);
    };
    conversation_page(
        &db.run(&sql, args)?,
        limit,
        current.as_ref().unwrap_or(&none),
    )
    .map(Some)
}

#[pyfunction]
pub(super) fn dialog_prior_summary<'py>(
    db: &Obj<'py>,
    chat: &Obj<'py>,
    start: &Obj<'py>,
    fields: &Dict<'py>,
    running: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let queries = dialog_prior_queries(chat, start)?;
    let messages = execute(db, queries.get_item(0)?)?;
    let attachments = execute(db, queries.get_item(1)?)?;
    prior_dialog(&messages, &attachments, fields, running)
}

#[pyfunction]
pub(super) fn dialog_attachment_views<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    chat: &Obj<'py>,
    atts: &Dict<'py>,
    protected: bool,
    handlers: Triple<'py>,
) -> PyResult<Dict<'py>> {
    let py = db.py();
    let (running, large, kind) = handlers;
    let (rows, docs, linked) = dialog_attachments(atts)?;
    let (scans, rescan) = if docs.is_empty() {
        (PyDict::new(py), PySet::empty(py)?)
    } else {
        let (sql, args) = dialog_dependencies_query(uid, &docs, true)?;
        scan_groups(&db.run(&sql, args)?, &running)?
    };
    let sources = PySet::empty(py)?;
    if !linked.is_empty() {
        let (sql, args) = dialog_dependencies_query(uid, &linked, false)?;
        for row in db.run(&sql, args)?.try_iter()? {
            sources.add(row?.get_item(0)?)?;
        }
    }
    let excerpts = PySet::empty(py)?;
    if !docs.is_empty() {
        for id in large.call1((chat,))?.try_iter()? {
            excerpts.add(id?)?;
        }
    }
    attachment_views(
        &rows, &scans, &sources, &rescan, &excerpts, protected, &kind,
    )
}

#[pyfunction]
pub(super) fn dialog_open_uploads<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    ids: &Obj<'py>,
    protected: &Obj<'py>,
    through_cleaner: bool,
    require: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let Some((sql, args)) = draft_query(uid, ids, false)? else {
        return Ok(PyList::empty(db.py()).into_any());
    };
    let rows = db.all(&sql, args)?;
    for row in rows.try_iter()? {
        let row = row?;
        if row.get_item("id")?.is_none() {
            return Ok(PyString::new(db.py(), "gone").into_any());
        }
        require.call1((uid, protected, row.get_item("media_id")?))?;
        if row.get_item("cleaner_used")?.is_truthy()? && !through_cleaner {
            return Ok(PyString::new(db.py(), "cleaner").into_any());
        }
    }
    Ok(rows)
}

#[pyfunction]
pub(super) fn dialog_transcript_consent<'py>(
    db: &Obj<'py>,
    chat: &Obj<'py>,
    endpoint: &Obj<'py>,
    model: &Obj<'py>,
    confirmed: bool,
) -> PyResult<(bool, Option<String>)> {
    let last=db.one("SELECT m.created, m.rowid FROM messages m JOIN attachments a ON a.message_id = m.id \
                     WHERE m.chat_id = ? AND a.source_transcript_id IS NOT NULL ORDER BY m.created DESC, m.rowid DESC LIMIT 1",(chat,))?;
    if last.is_none() {
        return Ok((false, None));
    }
    let (recipient, (sql, args)) = dialog_consent_query(chat, endpoint, model, &last)?;
    let approved = confirmed || !db.one(sql, args)?.is_none();
    Ok((!approved, approved.then_some(recipient)))
}

#[pyfunction]
pub(super) fn project_bind_attachments<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    message: &Obj<'py>,
    saved: &List<'py>,
    names: &List<'py>,
    uuid: &Obj<'py>,
    now: &Obj<'py>,
) -> PyResult<()> {
    let ids = PyList::empty(db.py());
    for _ in 0..saved.len() {
        ids.append(uuid.call0()?.getattr("hex")?)?;
    }
    let (updates, attachments) =
        project_file_bindings(uid, message, saved, names, &ids, &now.call0()?)?;
    db.batch(
        "UPDATE media SET download_name = ? WHERE id = ? AND user_id = ?",
        updates,
    )?;
    db.batch("INSERT INTO attachments(id,user_id,message_id,kind,name,media_id,chars,created,artifact_name) \
              VALUES (?,?,?,'document',?,?,0,?,?)",attachments)
}

#[pyfunction]
pub(super) fn project_directory_sizes<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    pid: &Obj<'py>,
    parent: &Obj<'py>,
    children: &List<'py>,
    handlers: Pair<'py>,
    protected: &str,
) -> PyResult<Dict<'py>> {
    let (now, restricted) = handlers;
    let (folders, query) = project_folder_query(pid, parent, children, &now)?;
    let Some((sql, args)) = query else {
        return Ok(PyDict::new(db.py()));
    };
    let rows = db.all(sql, args)?.cast_into::<PyList>()?;
    let (hidden, shared) = project_folder_hidden(uid, pid, &rows, &restricted, protected)?;
    if let Some((sql, args)) = shared {
        for row in db.run(&sql, args)?.try_iter()? {
            let row = row?;
            hidden.call_method1("add", ((row.get_item(0)?, row.get_item(1)?),))?;
        }
    }
    project_totals(folders.extract()?, &rows, &hidden)
}

#[pyfunction]
pub(super) fn project_archive_tree<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    pid: &Obj<'py>,
    selected: &Obj<'py>,
    now: &Obj<'py>,
    handlers: Pair<'py>,
) -> PyResult<()> {
    let (require, uuid) = handlers;
    let ((sql, args), (delete, ids)) = project_trash_queries(pid, selected)?;
    let rows = db.all(&sql, args)?.cast_into::<PyList>()?;
    for row in &rows {
        require.call1((uid, row))?;
    }
    // Системный каталог результатов может попадать в корзину несколько раз с одним живым id.
    let archived = PyDict::new(db.py());
    for row in &rows {
        archived.set_item(row.get_item("id")?, uuid.call0()?.getattr("hex")?)?;
    }
    let values = project_trash_bindings(&rows, &archived, now, uid, pid)?;
    db.batch("INSERT INTO project_file_trash(id, root_id, deleted, actor, project_id, user_id, parent_id, name, \
              created, mtime, media_id, source_section, sources, ttl_days) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",values)?;
    db.run(&delete, ids)?;
    let parent = selected.get_item(0)?.get_item("parent_id")?;
    if !parent.is_none() {
        crate::project_sharing::dialog_folder_touch(db, now, &parent, pid)?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn project_expire_files<'py>(
    db: &Obj<'py>,
    pid: &Obj<'py>,
    now: &Obj<'py>,
    visible: &Obj<'py>,
    trash: &Obj<'py>,
) -> PyResult<()> {
    if db.getattr("in_transaction")?.is_truthy()? {
        return Ok(());
    }
    let rows=db.all("SELECT f.* FROM chat_project_files f \
                     WHERE f.expires_at<=? AND f.media_id IS NOT NULL AND (? IS NULL OR f.project_id=?) \
                     ORDER BY f.expires_at LIMIT 256",(now.call0()?,pid,pid))?;
    for row in rows.try_iter()? {
        let row = row?;
        let owner = row.get_item("user_id")?;
        if visible
            .call1((&owner, row.get_item("media_id")?))?
            .is_truthy()?
        {
            trash.call1((
                owner,
                row.get_item("project_id")?,
                PyList::new(db.py(), [row])?,
            ))?;
        }
    }
    Ok(())
}

#[pyfunction]
pub(super) fn project_purge_trash<'py>(
    db: &Obj<'py>,
    edge: &Obj<'py>,
    referenced: &Obj<'py>,
    queue: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let rows = db.all(
        "SELECT DISTINCT t.user_id, t.media_id, m.rel_path FROM project_file_trash t \
                     JOIN media m ON m.id=t.media_id WHERE t.deleted < ?",
        (edge,),
    )?;
    let count = db
        .run("DELETE FROM project_file_trash WHERE deleted < ?", (edge,))?
        .getattr("rowcount")?;
    for row in rows.try_iter()? {
        let row = row?;
        let author = row.get_item(0)?;
        let mid = row.get_item(1)?;
        if !referenced.call1((&author, &mid))?.is_truthy()? {
            let files = PyList::new(db.py(), [(&mid, row.get_item(2)?)])?;
            queue.call1((&author, files))?;
            db.run("DELETE FROM media WHERE user_id=? AND id=?", (author, mid))?;
        }
    }
    Ok(count)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(dialog_usage, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_assets, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_version_groups, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_archive_plan, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_page_rows, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_prior_summary, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_attachment_views, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_open_uploads, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_transcript_consent, m)?)?;
    m.add_function(wrap_pyfunction!(project_bind_attachments, m)?)?;
    m.add_function(wrap_pyfunction!(project_directory_sizes, m)?)?;
    m.add_function(wrap_pyfunction!(project_archive_tree, m)?)?;
    m.add_function(wrap_pyfunction!(project_expire_files, m)?)?;
    m.add_function(wrap_pyfunction!(project_purge_trash, m)?)?;
    Ok(())
}
