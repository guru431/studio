//! Публичные оболочки и ответы ссылок. Сеанс читателя проекта учитывается
//! только после проверки аудитории и выбранного файла.
use super::{Dict, List, uid};
use crate::async_task::{Task, Value};
use crate::chat_publication::unlock_share;
use crate::conversation_flows::links::personal_create_link;
use crate::conversation_services::file_links::personal_inspect_link;
use crate::conversation_services::shares::{chat_regular_snapshot, chat_shareable};
use crate::sqlite::Obj;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PySet};

fn public_headers(py: Python<'_>) -> PyResult<Dict<'_>> {
    Ok(obj!(py,"headers"=>py.import("chat_shares")?.getattr("PUBLIC_HEADERS")?))
}

#[pyfunction]
fn chat_public_page(py: Python<'_>, personal: bool) -> PyResult<Obj<'_>> {
    let (module, template) = if personal {
        ("my_files", "file.html")
    } else {
        ("chat_shares", "share.html")
    };
    let app = py.import(module)?;
    let html = app.getattr("auth")?.call_method1("page", (template,))?;
    app.call_method("HTMLResponse", (html,), Some(&public_headers(py)?))
}

#[pyfunction]
fn chat_share_sections<'py>(items: &Dict<'py>, owui: &Obj<'py>) -> PyResult<Dict<'py>> {
    let sections = PyDict::new(items.py());
    for (kind, route) in items {
        sections.set_item(kind, route.get_item(0)?)?;
    }
    sections.set_item(owui, "owui")?;
    Ok(sections)
}

#[pyfunction]
#[pyo3(signature=(status=404, code="share_gone", message="ссылка недоступна или отключена"))]
fn chat_share_refusal<'py>(
    py: Python<'py>,
    status: u16,
    code: &str,
    message: &str,
) -> PyResult<Obj<'py>> {
    let detail = obj!(py, "code"=>code,"message"=>message);
    py.import("chat_shares")?.call_method(
        "HTTPException",
        (status, detail),
        Some(&public_headers(py)?),
    )
}

#[pyfunction]
fn chat_share_missing(py: Python<'_>) -> PyResult<()> {
    Err(PyErr::from_value(chat_share_refusal(
        py,
        404,
        "share_gone",
        "ссылка отключена или истекла — создайте новую",
    )?))
}

#[pyfunction]
fn chat_share_not_ready<'py>(message: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = message.py();
    py.import("chat_shares")?.call_method1(
        "HTTPException",
        (409, obj!(py,"code"=>"running","message"=>message)),
    )
}

#[pyfunction]
fn chat_share_item<'py>(kind: &str, uid: &Obj<'py>, item_id: &Obj<'py>) -> PyResult<Obj<'py>> {
    chat_shareable(kind, uid, item_id)
}

#[pyfunction]
#[pyo3(signature=(user_id,chat_id,reasoning=true))]
fn chat_snapshot_for_user<'py>(
    user_id: &Obj<'py>,
    chat_id: &Obj<'py>,
    reasoning: bool,
) -> PyResult<(Dict<'py>, List<'py>)> {
    chat_regular_snapshot(user_id, chat_id, reasoning)
}

#[pyfunction]
fn chat_unlock_request(py: Python<'_>, request: Value, body: Value) -> PyResult<Task> {
    let app = py.import("chat_shares")?;
    let limits = (
        app.getattr("VIEW_SEC")?.extract()?,
        app.getattr("LOCK_SEC")?.extract()?,
        app.getattr("IP_ATTEMPTS")?.extract()?,
        app.getattr("PIN_FAILS")?.extract()?,
    );
    Ok(unlock_share(request, body, limits, true))
}

#[pyfunction]
fn personal_link_gone(py: Python<'_>) -> PyResult<Obj<'_>> {
    let app = py.import("my_files")?;
    let detail = obj!(py,"code"=>"file_gone","message"=>app.getattr("GONE")?);
    app.call_method("HTTPException", (404, detail), Some(&public_headers(py)?))
}

#[pyfunction]
fn internal_link_digest<'py>(request: &Obj<'py>) -> PyResult<Obj<'py>> {
    let app = request.py().import("my_files")?;
    let name = app.getattr("auth")?.getattr("COOKIE")?;
    let cookie = request.getattr("cookies")?.get_item(name)?;
    app.getattr("security")?.call_method1("digest", (cookie,))
}

#[pyfunction]
fn personal_open_link(py: Python<'_>, body: Value, request: Value) -> PyResult<Task> {
    let digest = py.import("functools")?.call_method1(
        "partial",
        (wrap_pyfunction!(internal_link_digest, py)?, &request),
    )?;
    Ok(personal_inspect_link(body, request, Some(digest.unbind())))
}

#[pyfunction]
fn personal_link_request(
    py: Python<'_>,
    request: Value,
    sid: i64,
    path: &Obj<'_>,
) -> PyResult<Task> {
    let user = uid(request.bind(py))?.extract()?;
    let path = super::personal::personal_storage_path(path, false)?
        .into_pyobject(py)?
        .into_any()
        .unbind();
    Ok(personal_create_link(user, sid, path, request))
}

#[pyfunction]
fn personal_preview_types<'py>(
    extensions: &Dict<'py>,
    documents: &Obj<'py>,
) -> PyResult<(Dict<'py>, Bound<'py, PySet>)> {
    let py = extensions.py();
    let media = PyDict::new(py);
    for (mime, suffix) in extensions {
        let text = mime.extract::<&str>()?;
        if ["image/", "audio/", "video/"]
            .iter()
            .any(|prefix| text.starts_with(prefix))
        {
            media.set_item(suffix, mime)?;
        }
    }
    media.set_item(".jpeg", "image/jpeg")?;
    let text = PySet::new(py, [".srt", ".vtt"])?;
    for ext in documents.try_iter()? {
        text.add(ext?)?;
    }
    Ok((media, text))
}

#[pyfunction]
#[pyo3(signature=(what="такого диалога нет"))]
fn chat_missing_dialog<'py>(py: Python<'py>, what: &str) -> PyResult<Obj<'py>> {
    py.import("chat_core")?.call_method1(
        "HTTPException",
        (404, obj!(py,"code"=>"gone","message"=>what)),
    )
}

#[pyfunction]
fn chat_folder_error<'py>(status: u16, code: &Obj<'py>, message: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = code.py();
    py.import("chat_project_files")?.call_method1(
        "HTTPException",
        (status, obj!(py,"code"=>code,"message"=>message)),
    )
}
pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(chat_public_page, m)?)?;
    m.add_function(wrap_pyfunction!(chat_share_sections, m)?)?;
    m.add_function(wrap_pyfunction!(chat_share_refusal, m)?)?;
    m.add_function(wrap_pyfunction!(chat_share_missing, m)?)?;
    m.add_function(wrap_pyfunction!(chat_share_not_ready, m)?)?;
    m.add_function(wrap_pyfunction!(chat_share_item, m)?)?;
    m.add_function(wrap_pyfunction!(chat_snapshot_for_user, m)?)?;
    m.add_function(wrap_pyfunction!(chat_unlock_request, m)?)?;
    m.add_function(wrap_pyfunction!(personal_link_gone, m)?)?;
    m.add_function(wrap_pyfunction!(personal_open_link, m)?)?;
    m.add_function(wrap_pyfunction!(personal_link_request, m)?)?;
    m.add_function(wrap_pyfunction!(personal_preview_types, m)?)?;
    m.add_function(wrap_pyfunction!(chat_missing_dialog, m)?)?;
    m.add_function(wrap_pyfunction!(chat_folder_error, m)?)?;
    Ok(())
}
