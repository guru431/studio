//! Проекты чата, дерево файлов и поиск. Запросы исполняются на соединении владельца.
//! Обработчик открывает транзакцию и передаёт проверки блокировки и источника данных.
use crate::{
    async_task::{Io, Task, Value},
    chat_library::{chat_project_card, chat_project_fields, chat_project_list},
    dialog_assets::project_bind_attachments,
    dialog_exports::project_file_write,
    dialog_output::project_entries,
    dialog_queries::{project_dialog_files_query, project_member_files_query},
    history_listing::{project_history_expire, project_history_save},
    project_catalog::{
        project_chat_folder, project_chat_matches, project_search_page, project_trash_groups,
    },
    project_library::{
        project_index_write, project_results, project_search_queries, project_tree_query,
    },
    project_listing::{
        chat_project_pin, chat_project_query, project_chat_rows, project_deleted_query,
        project_file_matches, project_index_writes, project_member_preview, project_pending_query,
        project_text_matches, project_trash_visible, project_ttl_query, project_visible_files,
    },
    project_sharing::{
        dialog_folder_touch, dialog_project_create, dialog_project_grant, dialog_project_owner,
        dialog_results_count, dialog_results_project,
    },
    project_tree::count_index,
    sqlite::{Db, Obj, apply, write, write_nested},
};
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::{PyException, PyOSError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};
use std::collections::HashSet;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Pair<'py> = (Obj<'py>, Obj<'py>);
type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Four<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type Search<'py> = (
    Obj<'py>,
    Obj<'py>,
    Obj<'py>,
    Obj<'py>,
    Obj<'py>,
    Obj<'py>,
    Obj<'py>,
);
type Folders<'py> = (
    Obj<'py>,
    Obj<'py>,
    Obj<'py>,
    Obj<'py>,
    Obj<'py>,
    Obj<'py>,
    Obj<'py>,
    Obj<'py>,
);
type Six<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);

fn gone<T>(factory: &Obj<'_>) -> PyResult<T> {
    Err(PyErr::from_value(factory.call0()?))
}

#[pyfunction]
pub(super) fn project_access_read<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    pid: &Obj<'py>,
    now: &Obj<'py>,
    filters: (&str, &str),
    write: bool,
    errors: Pair<'py>,
) -> PyResult<Obj<'py>> {
    project_history_expire(db, now.extract()?)?;
    let (sql, args) = chat_project_query(uid, pid, now, filters.0, filters.1, false)?;
    let row = db.one(&sql, args)?;
    if row.is_none() {
        return gone(&errors.0);
    }
    if write && row.get_item("user_id")?.ne(uid)? && row.get_item("role")?.ne("editor")? {
        return Err(PyErr::from_value(errors.1.call1((
            403,
            obj!(db.py(),"code"=>"readonly","message"=>"проект доступен только для чтения"),
        ))?));
    }
    Ok(row)
}

#[pyfunction]
pub(super) fn project_access_list<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    now: &Obj<'py>,
    filters: (&str, &str),
    memory: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    project_history_expire(db, now.extract()?)?;
    let none = db.py().None().into_bound(db.py());
    let (sql, args) = chat_project_query(uid, &none, now, filters.0, filters.1, true)?;
    let rows = db.run(&sql, args)?;
    chat_project_list(&rows, uid, memory.call1((uid,))?.is_truthy()?)
}

#[pyfunction]
pub(super) fn project_pin_save<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    pid: &Obj<'py>,
    pinned: bool,
    checks: Triple<'py>,
) -> PyResult<Dict<'py>> {
    let (check, access, missing) = checks;
    check.call1((uid,))?;
    if access.call1((uid, pid))?.get_item("inbox")?.is_truthy()? {
        return gone(&missing);
    }
    let (sql, args) = chat_project_pin(pid.clone(), uid.clone(), pinned);
    db.run(sql, args)?;
    Ok(obj!(db.py(),"pinned"=>pinned))
}

