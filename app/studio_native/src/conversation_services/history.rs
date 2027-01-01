//! Переходы по истории, файлы ветки и доступ к материалам проектов.
use super::{db, new_id, uid};
use crate::async_task::Task;
use crate::chat_submission::rejected;
use crate::dialog_access_rules::dialog_project_deletable;
use crate::dialog_assets::{dialog_open_uploads, dialog_page_rows};
use crate::dialog_copies::{dialog_draft_copies, dialog_fork_base};
use crate::dialog_store::dialog_move_chats;
use crate::project_transfers::{project_locate_media, project_resolve_asset};
use crate::sqlite::Obj;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};

#[pyfunction]
fn chat_move_dialogs<'py>(request: &Obj<'py>, body: &Obj<'py>) -> PyResult<Bound<'py, PyDict>> {
    let py = request.py();
    let app = py.import("chat_dialogs")?;
    let user = uid(request)?;
    let target = app.call_method1(
        "_chat_pair",
        (
            &user,
            body.getattr("connection_id")?,
            body.getattr("model")?,
        ),
    )?;
    let result = dialog_move_chats(
        &db(py)?,
        &user,
        &body.getattr("from_connection_id")?,
        &target.get_item(0)?,
        &target.get_item(1)?,
        &app.getattr("protected_policy")?
            .getattr("api_model_trusted")?,
        &app.getattr("mcp_client")?.getattr("present")?,
    )?;
    app.getattr("log")?.call_method1(
        "info",
        (
            "владелец %s: диалогов переведено %d, оставлено %d",
            user,
            result.as_any().get_item("moved")?,
            result.as_any().get_item("kept")?,
        ),
    )?;
    Ok(result)
}

#[pyfunction]
fn chat_page<'py>(
    chat: &Obj<'py>,
    limit: usize,
    before: &Obj<'py>,
    since: &Obj<'py>,
) -> PyResult<(Bound<'py, PyList>, Option<Obj<'py>>)> {
    let py = chat.py();
    match dialog_page_rows(&db(py)?, chat, limit, before, since)? {
        Some(page) => Ok(page),
        None => Err(rejected(
            py.import("chat_dialogs")?.as_any(),
            404,
            "gone",
            "такого сообщения нет",
        )?),
    }
}

#[pyfunction]
pub(crate) fn chat_draft_copies<'py>(
    user: &Obj<'py>,
    message: &Obj<'py>,
    expected: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = user.py();
    let app = py.import("chat_fork")?;
    let chat = app.getattr("chat")?;
    let hooks = (
        app.getattr("ocr")?.getattr("pending")?,
        app.getattr("clock")?.getattr("NOW")?,
        app.getattr("uuid")?.getattr("uuid4")?,
        chat.getattr("_attachment_out")?,
    );
    let columns = app.getattr("ATTACHMENT_COLUMNS")?.extract()?;
    let draft = dialog_draft_copies(&db(py)?, user, message, expected, columns, hooks)?;
    if draft.eq("edit_stale")? {
        return Err(rejected(
            &app,
            409,
            "edit_stale",
            "диалог изменился — откройте сообщение заново",
        )?);
    }
    if draft.eq("not_ready")? {
        return Err(rejected(
            &app,
            409,
            "not_ready",
            chat.getattr("NOT_READY")?,
        )?);
    }
    Ok(draft)
}

#[pyfunction]
pub(crate) fn chat_fork_base<'py>(
    user: &Obj<'py>,
    row: &Obj<'py>,
    title: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = user.py();
    let chat = new_id(py)?;
    let now = py.import("clock")?.call_method0("NOW")?;
    dialog_fork_base(&db(py)?, user, row, &chat, title, &now)?;
    Ok(chat)
}

