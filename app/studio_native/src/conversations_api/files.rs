//! Папки проекта, результаты ответов, индексация и корзина.
use super::projects::chat_project_access;
use super::{Dict, List, db, or_none, uid};
use crate::async_task::{Task, Value};
use crate::conversation_services::new_id;
use crate::dialog_access_rules::dialog_project_visible;
use crate::dialog_assets::{project_directory_sizes, project_expire_files};
use crate::dialog_attachment_rules::dialog_remove_file;
use crate::project_catalog::{project_breadcrumb, project_file_kind};
use crate::project_content::content_available_name;
use crate::project_documents::{
    project_chat_results, project_deleted_groups, project_document_search, project_folder_page,
    project_index_pending, project_member_documents, project_ready_count, project_schedule_index,
    project_tree_insert, project_tree_read,
};
use crate::project_library::project_preserve_members;
use crate::project_operations::{
    project_apply_index, project_entry, project_entry_name, project_import_preview,
    project_insert_entry, project_purge_expired, project_readable, project_recycle,
    project_require_folder, project_restore_group, project_selection_items,
};
use crate::project_transfers::{
    project_archive_source, project_discard_upload, project_new_folder, project_section_file,
    project_zip_entries, project_zip_rows,
};
use crate::sqlite::Obj;
use pyo3::prelude::*;
use pyo3::types::PyDict;
use std::collections::HashSet;

fn files(py: Python<'_>) -> PyResult<Bound<'_, PyModule>> {
    py.import("chat_project_files")
}

fn name(raw: &Obj<'_>, source: bool) -> PyResult<String> {
    let app = files(raw.py())?;
    project_entry_name(
        raw,
        app.getattr("NAME_MAX")?.extract()?,
        source,
        &app.getattr("unicodedata")?.getattr("normalize")?,
        &app.getattr("_error")?,
    )
}

#[pyfunction]
fn chat_project_file_name(raw: &Obj<'_>) -> PyResult<String> {
    name(raw, false)
}

#[pyfunction]
fn chat_project_source_name(raw: &Obj<'_>) -> PyResult<String> {
    name(raw, true)
}

#[pyfunction]
fn chat_project_entry<'py>(pid: &Obj<'py>, item_id: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = pid.py();
    let app = files(py)?;
    project_entry(
        &db(py)?,
        pid,
        item_id,
        &app.getattr("clock")?.getattr("NOW")?,
        &app.getattr("_error")?,
    )
}

#[pyfunction]
#[pyo3(signature=(pid,parent,*,mkdir=false))]
fn chat_project_folder<'py>(pid: &Obj<'py>, parent: Obj<'py>, mkdir: bool) -> PyResult<usize> {
    let py = pid.py();
    let app = files(py)?;
    project_require_folder(
        &db(py)?,
        pid,
        parent,
        &app.getattr("clock")?.getattr("NOW")?,
        mkdir,
        app.getattr("DEPTH_MAX")?.extract()?,
        &app.getattr("_error")?,
    )
}

#[pyfunction]
#[pyo3(signature=(uid,pid,parent,name,mid=None,section=None,*,mtime=None))]
fn chat_project_insert<'py>(
    uid: Obj<'py>,
    pid: Obj<'py>,
    parent: Obj<'py>,
    name: &Obj<'py>,
    mid: Option<Obj<'py>>,
    section: Option<Obj<'py>>,
    mtime: Option<Obj<'py>>,
) -> PyResult<Dict<'py>> {
    let py = uid.py();
    let app = files(py)?;
    let source = (or_none(py, mid), or_none(py, section), or_none(py, mtime));
    let services = (
        app.getattr("uuid")?.getattr("uuid4")?,
        app.getattr("clock")?.getattr("NOW")?,
        app.getattr("index_project_files")?,
    );
    project_insert_entry(
        &db(py)?,
        (uid, pid, parent),
        name,
        source,
        services,
        &app.getattr("sqlite3")?,
        &app.getattr("_error")?,
    )
}