#[pyfunction]
pub(super) fn project_save_card<'py>(
    db: &Obj<'py>,
    uid: i64,
    pid: &Obj<'py>,
    body: &Obj<'py>,
    create: bool,
    clock: &Obj<'py>,
    checks: Triple<'py>,
) -> PyResult<Dict<'py>> {
    let (memory, missing, error) = checks;
    let py = db.py();
    let owner = || -> PyResult<Obj<'py>> {
        let row = dialog_project_owner(db, pid, uid.into_pyobject(py)?.as_any())?;
        if row.is_none() {
            return gone(&missing);
        }
        Ok(row)
    };
    let (inbox, name) = if create {
        (py.None().into_bound(py), py.None().into_bound(py))
    } else {
        let row = owner()?;
        let inbox = row.get_item("inbox")?;
        let name = if inbox.is_truthy()? {
            row.get_item("name")?
        } else {
            py.None().into_bound(py)
        };
        (inbox, name)
    };
    let Some(fields) = chat_project_fields(body, &name)? else {
        return Err(PyErr::from_value(error.call1((
            422,
            obj!(py,"code"=>"invalid","message"=>"выберите другое название проекта"),
        ))?));
    };
    if create {
        dialog_project_create(db, pid, uid, fields, clock.call0()?.extract()?)?;
    } else {
        let fields = fields.into_pyobject(py)?;
        project_history_save(
            db,
            uid,
            pid,
            fields.as_any(),
            &inbox,
            &body.getattr("memory_on")?,
        )?;
    }
    let row = owner()?;
    let enabled = row.get_item("inbox")?.is_truthy()? && memory.call1((uid,))?.is_truthy()?;
    chat_project_card(&row, enabled)
}

#[pyfunction]
pub(super) fn project_members_guard<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    pid: &Obj<'py>,
    now: &Obj<'py>,
    missing: &Obj<'py>,
) -> PyResult<()> {
    let row = dialog_project_owner(db, pid, uid)?;
    if row.is_none() || row.get_item("inbox")?.is_truthy()? {
        return gone(missing);
    }
    project_history_expire(db, now.call0()?.extract()?)
}

#[pyfunction]
pub(super) fn project_grant_member<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    pid: &Obj<'py>,
    body: &Obj<'py>,
    terms: &Obj<'py>,
    recipient: &Obj<'py>,
    now: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let member = recipient.call1((uid, body.getattr("login")?))?;
    let term = body.getattr("term")?;
    let expires = if term.is_truthy()? {
        now.call0()?.add(terms.get_item(term)?)?
    } else {
        db.py().None().into_bound(db.py())
    };
    let added = dialog_project_grant(db, pid, &member, &body.getattr("role")?, &expires)?;
    Ok((added != 0).then_some(member))
}

#[pyfunction]
pub(super) fn project_tree_read<'py>(
    db: &Obj<'py>,
    pid: &Obj<'py>,
    target: &Obj<'py>,
    now: &Obj<'py>,
    children: bool,
) -> PyResult<Obj<'py>> {
    let (sql, args) = project_tree_query(pid, target, now, children);
    if children {
        db.all(&sql, args)
    } else {
        db.one(&sql, args)
    }
}