#[pyfunction]
pub(crate) fn chat_open_uploads<'py>(
    user: &Obj<'py>,
    ids: &Obj<'py>,
    protected: &Obj<'py>,
    through_cleaner: bool,
) -> PyResult<Obj<'py>> {
    let py = user.py();
    let app = py.import("chat_uploads")?;
    let require = app.getattr("protected_policy")?.getattr("require_media")?;
    let rows = dialog_open_uploads(&db(py)?, user, ids, protected, through_cleaner, &require)?;
    if rows.eq("gone")? {
        return Err(PyErr::from_value(
            app.call_method1("_gone", ("вложения нет или оно уже отправлено",))?,
        ));
    }
    if rows.eq("cleaner")? {
        let client = app.getattr("mcp_client")?;
        return Err(PyErr::from_value(client.call_method1(
            "refused",
            (
                "Вложения, защищённые Cleaner, требуют подключения через Cleaner",
                "cleaner_forced",
            ),
        )?));
    }
    Ok(rows)
}

#[pyfunction]
fn chat_project_locate<'py>(
    request: &Obj<'py>,
    pid: &Obj<'py>,
    mid: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = request.py();
    let app = py.import("chat_project_files")?;
    let user = uid(request)?;
    app.getattr("chat_projects")?
        .call_method1("access", (&user, pid))?;
    let checks = (
        app.getattr("_readable")?,
        app.getattr("_tree_path")?,
        app.getattr("_chat_files")?,
        app.getattr("_visible")?,
    );
    let stamp = app.getattr("clock")?.call_method0("NOW")?;
    match project_locate_media(
        &db(py)?,
        &user,
        pid,
        mid,
        &stamp,
        app.getattr("CHAT_FILES")?.extract()?,
        checks,
    )? {
        Some(found) => Ok(found),
        None => Err(rejected(&app, 404, "gone", "файл или папка не найдены")?),
    }
}

#[pyfunction]
fn chat_project_asset<'py>(
    user: &Obj<'py>,
    pid: &Obj<'py>,
    item: &Obj<'py>,
) -> PyResult<Bound<'py, PyTuple>> {
    let app = user.py().import("chat_project_files")?;
    let checks = (
        app.getattr("chat_projects")?.getattr("access")?,
        app.getattr("_chat_files")?,
        app.getattr("_entry")?,
        app.getattr("lock_policy")?.getattr("require_media")?,
        app.getattr("_readable")?,
    );
    match project_resolve_asset(user, pid, item, checks)? {
        Some(asset) => Ok(asset),
        None => Err(rejected(&app, 404, "gone", "файл не найден")?),
    }
}

#[pyfunction]
fn chat_project_deletable(user: &Obj<'_>, row: &Obj<'_>) -> PyResult<()> {
    let app = user.py().import("chat_project_files")?;
    let require = app.getattr("lock_policy")?.getattr("require_media")?;
    if !dialog_project_deletable(user, row, &app.getattr("_readable")?, &require)? {
        return Err(rejected(&app, 404, "gone", "файл не найден")?);
    }
    Ok(())
}

#[pyfunction]
fn chat_stop_indexer() -> Task {
    Task::new(move |io| async move {
        let task = Python::attach(|py| {
            py.import("chat_project_files")?
                .getattr("INDEXER")
                .map(Bound::unbind)
        })?;
        if !Python::attach(|py| task.is_none(py)) {
            io.wait(|py| {
                task.bind(py).call_method0("cancel")?;
                py.import("asyncio")?.call_method(
                    "gather",
                    (&task,),
                    Some(&obj!(py,"return_exceptions"=>true)),
                )
            })
            .await?;
            Python::attach(|py| {
                let app = py.import("chat_project_files")?;
                if app.getattr("INDEXER")?.is(task.bind(py)) {
                    app.setattr("INDEXER", py.None())?;
                }
                Ok::<_, PyErr>(())
            })?;
        }
        Ok(Python::attach(|py| py.None()))
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(chat_move_dialogs, m)?)?;
    m.add_function(wrap_pyfunction!(chat_page, m)?)?;
    m.add_function(wrap_pyfunction!(chat_draft_copies, m)?)?;
    m.add_function(wrap_pyfunction!(chat_fork_base, m)?)?;
    m.add_function(wrap_pyfunction!(chat_open_uploads, m)?)?;
    m.add_function(wrap_pyfunction!(chat_project_locate, m)?)?;
    m.add_function(wrap_pyfunction!(chat_project_asset, m)?)?;
    m.add_function(wrap_pyfunction!(chat_project_deletable, m)?)?;
    m.add_function(wrap_pyfunction!(chat_stop_indexer, m)?)?;
    Ok(())
}