#[allow(clippy::too_many_arguments)]
#[pyfunction]
#[pyo3(signature=(item_id,uid,pid,parent,name,now,mid=None,section=None,mtime=None))]
fn chat_project_add<'py>(
    item_id: Obj<'py>,
    uid: Obj<'py>,
    pid: Obj<'py>,
    parent: Obj<'py>,
    name: &Obj<'py>,
    now: &Obj<'py>,
    mid: Option<Obj<'py>>,
    section: Option<Obj<'py>>,
    mtime: Option<Obj<'py>>,
) -> PyResult<()> {
    let py = uid.py();
    let source = (or_none(py, mid), or_none(py, section), or_none(py, mtime));
    project_tree_insert(
        &db(py)?,
        (item_id, uid, pid, parent),
        name,
        now,
        source,
        &files(py)?.getattr("index_project_files")?,
    )
}

#[pyfunction]
fn chat_available_name<'py>(
    pid: &Obj<'py>,
    parent: &Obj<'py>,
    raw: &Obj<'py>,
) -> PyResult<Option<String>> {
    let py = pid.py();
    let name = chat_project_source_name(raw)?.into_pyobject(py)?;
    content_available_name(
        &db(py)?,
        pid,
        parent,
        &name,
        files(py)?.getattr("NAME_MAX")?.extract()?,
    )
}

#[pyfunction]
fn chat_preserve_members(py: Python<'_>, uid: i64) -> PyResult<()> {
    let app = files(py)?;
    project_preserve_members(
        &db(py)?,
        uid,
        &app.getattr("chat_projects")?.getattr("inbox")?,
        &app.getattr("_available_name")?,
        &app.getattr("clock")?.getattr("NOW")?,
    )
}

#[pyfunction]
fn chat_results_folder<'py>(pid: &Obj<'py>) -> PyResult<Obj<'py>> {
    let uuid = files(pid.py())?.getattr("uuid")?;
    uuid.call_method1(
        "uuid5",
        (
            uuid.getattr("NAMESPACE_URL")?,
            format!("studio:chat-results:{pid}"),
        ),
    )?
    .getattr("hex")
}

fn file_handlers(py: Python<'_>) -> PyResult<(Obj<'_>, Obj<'_>, Obj<'_>)> {
    let app = files(py)?;
    Ok((
        app.getattr("_available_name")?,
        wrap_pyfunction!(new_id, py)?.into_any(),
        app.getattr("_add")?,
    ))
}

#[pyfunction]
#[pyo3(signature=(uid,chat_id,files,*,server_id=None))]
fn chat_project_results<'py>(
    uid: &Obj<'py>,
    chat_id: &Obj<'py>,
    files: &Obj<'py>,
    server_id: Option<Obj<'py>>,
) -> PyResult<List<'py>> {
    let py = uid.py();
    let app = py.import("chat_project_files")?;
    let options = (
        app.getattr("chat_projects")?.getattr("access")?,
        app.getattr("_results_folder_id")?,
        app.getattr("RESULTS_FOLDER")?,
        app.getattr("clock")?.getattr("NOW")?,
        app.getattr("_error")?,
        app.getattr("my_files")?.getattr("PROTECTED")?,
    );
    project_chat_results(
        &db(py)?,
        uid,
        chat_id,
        files,
        &or_none(py, server_id),
        options,
        file_handlers(py)?,
    )
}

#[pyfunction]
fn chat_project_ready_count<'py>(
    uid: &Obj<'py>,
    chat_id: &Obj<'py>,
    message_id: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = uid.py();
    let app = files(py)?;
    let checks = (
        app.getattr("operations")?.getattr("check")?,
        app.getattr("_error")?,
        app.getattr("my_files")?.getattr("PROTECTED")?,
    );
    project_ready_count(&db(py)?, uid, chat_id, message_id, checks)
}