#[pyfunction]
pub(super) fn project_tree_insert<'py>(
    db: &Obj<'py>,
    scope: Four<'py>,
    name: &Obj<'py>,
    now: &Obj<'py>,
    source: Triple<'py>,
    index: &Obj<'py>,
) -> PyResult<()> {
    let (item, uid, pid, parent) = scope;
    let media = !source.0.is_none();
    let query = project_file_write(&item, &uid, &pid, &parent, name, now, source)?;
    db.call_method1("execute", query.cast::<PyTuple>()?)?;
    if !parent.is_none() {
        dialog_folder_touch(db, now, &parent, &pid)?;
    }
    if media {
        index.call1((pid,))?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn project_chat_results<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    chat: &Obj<'py>,
    files: &Obj<'py>,
    server: &Obj<'py>,
    options: Six<'py>,
    handlers: Triple<'py>,
) -> PyResult<List<'py>> {
    let (access, folder, title, now, error, protected) = options;
    let row = dialog_results_project(db, chat, uid)?;
    if row.is_none() || row.get_item("project_id")?.is_none() {
        return Err(PyErr::from_value(error.call1((
            404,
            "gone",
            "проект диалога не найден",
        ))?));
    }
    if row.get_item("protected_used")?.is_truthy()? {
        return Err(PyErr::from_value(error.call1((
            409,
            "protected",
            protected,
        ))?));
    }
    let pid = row.get_item("project_id")?;
    access.call((uid, &pid), Some(&obj!(db.py(),"write"=>true)))?;
    let key = folder.call1((&pid,))?;
    project_results(
        db,
        uid.extract()?,
        (pid, key, title),
        files,
        server,
        &now.call0()?,
        handlers,
    )
}

#[pyfunction]
pub(super) fn project_ready_count<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    chat: &Obj<'py>,
    message: &Obj<'py>,
    checks: Triple<'py>,
) -> PyResult<Obj<'py>> {
    let (check, error, protected) = checks;
    check.call1((uid,))?;
    let row = dialog_results_count(db, chat, uid, message)?;
    if row.is_none() {
        return Err(PyErr::from_value(error.call1((
            409,
            "state",
            "ответ уже завершён",
        ))?));
    }
    if row.get_item(0)?.is_truthy()? {
        return Err(PyErr::from_value(error.call1((
            409,
            "protected",
            protected,
        ))?));
    }
    row.get_item(1)
}

#[pyfunction]
fn project_publish_files<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    chat: &Obj<'py>,
    message: &Obj<'py>,
    saved: &List<'py>,
    finalize: &Obj<'py>,
    handlers: Four<'py>,
) -> PyResult<List<'py>> {
    let (publish, uuid, now, error) = handlers;
    let names = publish.call1((uid, chat, saved))?.cast_into::<PyList>()?;
    project_bind_attachments(db, uid, message, saved, &names, &uuid, &now)?;
    if !finalize.is_none() && !finalize.call0()?.is_truthy()? {
        return Err(PyErr::from_value(error.call1((
            409,
            "state",
            "ответ уже завершён",
        ))?));
    }
    Ok(names)
}

#[pyfunction]
pub(super) fn project_dialog_files<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    pid: &Obj<'py>,
    sources: (String, String),
    order: (String, String, String),
    cursor: Pair<'py>,
    options: (Obj<'py>, bool),
) -> PyResult<Obj<'py>> {
    let (sql, args) =
        project_dialog_files_query(sources, order, uid, pid, cursor, &options.0, options.1)?;
    db.all(&sql, args)
}

#[pyfunction]
pub(super) fn project_member_documents<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    pid: &Obj<'py>,
    now: f64,
    protected: &str,
    handlers: Triple<'py>,
) -> PyResult<List<'py>> {
    let (chats, restricted, name) = handlers;
    let (sql, args) = project_member_files_query(pid, now, protected)?;
    let rows = db.all(&sql, args)?;
    let files = chats.call(
        (uid, pid),
        Some(&obj!(db.py(),"limit"=>-1,"public_only"=>true)),
    )?;
    project_member_preview(rows.cast()?, files.cast()?, &restricted, &name)
}

#[pyfunction]
pub(super) fn project_index_pending<'py>(
    db: &Obj<'py>,
    limit: &Obj<'py>,
    pid: &Obj<'py>,
    after: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let (sql, args) =
        project_pending_query(limit, pid, after, &db.py().None().into_bound(db.py()))?;
    db.one(&sql, args)
}

