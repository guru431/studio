//! Окна HTML, просмотр вложений, редакции и выдача файлов личного проекта.
//! Подготовка данных не заменяет проверку разрешений перед самой выдачей.
use super::delivery::project_zip_stream;
use crate::async_task::{Task, Value};
use crate::chat_submission::rejected;
use crate::dialog_attachment_rules::{
    dialog_project_archive, dialog_translation_file, dialog_translation_verify,
};
use crate::dialog_export_io::dialog_diff_read;
use crate::dialog_file_io::{dialog_archive_check, dialog_file_read};
use crate::dialog_rows::dialog_diff;
use crate::dialog_uploads::{dialog_preview_file, dialog_preview_guard};
use crate::project_documents::project_archive_url;
use crate::project_operations::project_preview_access;
use crate::server_fields::{preview_check, preview_hold, preview_owner, preview_size};
use crate::sqlite::Obj;
use crate::versions::version_pair;
use pyo3::exceptions::PyOSError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySlice};

fn protected(app: &Obj<'_>) -> PyResult<PyErr> {
    rejected(
        app,
        409,
        "protected",
        app.getattr("chat")?.getattr("PROTECTED_PREVIEW")?,
    )
}

fn gone(py: Python<'_>) -> PyResult<PyErr> {
    Ok(PyErr::from_value(py.import("fastapi")?.call_method1(
        "HTTPException",
        (404, py.import("media")?.getattr("GONE")?),
    )?))
}

#[pyfunction]
fn chat_open_preview<'py>(
    chat: &Obj<'py>,
    body: &Obj<'py>,
    request: &Obj<'py>,
) -> PyResult<Bound<'py, PyDict>> {
    let py = request.py();
    let app = py.import("chat_preview")?;
    let state = request.getattr("state")?;
    let uid = state.getattr("user")?.getattr("id")?;
    let row = app
        .getattr("chat")?
        .call_method1("_chat_row", (&uid, chat))?;
    if row.get_item("protected_used")?.is_truthy()? {
        return Err(protected(&app)?);
    }
    let text = body.getattr("text")?;
    let Some(size) = preview_size(&text, app.getattr("PREVIEW_MAX")?.extract()?) else {
        return Err(rejected(
            &app,
            413,
            "preview_size",
            app.getattr("TOO_BIG")?,
        )?);
    };
    let document = py
        .import("my_files")?
        .call_method1("web_document", (body.getattr("kind")?, text))?;
    let token = py.import("secrets")?.call_method1("token_hex", (16,))?;
    let timing = (
        py.import("clock")?.call_method0("NOW")?.extract()?,
        app.getattr("TTL_SEC")?.extract()?,
    );
    preview_hold(
        app.getattr("VIEWS")?.cast()?,
        uid.extract()?,
        token.extract()?,
        state.getattr("digest")?.extract()?,
        chat.extract()?,
        &document,
        timing,
    )?;
    app.getattr("log")?.call_method1(
        "info",
        (
            "чат %s: окно HTML, %d байт",
            chat.get_item(PySlice::new(py, 0, 8, 1))?,
            size,
        ),
    )?;
    Ok(obj!(py,"token"=>token))
}

#[pyfunction]
fn chat_read_preview<'py>(token: &str, request: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = request.py();
    let app = py.import("chat_preview")?;
    let state = request.getattr("state")?;
    let uid = state.getattr("user")?.getattr("id")?;
    let views = app.getattr("VIEWS")?.cast_into::<PyDict>()?;
    let kept = preview_owner(
        &views,
        uid.extract()?,
        token,
        state.getattr("digest")?.extract()?,
    )?;
    if let Some(kept) = kept {
        let fresh = dialog_preview_guard(
            &py.import("state")?.getattr("DB")?,
            &kept.get_item(2)?,
            &uid,
        )?;
        let now = py.import("clock")?.call_method0("NOW")?.extract()?;
        if preview_check(&views, uid.extract()?, &kept, &fresh, now)? {
            return py
                .import("my_files")?
                .call_method1("web_preview", (kept.get_item(3)?,));
        }
    }
    Err(PyErr::from_value(app.call_method0("_closed")?))
}