#[pyfunction]
fn chat_folder_children<'py>(pid: &Obj<'py>, parent: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = pid.py();
    project_tree_read(
        &db(py)?,
        pid,
        parent,
        &py.import("clock")?.call_method0("NOW")?,
        true,
    )
}

#[pyfunction]
fn chat_media_visible(uid: &Obj<'_>, mid: &Obj<'_>) -> PyResult<bool> {
    dialog_project_visible(uid, mid, &files(uid.py())?.getattr("lock_policy")?)
}

#[pyfunction]
fn chat_media_readable(uid: &Obj<'_>, author: &Obj<'_>, mid: &Obj<'_>) -> PyResult<bool> {
    let app = files(uid.py())?;
    project_readable(
        uid,
        author,
        mid,
        &app.getattr("lock_policy")?,
        &app.getattr("protected_media")?,
    )
}

#[pyfunction]
fn chat_member_documents<'py>(uid: &Obj<'py>, pid: &Obj<'py>) -> PyResult<List<'py>> {
    let py = uid.py();
    let app = files(py)?;
    let handlers = (
        app.getattr("_chat_files")?,
        app.getattr("lock_policy")?.getattr("restricted_media")?,
        app.getattr("_source_name")?,
    );
    project_member_documents(
        &db(py)?,
        uid,
        pid,
        app.getattr("clock")?.call_method0("NOW")?.extract()?,
        app.getattr("PROTECTED_MEDIA")?.extract()?,
        handlers,
    )
}

#[pyfunction]
fn chat_folder_totals<'py>(
    uid: &Obj<'py>,
    pid: &Obj<'py>,
    parent: &Obj<'py>,
    children: &List<'py>,
) -> PyResult<Dict<'py>> {
    let py = uid.py();
    let app = files(py)?;
    let services = (
        app.getattr("clock")?.getattr("NOW")?,
        app.getattr("lock_policy")?.getattr("restricted_media")?,
    );
    project_directory_sizes(
        &db(py)?,
        uid,
        pid,
        parent,
        children,
        services,
        app.getattr("PROTECTED_MEDIA")?.extract()?,
    )
}

#[pyfunction]
fn chat_project_preview_kind(name: &str, mime: &Obj<'_>) -> PyResult<String> {
    let app = files(mime.py())?;
    let previews = app.getattr("my_files")?;
    project_file_kind(
        name,
        mime,
        &app.getattr("office_preview")?.getattr("EXTENSIONS")?,
        previews.getattr("PREVIEW_MEDIA")?.cast()?,
        &previews.getattr("PREVIEW_TEXT")?,
    )
}

#[pyfunction]
fn chat_tree_path<'py>(pid: &Obj<'py>, row: &Obj<'py>) -> PyResult<Dict<'py>> {
    project_breadcrumb(row, pid, &files(pid.py())?.getattr("_entry")?)
}

#[pyfunction]
#[pyo3(signature=(pid=None,*,after=0))]
fn chat_index_pending<'py>(
    py: Python<'py>,
    pid: Option<Obj<'py>>,
    after: i64,
) -> PyResult<Obj<'py>> {
    let maximum = files(py)?.getattr("documents")?.getattr("DOC_MAX")?;
    let edge = after.into_pyobject(py)?;
    project_index_pending(&db(py)?, &maximum, &or_none(py, pid), &edge)
}

#[pyfunction]
#[pyo3(signature=(pid=None))]
fn chat_schedule_index<'py>(py: Python<'py>, pid: Option<Obj<'py>>) -> PyResult<()> {
    let app = files(py)?;
    let (task, dirty) = project_schedule_index(
        &db(py)?,
        &or_none(py, pid),
        &app.getattr("INDEXER")?,
        app.getattr("INDEX_DIRTY")?.is_truthy()?,
        &app.getattr("asyncio")?.getattr("create_task")?,
        &app.getattr("_run_indexer")?,
    )?;
    app.setattr("INDEXER", task)?;
    app.setattr("INDEX_DIRTY", dirty)
}