#[pyfunction]
fn project_index_complete<'py>(
    db: &Obj<'py>,
    limit: &Obj<'py>,
    row: &Obj<'py>,
    text: &Obj<'py>,
    protected: &Obj<'py>,
    now: &Obj<'py>,
) -> PyResult<bool> {
    let none = db.py().None().into_bound(db.py());
    let (sql, args) = project_pending_query(limit, &none, &none, row)?;
    // Пока шло извлечение текста, тот же id могли удалить, заменить или закрыть для поиска.
    let current = db.one(&sql, args)?;
    let Some(write) = project_index_write(&current, text, protected, now)? else {
        return Ok(false);
    };
    db.call_method1("execute", write.cast::<PyTuple>()?)?;
    Ok(text.is_none())
}

#[pyfunction]
pub(super) fn project_schedule_index<'py>(
    db: &Obj<'py>,
    pid: &Obj<'py>,
    task: &Obj<'py>,
    dirty: bool,
    create: &Obj<'py>,
    worker: &Obj<'py>,
) -> PyResult<(Obj<'py>, bool)> {
    // Не пропускаем вставку во время обработки уже выбранного файла.
    // Текущий обработчик сделает следующий проход со старта таблицы.
    if !task.is_none() && !task.call_method0("done")?.is_truthy()? {
        return Ok((task.clone(), true));
    }
    if project_index_enabled(db, pid)? {
        return Ok((create.call1((worker.call0()?,))?, dirty));
    }
    Ok((task.clone(), dirty))
}

#[pyfunction]
fn project_index_enabled<'py>(db: &Obj<'py>, pid: &Obj<'py>) -> PyResult<bool> {
    let row = if pid.is_none() {
        db.one("SELECT 1 FROM chat_projects WHERE file_search LIMIT 1", ())?
    } else {
        db.one(
            "SELECT 1 FROM chat_projects WHERE file_search AND id = ? LIMIT 1",
            (pid,),
        )?
    };
    row.is_truthy()
}

#[pyfunction]
pub(super) fn project_index_change<'py>(
    db: &Obj<'py>,
    pid: &Obj<'py>,
    enabled: bool,
) -> PyResult<()> {
    apply(db, project_index_writes(pid, enabled)?)
}

#[pyfunction]
pub(super) fn project_document_search<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    pid: &Obj<'py>,
    raw: &Obj<'py>,
    services: Triple<'py>,
    config: (usize, String, u64, HashSet<String>),
    checks: Search<'py>,
) -> PyResult<Dict<'py>> {
    let py = db.py();
    let (access, normalize, launch) = services;
    let project = access.call1((uid, pid))?;
    let query = normalize
        .call1(("NFC", raw.call_method0("strip")?))?
        .call_method0("casefold")?;
    let indexed = project.get_item("file_search")?.is_truthy()?;
    let (page, folder, max, extensions) = config;
    let (pattern, now, visible, protected, tree, readable, chats) = checks;
    if !query.is_truthy()? {
        return Ok(obj!(py,"items"=>PyList::empty(py),"more"=>false,"complete"=>true));
    }
    let matcher = if indexed {
        pattern.call1((&query,))?
    } else {
        py.None().into_bound(py)
    };
    let (text, names, status) =
        project_search_queries(pid.clone(), query.clone(), matcher, now.call0()?, indexed)?;
    let matches = if let Some((sql, args)) = text {
        let rows = db.run(sql, args)?;
        project_text_matches(&rows, &visible, &protected, page)?
    } else {
        PyDict::new(py)
    };
    let rows = db.run(names.0, names.1)?;
    let items = project_file_matches(pid, uid, &matches, &rows, &tree, &readable, page)?;
    if items.len() <= page {
        let files = chats.call(
            (uid, pid),
            Some(&obj!(py,"limit"=>-1,"sort"=>"name","direction"=>"asc")),
        )?;
        project_chat_matches(&items, &files, query.extract()?, &visible, &folder, page)?;
    }
    let counters = if let Some((sql, args)) = status {
        let rows = db.run(sql, args)?;
        count_index(&rows, max, extensions, |row| {
            let author = row.get_item("user_id")?;
            let mid = row.get_item("media_id")?;
            Ok(readable.call1((uid, &author, &mid))?.is_truthy()?
                && !protected.call1((author, mid))?.is_truthy()?)
        })?
    } else {
        obj!(py,"pending"=>0,"failed"=>0,"unsupported"=>0,"empty"=>0)
    };
    let result = project_search_page(&items, page, &counters)?;
    if counters.as_any().get_item("pending")?.is_truthy()? {
        launch.call1((pid,))?;
    }
    Ok(result)
}