#[pyfunction]
fn chat_attachment_preview(uid: Value, chat: Value, attachment: Value, request: Value) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            let uid = uid.bind(py);
            let chat = chat.bind(py);
            let dialog = py.import("chat")?.call_method1("_chat_row", (uid, chat))?;
            let row = dialog_preview_file(
                &py.import("state")?.getattr("DB")?,
                chat,
                attachment.bind(py),
                uid,
            )?;
            if row.is_none() {
                return Err(gone(py)?);
            }
            let mid = row.get_item("media_id")?;
            py.import("lock_policy")?
                .call_method1("require_media", (uid, &mid))?;
            let app = py.import("my_files")?;
            let name = row.get_item("name")?;
            let kind = app.call_method1("stored_preview_kind", (&name, row.get_item("mime")?))?;
            let web = matches!(kind.extract::<&str>(), Ok("html" | "svg"));
            if web
                && (dialog.get_item("protected_used")?.is_truthy()?
                    || py
                        .import("protected_policy")?
                        .call_method1("media_is_protected", (uid, &mid))?
                        .is_truthy()?)
            {
                return Err(protected(py.import("chat_preview")?.as_any())?);
            }
            if web || matches!(kind.extract::<&str>(), Ok("pdf" | "text")) {
                return app.call_method(
                    "local_preview",
                    (uid, mid, name),
                    Some(&obj!(py,"kind"=>kind)),
                );
            }
            if !kind.is_truthy()? {
                return Err(gone(py)?);
            }
            py.import("media")?.call_method(
                "serve",
                (uid, mid, request),
                Some(&obj!(py,"cache"=>"no-store")),
            )
        })
        .await
    })
}

#[pyfunction]
fn chat_file_change(
    uid: Value,
    chat: Value,
    mid: String,
    before: Option<String>,
    after: Option<String>,
) -> Task {
    Task::new(move |io| async move {
        let (name, revisions, paths) = Python::attach(|py| -> PyResult<_> {
            let app = py.import("chat_info")?;
            let dialog = py.import("chat")?;
            let row = dialog.call_method1(
                "unprotected",
                (dialog.call_method1("_chat_row", (&uid, chat))?,),
            )?;
            let groups = app
                .call_method1("_session_versions", (&uid, row))?
                .get_item(0)?;
            let Some((name, revisions, pair)) =
                version_pair(groups.cast()?, &mid, before.as_deref(), after.as_deref())?
            else {
                return Err(gone(py)?);
            };
            let paths = PyList::empty(py);
            for item in pair {
                let id = item.get_item("mid")?;
                py.import("lock_policy")?
                    .call_method1("require_media", (&uid, &id))?;
                paths.append(py.import("media")?.call_method1("path", (&uid, id))?)?;
            }
            Ok((
                name.unbind(),
                revisions.unbind(),
                (!paths.is_empty()).then(|| paths.unbind()),
            ))
        })?;
        let texts = if let Some(paths) = paths {
            io.wait(|py| {
                let limit = py.import("chat_info")?.getattr("DIFF_BYTES")?;
                py.import("asyncio")?.call_method1(
                    "to_thread",
                    (wrap_pyfunction!(dialog_diff_read, py)?, paths, limit),
                )
            })
            .await?
        } else {
            Python::attach(|py| py.None())
        };
        Python::attach(|py| {
            Ok(
                dialog_diff(name.bind(py), revisions.bind(py).as_any(), texts.bind(py))?
                    .into_any()
                    .unbind(),
            )
        })
    })
}