#[pyfunction]
fn chat_project_index<'py>(
    request: &Obj<'py>,
    pid: &Obj<'py>,
    enabled: Option<bool>,
) -> PyResult<Dict<'py>> {
    let py = request.py();
    let user = uid(request)?;
    let Some(enabled) = enabled else {
        let project = chat_project_access(&user, pid, false)?;
        return Ok(obj!(py,"enabled"=>project.get_item("file_search")?.is_truthy()?));
    };
    let app = files(py)?;
    let checks = (
        app.getattr("operations")?.getattr("check")?,
        app.getattr("chat_projects")?.getattr("require")?,
        app.getattr("index_project_files")?,
    );
    project_apply_index(&db(py)?, &user, pid, enabled, checks)
}

#[pyfunction]
fn chat_project_search<'py>(
    request: &Obj<'py>,
    pid: &Obj<'py>,
    query: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let py = request.py();
    let app = files(py)?;
    let documents = app.getattr("documents")?;
    let mut extensions = HashSet::<String>::new();
    for suffixes in [
        documents.getattr("SUFFIXES")?,
        app.getattr("office_preview")?.getattr("EXTENSIONS")?,
    ] {
        for ext in suffixes.try_iter()? {
            extensions.insert(ext?.extract()?);
        }
    }
    let services = (
        app.getattr("chat_projects")?.getattr("access")?,
        app.getattr("unicodedata")?.getattr("normalize")?,
        app.getattr("index_project_files")?,
    );
    let config = (
        app.getattr("PAGE")?.extract()?,
        app.getattr("CHAT_FILES")?.extract()?,
        documents.getattr("DOC_MAX")?.extract()?,
        extensions,
    );
    let checks = (
        app.getattr("knowledge")?.getattr("_match")?,
        app.getattr("clock")?.getattr("NOW")?,
        app.getattr("_visible")?,
        app.getattr("protected_media")?,
        app.getattr("_tree_path")?,
        app.getattr("_readable")?,
        app.getattr("_chat_files")?,
    );
    project_document_search(
        &db(py)?,
        &uid(request)?,
        pid,
        query,
        services,
        config,
        checks,
    )
}

#[pyfunction]
fn chat_folder_page<'py>(
    request: &Obj<'py>,
    pid: &Obj<'py>,
    parent: &Obj<'py>,
    cursor: (Obj<'py>, Obj<'py>, Obj<'py>),
) -> PyResult<Dict<'py>> {
    let py = request.py();
    let app = files(py)?;
    let user = uid(request)?;
    chat_project_access(&user, pid, false)?;
    chat_project_expire_files(py, Some(pid.clone()))?;
    let helpers = (
        app.getattr("_chat_files")?,
        app.getattr("_visible")?,
        app.getattr("_preview_kind")?,
        app.getattr("_folder")?,
        app.getattr("clock")?.getattr("NOW")?,
        app.getattr("_folder_totals")?,
        app.getattr("_readable")?,
        app.getattr("_results_folder_id")?,
    );
    let config = (
        app.getattr("PAGE")?.extract()?,
        app.getattr("CHAT_FILES")?.extract()?,
    );
    project_folder_page(&db(py)?, &user, pid, parent, cursor, config, helpers)
}

#[pyfunction]
fn chat_project_new_folder<'py>(
    request: &Obj<'py>,
    pid: &Obj<'py>,
    body: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = request.py();
    let app = files(py)?;
    let checks = (
        app.getattr("operations")?.getattr("check")?,
        app.getattr("chat_projects")?.getattr("access")?,
        app.getattr("_folder")?,
        app.getattr("_name")?,
        app.getattr("_insert")?,
    );
    project_new_folder(&db(py)?, &uid(request)?, pid, body, checks)
}