#[pyfunction]
pub(super) fn project_folder_page<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    pid: &Obj<'py>,
    parent: &Obj<'py>,
    cursor: Triple<'py>,
    config: (usize, String),
    helpers: Folders<'py>,
) -> PyResult<Dict<'py>> {
    let py = db.py();
    let (page, folder) = config;
    let (chats, visible, kind, check, now, sizes, readable, results) = helpers;
    if parent.eq(&folder)? {
        let options =
            obj!(py,"after"=>cursor.0,"limit"=>page+1,"sort"=>cursor.1,"direction"=>cursor.2);
        let rows = chats.call((uid, pid), Some(&options))?;
        let (shown, next) = project_chat_rows(rows.cast()?, &visible, Some(page))?;
        let entries = project_entries(
            pid.extract()?,
            shown.as_any(),
            PyDict::new(py).as_any(),
            &py.None().into_bound(py),
            true,
            &kind,
        )?;
        return Ok(obj!(py,"entries"=>entries,"next"=>next));
    }
    check.call1((pid, parent))?;
    let children = project_tree_read(db, pid, parent, &now.call0()?, true)?;
    let totals = sizes.call1((uid, pid, parent, &children))?;
    let shown = project_visible_files(&children, uid, &readable)?;
    let entries = project_entries(
        pid.extract()?,
        shown.as_any(),
        &totals,
        &results.call1((pid,))?,
        false,
        &kind,
    )?;
    if parent.is_none() {
        let rows = chats.call((uid, pid), Some(&obj!(py,"limit"=>-1)))?;
        let (files, _) = project_chat_rows(rows.cast()?, &visible, None)?;
        project_chat_folder(&entries, files.as_any(), &folder)?;
    }
    Ok(obj!(py,"entries"=>entries,"next"=>py.None()))
}

#[pyfunction]
fn project_save_ttl<'py>(
    db: &Obj<'py>,
    item: &Obj<'py>,
    days: &Obj<'py>,
    now: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let value = project_ttl_query(item, days, now)?;
    db.call_method1("execute", value.get_item(1)?.cast::<PyTuple>()?)?;
    Ok(obj!(db.py(),"id"=>item,"expires_at"=>value.get_item(0)?))
}

#[pyfunction]
pub(super) fn project_deleted_groups<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    pid: &Obj<'py>,
    root: &Obj<'py>,
    lifetime: &Obj<'py>,
    checks: Four<'py>,
) -> PyResult<List<'py>> {
    let py = db.py();
    let (access, expire, now, readable) = checks;
    let project = access.call((uid, pid), Some(&obj!(py,"write"=>true)))?;
    expire.call1((pid,))?;
    let query = project_deleted_query(
        pid,
        uid,
        &project.get_item("user_id")?,
        &now.call0()?.sub(lifetime)?,
        root,
    )?;
    let rows = db.call_method1("execute", query.cast::<PyTuple>()?)?;
    let groups = project_trash_groups(&rows)?;
    let result = PyList::empty(py);
    for group in groups.iter() {
        if project_trash_visible(uid, &group, &readable)? {
            result.append(group)?;
        }
    }
    Ok(result)
}