#[pyfunction]
fn project_show_file(uid: Value, pid: Value, item: Value, source: bool, page: Value) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            let app = py.import("chat_project_files")?;
            let files = py.import("my_files")?;
            let checks = (
                app.getattr("_asset")?,
                app.getattr("_preview_kind")?,
                app.getattr("protected_media")?,
            );
            let (author, mid, name, kind) = project_preview_access(
                uid.bind(py),
                pid.bind(py),
                item.bind(py),
                source,
                checks,
                &app.getattr("_error")?,
                &files.getattr("PROTECTED")?,
            )?;
            if source {
                return files.call_method1("local_source", (author, mid));
            }
            files.call_method(
                "local_preview",
                (author, mid, name),
                Some(&obj!(py,"kind"=>kind,"page"=>page)),
            )
        })
        .await
    })
}

fn restricted(py: Python<'_>) -> PyResult<Obj<'_>> {
    py.import("lock_policy")?
        .getattr("RESTRICTED")?
        .getattr("get")
}

#[pyfunction]
fn project_translation_source(uid: Value, pid: Value, path: String, request: Value) -> Task {
    Task::new(move |io| async move {
        let (parent, mid, name, path) = Python::attach(|py| -> PyResult<_> {
            let app = py.import("chat_project_files")?;
            let checks = (
                restricted(py)?,
                py.import("chat_projects")?.getattr("access")?,
                app.getattr("_name")?,
                app.getattr("_asset")?,
                app.getattr("protected_media")?,
            );
            let errors = (
                app.getattr("_error")?,
                py.import("my_files")?.getattr("PROTECTED")?,
            );
            let (parent, mid, name) = dialog_translation_file(
                &py.import("state")?.getattr("DB")?,
                uid.bind(py),
                pid.bind(py),
                &path,
                app.getattr("DEPTH_MAX")?.extract()?,
                checks,
                errors,
            )?;
            let path = py.import("media")?.call_method1("path", (&uid, &mid))?;
            Ok((parent.unbind(), mid.unbind(), name.unbind(), path.unbind()))
        })?;
        let read = io
            .wait(|py| {
                let limit = py.import("documents")?.getattr("DOC_MAX")?.add(1)?;
                py.import("asyncio")?.call_method1(
                    "to_thread",
                    (wrap_pyfunction!(dialog_file_read, py)?, path, limit),
                )
            })
            .await;
        Python::attach(|py| {
            let app = py.import("chat_project_files")?;
            let data = match read {
                Err(err) if err.is_instance_of::<PyOSError>(py) => {
                    return Err(PyErr::from_value(app.call_method1(
                        "HTTPException",
                        (503, py.import("forms")?.getattr("STORAGE")?),
                    )?));
                }
                other => other?,
            };
            py.import("auth")?.call_method1("recheck", (request,))?;
            let verify = (
                restricted(py)?,
                app.getattr("_asset")?,
                app.getattr("protected_media")?,
                app.getattr("_error")?,
            );
            dialog_translation_verify(
                uid.bind(py),
                pid.bind(py),
                parent.bind(py),
                mid.bind(py),
                data.bind(py),
                py.import("documents")?.getattr("DOC_MAX")?.extract()?,
                verify,
            )?;
            let headers = obj!(py,"Cache-Control"=>"no-store","Content-Disposition"=>py.import("media")?.call_method1("disposition",(name,))?);
            app.call_method(
                "Response",
                (data,),
                Some(&obj!(py,"media_type"=>"application/octet-stream","headers"=>headers)),
            )
            .map(Bound::unbind)
        })
    })
}

#[pyfunction]
fn project_prepare_zip(
    uid: Value,
    pid: Value,
    request: Value,
    parent: Value,
    items: Value,
    check: bool,
) -> Task {
    Task::new(move |io| async move {
        let (entries, assets, title) = Python::attach(|py| -> PyResult<_> {
            let app = py.import("chat_project_files")?;
            let project = py
                .import("chat_projects")?
                .call_method1("access", (&uid, &pid))?;
            let limits = (
                app.getattr("CHAT_FILES")?,
                app.getattr("SELECTION_MAX")?.extract()?,
                app.getattr("NAME_MAX")?.extract()?,
            );
            let handlers = (
                app.getattr("_archive_entries")?,
                app.getattr("_entry")?,
                app.getattr("_archive_rows")?,
                app.getattr("_selection")?,
            );
            let checks = (
                app.getattr("_chat_files")?,
                py.import("lock_policy")?.getattr("require_media")?,
                app.getattr("_archive_asset")?,
                app.getattr("_error")?,
            );
            let (entries, assets, title) = dialog_project_archive(
                uid.bind(py),
                pid.bind(py),
                &project,
                (parent.into_bound(py), items.into_bound(py)),
                limits,
                handlers,
                checks,
            )?;
            Ok((entries.unbind(), assets.unbind(), title.unbind()))
        })?;
        if Python::attach(|py| !assets.bind(py).is_empty()) {
            let ready = io
                .wait(|py| {
                    py.import("asyncio")?.call_method1(
                        "to_thread",
                        (
                            wrap_pyfunction!(dialog_archive_check, py)?,
                            assets.bind(py).keys(),
                        ),
                    )
                })
                .await;
            Python::attach(|py| match ready {
                Err(err) if err.is_instance_of::<PyOSError>(py) => Err(PyErr::from_value(
                    py.import("chat_project_files")?.call_method1(
                        "_error",
                        (409, "missing", "выбранный файл недоступен в хранилище"),
                    )?,
                )),
                other => other.map(drop),
            })?;
        }
        Python::attach(|py| {
            let app = py.import("chat_project_files")?;
            if check {
                return Ok(
                    project_archive_url(request.bind(py), &app.getattr("urlencode")?)?
                        .into_any()
                        .unbind(),
                );
            }
            let transfer = project_zip_stream(uid, pid, request, entries, assets);
            let stream = py
                .import("studio_native")?
                .call_method1("stream", (transfer,))?;
            let filename = app.call_method1("_source_name", (title,))?.add(".zip")?;
            let disposition = py
                .import("media")?
                .call_method1("disposition", (filename,))?;
            let headers = obj!(py,"Content-Disposition"=>disposition,"Cache-Control"=>"no-store","X-Content-Type-Options"=>"nosniff");
            app.call_method(
                "StreamingResponse",
                (stream,),
                Some(&obj!(py,"media_type"=>"application/zip","headers"=>headers)),
            )
            .map(Bound::unbind)
        })
    })
}

#[pyfunction]
fn project_run_indexer() -> Task {
    Task::new(move |io| async move {
        loop {
            let retry = io
                .wait(|py| {
                    let files = py.import("chat_project_files")?;
                    files.setattr("INDEX_DIRTY", false)?;
                    files.call_method0("_index_pass")
                })
                .await?;
            if Python::attach(|py| retry.is_truthy(py))? {
                io.wait(|py| py.import("clock")?.call_method1("SLEEP", (1,)))
                    .await?;
            } else if !Python::attach(|py| {
                py.import("chat_project_files")?
                    .getattr("INDEX_DIRTY")?
                    .is_truthy()
            })? {
                return Ok(Python::attach(|py| py.None()));
            }
        }
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(chat_open_preview, m)?)?;
    m.add_function(wrap_pyfunction!(chat_read_preview, m)?)?;
    m.add_function(wrap_pyfunction!(chat_attachment_preview, m)?)?;
    m.add_function(wrap_pyfunction!(chat_file_change, m)?)?;
    m.add_function(wrap_pyfunction!(project_show_file, m)?)?;
    m.add_function(wrap_pyfunction!(project_translation_source, m)?)?;
    m.add_function(wrap_pyfunction!(project_prepare_zip, m)?)?;
    m.add_function(wrap_pyfunction!(project_run_indexer, m)?)?;
    Ok(())
}