#[pyfunction]
fn chat_project_import<'py>(
    request: &Obj<'py>,
    pid: &Obj<'py>,
    body: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let py = request.py();
    let app = files(py)?;
    let services = (
        app.getattr("chat_projects")?.getattr("access")?,
        app.getattr("_folder")?,
        app.getattr("unicodedata")?.getattr("normalize")?,
        app.getattr("clock")?.getattr("NOW")?,
    );
    let limits = (
        app.getattr("DEPTH_MAX")?.extract()?,
        app.getattr("NAME_MAX")?.extract()?,
        app.getattr("UPLOAD_MAX")?.extract()?,
    );
    project_import_preview(&db(py)?, &uid(request)?, pid, body, limits, services)
}

#[pyfunction]
fn chat_discard_upload<'py>(uid: &Obj<'py>, item: &Obj<'py>) -> PyResult<()> {
    project_discard_upload(files(uid.py())?.getattr("PARTIAL")?.cast()?, uid, item)
}

#[pyfunction]
fn chat_stop_uploads(uid: &Obj<'_>) -> PyResult<()> {
    let partial = files(uid.py())?.getattr("PARTIAL")?.cast_into::<PyDict>()?;
    if let Some(item) = partial.get_item(uid)? {
        if item.is_truthy()? {
            project_discard_upload(&partial, uid, &item)?;
        }
    }
    Ok(())
}

#[pyfunction]
fn chat_project_from_section<'py>(
    request: &Obj<'py>,
    pid: &Obj<'py>,
    body: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let app = files(request.py())?;
    let checks = (
        app.getattr("operations")?.getattr("check")?,
        app.getattr("chat_projects")?.getattr("access")?,
        app.getattr("_folder")?,
        app.getattr("lock_policy")?.getattr("require_media")?,
        app.getattr("protected_media")?,
        app.getattr("_source_name")?,
        app.getattr("_insert")?,
    );
    project_section_file(
        &uid(request)?,
        pid,
        body,
        &app.getattr("my_files")?,
        checks,
        &app.getattr("_error")?,
    )
}

#[pyfunction]
fn chat_project_selected<'py>(pid: &Obj<'py>, ids: &Obj<'py>) -> PyResult<List<'py>> {
    let py = pid.py();
    let app = files(py)?;
    project_selection_items(
        &db(py)?,
        pid,
        ids,
        app.getattr("SELECTION_MAX")?.extract()?,
        &app.getattr("clock")?.getattr("NOW")?,
        &app.getattr("_error")?,
    )
}

#[pyfunction]
#[pyo3(signature=(pid=None))]
fn chat_project_expire_files<'py>(py: Python<'py>, pid: Option<Obj<'py>>) -> PyResult<()> {
    let app = files(py)?;
    project_expire_files(
        &db(py)?,
        &or_none(py, pid),
        &app.getattr("clock")?.getattr("NOW")?,
        &app.getattr("_visible")?,
        &app.getattr("_trash")?,
    )
}

#[pyfunction]
fn chat_project_recycle<'py>(uid: &Obj<'py>, pid: &Obj<'py>, selected: &Obj<'py>) -> PyResult<()> {
    let py = uid.py();
    let app = files(py)?;
    let handlers = (
        app.getattr("clock")?.getattr("NOW")?,
        app.getattr("_require_deletable")?,
        app.getattr("uuid")?.getattr("uuid4")?,
    );
    project_recycle(&db(py)?, uid, pid, selected, handlers)
}

#[pyfunction]
#[pyo3(signature=(uid,pid,root=None))]
fn chat_project_deleted<'py>(
    uid: &Obj<'py>,
    pid: &Obj<'py>,
    root: Option<Obj<'py>>,
) -> PyResult<Obj<'py>> {
    let py = uid.py();
    let app = files(py)?;
    let checks = (
        app.getattr("chat_projects")?.getattr("access")?,
        app.getattr("expire_files")?,
        app.getattr("clock")?.getattr("NOW")?,
        app.getattr("_readable")?,
    );
    project_deleted_groups(
        &db(py)?,
        uid,
        pid,
        &or_none(py, root),
        &py.import("trash")?.getattr("TRASH_SEC")?,
        checks,
    )?
    .call_method0("__iter__")
}