#[pyfunction]
pub(super) fn project_publish_checked<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    chat: &Obj<'py>,
    message: &Obj<'py>,
    saved: &List<'py>,
    finalize: &Obj<'py>,
    limit: usize,
) -> PyResult<List<'py>> {
    write(db, false, || {
        publish_answer(db, uid, chat, message, saved, finalize, limit)
    })
}

fn publish_answer<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    chat: &Obj<'py>,
    message: &Obj<'py>,
    saved: &List<'py>,
    finalize: &Obj<'py>,
    limit: usize,
) -> PyResult<List<'py>> {
    let app = db.py().import("chat_project_files")?;
    let err = app.getattr("_error")?;
    let checks = (
        app.getattr("operations")?.getattr("check")?,
        err.clone(),
        app.getattr("my_files")?.getattr("PROTECTED")?,
    );
    let count = project_ready_count(db, uid, chat, message, checks)?.extract::<usize>()?;
    if count.saturating_add(saved.len()) > limit {
        return Err(PyErr::from_value(err.call1((
            409,
            "limit",
            "Достигнут предел файлов для одного ответа.",
        ))?));
    }
    let handlers = (
        app.getattr("save_chat_results")?,
        app.getattr("uuid")?.getattr("uuid4")?,
        app.getattr("clock")?.getattr("NOW")?,
        err,
    );
    project_publish_files(db, uid, chat, message, saved, finalize, handlers)
}

#[pyfunction]
fn project_index_source<'py>(
    row: &Obj<'py>,
    path: &Obj<'py>,
    documents: &Obj<'py>,
    office: &Obj<'py>,
    protected: &Obj<'py>,
) -> PyResult<Option<(Obj<'py>, Obj<'py>, bool)>> {
    let name = row.get_item("name")?;
    let suffix = path
        .call1((name.call_method0("lower")?,))?
        .getattr("suffix")?;
    let convert = !documents.contains(&suffix)?;
    if (convert && !office.contains(&suffix)?)
        || protected
            .call1((row.get_item("user_id")?, row.get_item("media_id")?))?
            .is_truthy()?
    {
        return Ok(None);
    }
    Ok(Some((name, suffix, convert)))
}

#[pyfunction]
fn project_file_retention<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    pid: &Obj<'py>,
    item: &Obj<'py>,
    body: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    write_nested(db, || retain_file(db, uid, pid, item, body))
}

fn retain_file<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    pid: &Obj<'py>,
    item: &Obj<'py>,
    body: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let py = db.py();
    let app = py.import("chat_project_files")?;
    app.getattr("operations")?.call_method1("check", (uid,))?;
    app.getattr("chat_projects")?
        .call_method1("require", (uid, pid))?;
    let row = app.call_method1("_entry", (pid, item))?;
    let protected = app.getattr("protected_media")?;
    let visible = app.getattr("_visible")?;
    if !crate::dialog_attachment_rules::dialog_preserve_file(uid, &row, &protected, &visible)? {
        return Err(PyErr::from_value(
            app.call_method1("_error", (404, "gone", "файл не найден"))?,
        ));
    }
    let now = app.getattr("clock")?.getattr("NOW")?;
    if !body.getattr("permanent_copy")?.is_truthy()? {
        return project_save_ttl(db, item, &body.getattr("days")?, &now.call0()?);
    }
    let title = app.call_method1(
        "_available_name",
        (pid, row.get_item("parent_id")?, row.get_item("name")?),
    )?;
    let id = app.getattr("uuid")?.call_method0("uuid4")?.getattr("hex")?;
    let create = (id.clone(), now, app.getattr("_add")?);
    crate::project_content::content_preserve(db, &row, uid.extract()?, pid, item, &title, create)?;
    Ok(obj!(py,"id"=>id))
}

#[pyfunction]
pub(super) fn project_archive_url<'py>(
    request: &Obj<'py>,
    encode: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let py = request.py();
    let params = PyList::empty(py);
    for pair in request
        .getattr("query_params")?
        .call_method0("multi_items")?
        .try_iter()?
    {
        let pair = pair?;
        if !pair.get_item(0)?.eq("check")? {
            params.append(pair)?;
        }
    }
    let query = encode.call1((params,))?;
    let mut url = request
        .getattr("url")?
        .getattr("path")?
        .extract::<String>()?;
    if query.is_truthy()? {
        url.push('?');
        url.push_str(query.extract()?);
    }
    Ok(obj!(py,"url"=>url))
}

async fn file_text(
    io: &Io,
    row: &Value,
    mut name: Value,
    suffix: Value,
    convert: bool,
) -> PyResult<Value> {
    let mut data = io
        .wait(|py| {
            let app = py.import("chat_project_files")?;
            let row = row.bind(py);
            let path = app.getattr("media")?.call_method1(
                "path",
                (row.get_item("user_id")?, row.get_item("media_id")?),
            )?;
            let read = app.getattr("core")?.getattr("personal_preview_file")?;
            let limit = app.getattr("documents")?.getattr("DOC_MAX")?;
            py.import("asyncio")?
                .call_method1("to_thread", (read, path, limit))
        })
        .await?;
    if !Python::attach(|py| data.is_truthy(py))? {
        return Python::attach(|py| "".into_py_any(py));
    }
    if convert {
        data = io
            .wait(|py| {
                py.import("office_preview")?
                    .call_method1("convert", (data, suffix))
            })
            .await?;
        name = Python::attach(|py| "preview.pdf".into_py_any(py))?;
    }
    io.wait(|py| {
        py.import("asyncio")?.call_method1(
            "to_thread",
            (py.import("documents")?.getattr("extract")?, name, data),
        )
    })
    .await
}

#[pyfunction]
fn project_extract_text(row: Value) -> Task {
    Task::new(move |io| async move {
        let source = Python::attach(|py| {
            let app = py.import("chat_project_files")?;
            project_index_source(
                row.bind(py),
                &py.import("pathlib")?.getattr("PurePosixPath")?,
                &app.getattr("documents")?.getattr("SUFFIXES")?,
                &app.getattr("office_preview")?.getattr("EXTENSIONS")?,
                &app.getattr("protected_media")?,
            )
            .map(|item| {
                item.map(|(name, suffix, convert)| (name.unbind(), suffix.unbind(), convert))
            })
        })?;
        let Some((name, suffix, convert)) = source else {
            return Python::attach(|py| "".into_py_any(py));
        };
        let result = file_text(&io, &row, name, suffix, convert).await;
        Python::attach(|py| {
            let docs = py.import("documents")?;
            match result {
                Err(err) if err.is_instance(py, &docs.getattr("DocumentError")?) => {
                    if err.value(py).getattr("status")?.eq(429)? {
                        return Err(err);
                    }
                    if err.value(py).str()?.as_any().eq(docs.getattr("SCAN")?)? {
                        return "".into_py_any(py);
                    }
                    py.import("chat_project_files")?
                        .getattr("log")?
                        .call_method1("info", ("поиск проекта: файл не проиндексирован",))?;
                    Ok(py.None())
                }
                Err(err)
                    if err.is_instance_of::<PyOSError>(py)
                        || err
                            .is_instance(py, &py.import("fastapi")?.getattr("HTTPException")?)
                        || err.is_instance(
                            py,
                            &py.import("office_preview")?.getattr("PreviewError")?,
                        ) =>
                {
                    Ok(py.None())
                }
                other => other,
            }
        })
    })
}