#[pyfunction]
fn chat_project_restore<'py>(
    request: &Obj<'py>,
    pid: &Obj<'py>,
    root: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let py = request.py();
    let app = files(py)?;
    let checks = (
        app.getattr("operations")?.getattr("check")?,
        app.getattr("_deleted")?,
        app.getattr("_error")?,
    );
    project_restore_group(
        &db(py)?,
        &uid(request)?,
        pid,
        root,
        file_handlers(py)?,
        &app.getattr("clock")?.getattr("NOW")?,
        checks,
    )
}

#[pyfunction]
fn chat_project_purge<'py>(edge: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = edge.py();
    let app = files(py)?;
    let media = app.getattr("media")?;
    project_purge_expired(
        &db(py)?,
        edge,
        &app.getattr("expire_files")?,
        &media.getattr("referenced")?,
        &media.getattr("queue")?,
    )
}

#[pyfunction]
fn chat_project_remove_selected<'py>(
    request: &Obj<'py>,
    pid: &Obj<'py>,
    ids: &Obj<'py>,
) -> PyResult<()> {
    let user = uid(request)?;
    files(request.py())?
        .getattr("operations")?
        .call_method1("check", (&user,))?;
    chat_project_access(&user, pid, true)?;
    let selected = chat_project_selected(pid, ids)?;
    chat_project_recycle(&user, pid, &selected)
}

#[pyfunction]
fn chat_project_remove<'py>(
    request: &Obj<'py>,
    pid: &Obj<'py>,
    item_id: &Obj<'py>,
) -> PyResult<()> {
    let py = request.py();
    let app = files(py)?;
    let handlers = (
        app.getattr("operations")?.getattr("check")?,
        app.getattr("chat_projects")?.getattr("access")?,
        app.getattr("_entry")?,
        app.getattr("_require_deletable")?,
        app.getattr("_trash")?,
        app.getattr("_error")?,
    );
    dialog_remove_file(&db(py)?, &uid(request)?, pid, item_id, handlers)
}

#[pyfunction]
fn chat_project_content(request: Value, pid: Value, item_id: Value) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            let app = files(py)?;
            let asset = app.call_method1("_asset", (uid(request.bind(py))?, pid, item_id))?;
            let options = obj!(py,"filename"=>asset.get_item(2)?,"cache"=>"no-store");
            app.getattr("media")?.call_method(
                "serve",
                (asset.get_item(0)?, asset.get_item(1)?, request),
                Some(&options),
            )
        })
        .await
    })
}

#[pyfunction]
fn chat_archive_asset<'py>(
    assets: &Dict<'py>,
    row: &Obj<'py>,
    mid: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = assets.py();
    let app = files(py)?;
    let directory = app.getattr("state")?.getattr("CFG")?.getattr("media_dir")?;
    project_archive_source(
        assets,
        row,
        mid,
        &directory,
        &app.getattr("protected_media")?,
        &app.getattr("_error")?,
    )
}

#[pyfunction]
#[pyo3(signature=(uid,pid,assets,rows,*,selected=false))]
fn chat_zip_rows<'py>(
    uid: &Obj<'py>,
    pid: &Obj<'py>,
    assets: &Dict<'py>,
    rows: &Obj<'py>,
    selected: bool,
) -> PyResult<List<'py>> {
    let py = uid.py();
    let app = files(py)?;
    let directory = app.getattr("state")?.getattr("CFG")?.getattr("media_dir")?;
    let handlers = (
        app.getattr("clock")?.getattr("NOW")?,
        app.getattr("lock_policy")?.getattr("require_media")?,
        app.getattr("_readable")?,
        directory,
        app.getattr("protected_media")?,
        app.getattr("_error")?,
    );
    project_zip_rows(&db(py)?, uid, pid, assets, rows, selected, handlers)
}