/// Переход на следующую строку по seq сохраняет очередь при временной
/// занятости обработчиков. Запись результата повторно проверяет версию и доступ.
#[pyfunction]
fn project_index_pass() -> Task {
    Task::new(move |io| async move {
        let mut after = 0i64;
        loop {
            let next = Python::attach(|py| -> PyResult<_> {
                let app = py.import("chat_project_files")?;
                let row = app.call_method("_pending_index", (), Some(&obj!(py, "after"=>after)))?;
                if !row.is_truthy()? {
                    return Ok(None);
                }
                after = row.get_item("seq")?.extract()?;
                Ok(Some(row.unbind()))
            })?;
            let Some(row) = next else {
                return Python::attach(|py| false.into_py_any(py));
            };
            let text = io
                .wait(|py| {
                    py.import("chat_project_files")?
                        .call_method1("_index_file", (&row,))
                })
                .await;
            let skip = Python::attach(|py| -> PyResult<_> {
                let app = py.import("chat_project_files")?;
                let docs = app.getattr("documents")?;
                let text = match text {
                    Ok(text) => text,
                    Err(err) if err.is_instance(py, &docs.getattr("DocumentError")?) => {
                        return Ok(None);
                    }
                    Err(err) if err.is_instance_of::<PyException>(py) => {
                        app.getattr("log")?.call_method1(
                            "warning",
                            (
                                "поиск проекта: ошибка индексирования (%s)",
                                err.get_type(py).name()?,
                            ),
                        )?;
                        py.None()
                    }
                    Err(err) => return Err(err),
                };
                project_index_complete(
                    &py.import("state")?.getattr("DB")?,
                    &docs.getattr("DOC_MAX")?,
                    row.bind(py),
                    text.bind(py),
                    &app.getattr("protected_media")?,
                    &py.import("clock")?.getattr("NOW")?,
                )
                .map(Some)
            })?;
            match skip {
                None => return Python::attach(|py| true.into_py_any(py)),
                Some(true) => continue,
                Some(false) => {
                    io.wait(|py| py.import("asyncio")?.call_method1("sleep", (0,)))
                        .await?;
                }
            }
        }
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(project_extract_text, m)?)?;
    m.add_function(wrap_pyfunction!(project_index_pass, m)?)?;
    m.add_function(wrap_pyfunction!(project_publish_checked, m)?)?;
    m.add_function(wrap_pyfunction!(project_index_source, m)?)?;
    m.add_function(wrap_pyfunction!(project_file_retention, m)?)?;
    m.add_function(wrap_pyfunction!(project_archive_url, m)?)?;
    m.add_function(wrap_pyfunction!(project_access_read, m)?)?;
    m.add_function(wrap_pyfunction!(project_access_list, m)?)?;
    m.add_function(wrap_pyfunction!(project_pin_save, m)?)?;
    m.add_function(wrap_pyfunction!(project_save_card, m)?)?;
    m.add_function(wrap_pyfunction!(project_members_guard, m)?)?;
    m.add_function(wrap_pyfunction!(project_grant_member, m)?)?;
    m.add_function(wrap_pyfunction!(project_tree_read, m)?)?;
    m.add_function(wrap_pyfunction!(project_tree_insert, m)?)?;
    m.add_function(wrap_pyfunction!(project_chat_results, m)?)?;
    m.add_function(wrap_pyfunction!(project_ready_count, m)?)?;
    m.add_function(wrap_pyfunction!(project_publish_files, m)?)?;
    m.add_function(wrap_pyfunction!(project_dialog_files, m)?)?;
    m.add_function(wrap_pyfunction!(project_member_documents, m)?)?;
    m.add_function(wrap_pyfunction!(project_index_pending, m)?)?;
    m.add_function(wrap_pyfunction!(project_index_complete, m)?)?;
    m.add_function(wrap_pyfunction!(project_index_enabled, m)?)?;
    m.add_function(wrap_pyfunction!(project_schedule_index, m)?)?;
    m.add_function(wrap_pyfunction!(project_index_change, m)?)?;
    m.add_function(wrap_pyfunction!(project_document_search, m)?)?;
    m.add_function(wrap_pyfunction!(project_folder_page, m)?)?;
    m.add_function(wrap_pyfunction!(project_save_ttl, m)?)?;
    m.add_function(wrap_pyfunction!(project_deleted_groups, m)?)?;
    Ok(())
}