#[pyfunction]
fn chat_zip_entries<'py>(
    uid: &Obj<'py>,
    pid: &Obj<'py>,
    parent: &Obj<'py>,
    assets: &Dict<'py>,
) -> PyResult<List<'py>> {
    let app = files(uid.py())?;
    let checks = (
        app.getattr("_folder")?,
        app.getattr("_children")?,
        app.getattr("_archive_rows")?,
        app.getattr("_chat_files")?,
        app.getattr("lock_policy")?.getattr("require_media")?,
        app.getattr("_archive_asset")?,
        app.getattr("_error")?,
    );
    project_zip_entries(
        uid,
        pid,
        parent,
        assets,
        (
            app.getattr("CHAT_FILES")?.extract()?,
            app.getattr("NAME_MAX")?.extract()?,
        ),
        checks,
    )
}
pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(chat_project_file_name, m)?)?;
    m.add_function(wrap_pyfunction!(chat_project_source_name, m)?)?;
    m.add_function(wrap_pyfunction!(chat_project_entry, m)?)?;
    m.add_function(wrap_pyfunction!(chat_project_folder, m)?)?;
    m.add_function(wrap_pyfunction!(chat_project_insert, m)?)?;
    m.add_function(wrap_pyfunction!(chat_project_add, m)?)?;
    m.add_function(wrap_pyfunction!(chat_available_name, m)?)?;
    m.add_function(wrap_pyfunction!(chat_preserve_members, m)?)?;
    m.add_function(wrap_pyfunction!(chat_results_folder, m)?)?;
    m.add_function(wrap_pyfunction!(chat_project_results, m)?)?;
    m.add_function(wrap_pyfunction!(chat_project_ready_count, m)?)?;
    m.add_function(wrap_pyfunction!(chat_folder_children, m)?)?;
    m.add_function(wrap_pyfunction!(chat_media_visible, m)?)?;
    m.add_function(wrap_pyfunction!(chat_media_readable, m)?)?;
    m.add_function(wrap_pyfunction!(chat_member_documents, m)?)?;
    m.add_function(wrap_pyfunction!(chat_folder_totals, m)?)?;
    m.add_function(wrap_pyfunction!(chat_project_preview_kind, m)?)?;
    m.add_function(wrap_pyfunction!(chat_tree_path, m)?)?;
    m.add_function(wrap_pyfunction!(chat_index_pending, m)?)?;
    m.add_function(wrap_pyfunction!(chat_schedule_index, m)?)?;
    m.add_function(wrap_pyfunction!(chat_project_index, m)?)?;
    m.add_function(wrap_pyfunction!(chat_project_search, m)?)?;
    m.add_function(wrap_pyfunction!(chat_folder_page, m)?)?;
    m.add_function(wrap_pyfunction!(chat_project_new_folder, m)?)?;
    m.add_function(wrap_pyfunction!(chat_project_import, m)?)?;
    m.add_function(wrap_pyfunction!(chat_discard_upload, m)?)?;
    m.add_function(wrap_pyfunction!(chat_stop_uploads, m)?)?;
    m.add_function(wrap_pyfunction!(chat_project_from_section, m)?)?;
    m.add_function(wrap_pyfunction!(chat_project_selected, m)?)?;
    m.add_function(wrap_pyfunction!(chat_project_expire_files, m)?)?;
    m.add_function(wrap_pyfunction!(chat_project_recycle, m)?)?;
    m.add_function(wrap_pyfunction!(chat_project_deleted, m)?)?;
    m.add_function(wrap_pyfunction!(chat_project_restore, m)?)?;
    m.add_function(wrap_pyfunction!(chat_project_purge, m)?)?;
    m.add_function(wrap_pyfunction!(chat_project_remove_selected, m)?)?;
    m.add_function(wrap_pyfunction!(chat_project_remove, m)?)?;
    m.add_function(wrap_pyfunction!(chat_project_content, m)?)?;
    m.add_function(wrap_pyfunction!(chat_archive_asset, m)?)?;
    m.add_function(wrap_pyfunction!(chat_zip_rows, m)?)?;
    m.add_function(wrap_pyfunction!(chat_zip_entries, m)?)?;
    Ok(())
}
