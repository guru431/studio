//! Проверка доступа к архиву и отдельному файлу, загрузка исходника в медиатеку.
use crate::{
    async_task::{Task, Value},
    media_persistence::{media_archive_access, media_file_response},
    media_requests::{media_viewer_access, workbench_finish_input},
    processing_flows::media_delivery::copy_input,
    workbench_jobs::media_upload_plan,
    workbench_upload::media_close_upload,
};
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::{PyFileNotFoundError, PyOSError};
use pyo3::prelude::*;
use pyo3::types::PyDict;

fn storage_error(py: Python<'_>, error: PyErr, row: Option<&Value>) -> PyResult<Value> {
    if !error.is_instance_of::<PyOSError>(py) {
        return Err(error);
    }
    let app = py.import("media")?;
    let log = app.getattr("log")?;
    if let Some(row) = row {
        if error.is_instance_of::<PyFileNotFoundError>(py) {
            return Err(PyErr::from_value(
                app.call_method1("HTTPException", (404, app.getattr("GONE")?))?,
            ));
        }
        log.call_method1(
            "warning",
            (
                "media %s: хранилище недоступно",
                row.bind(py).get_item("id")?,
            ),
        )?;
    } else {
        log.call_method1("warning", ("archive: хранилище недоступно",))?;
    }
    let details = obj!(py, "code"=>"storage", "message"=>"хранилище недоступно");
    Err(PyErr::from_value(
        app.call_method1("HTTPException", (503, details))?,
    ))
}

#[pyfunction]
fn media_prepare_archive(uid: i64, ids: Value) -> Task {
    Task::new(move |io| async move {
        let rows = Python::attach(|py| {
            let app = py.import("media")?;
            let rows = app.call_method1("_archive_rows", (uid, ids))?;
            media_archive_access(
                uid,
                &rows,
                &app.getattr("protected_policy")?.getattr("require_media")?,
                &app.getattr("HTTPException")?,
                &app.getattr("GONE")?,
            )?;
            Ok::<_, PyErr>(rows.unbind())
        })?;
        let probe = io
            .wait(|py| {
                let probe = py
                    .import("media")?
                    .getattr("core")?
                    .getattr("media_archive_probe")?;
                let root = py.import("state")?.getattr("CFG")?.getattr("media_dir")?;
                let file = rows.bind(py).get_item(0)?.get_item("rel_path")?;
                py.import("asyncio")?
                    .call_method1("to_thread", (probe, root, file))
            })
            .await;
        if let Err(e) = probe {
            return Python::attach(|py| storage_error(py, e, None));
        }
        Ok(rows)
    })
}

#[pyfunction]
fn media_prepare_file(
    uid: i64,
    id: Value,
    request: Value,
    thumb: bool,
    options: (Option<String>, bool, bool, String),
    audience: bool,
) -> Task {
    Task::new(move |io| async move {
        let (row, file) = Python::attach(|py| -> PyResult<_> {
            let app = py.import("media")?;
            let row = app.call_method1("_row", (uid, &id))?;
            let file = app.call_method1("_file", (&row, thumb))?;
            Ok((row.unbind(), file.unbind()))
        })?;
        let size = io
            .wait(|py| {
                py.import("asyncio")?
                    .call_method1("to_thread", (file.getattr(py, "stat")?,))
            })
            .await;
        let size = match size {
            Ok(stat) => Python::attach(|py| stat.getattr(py, "st_size"))?,
            Err(e) => return Python::attach(|py| storage_error(py, e, Some(&row))),
        };
        Python::attach(|py| {
            let (name, attachment, download, cache) = options;
            let (mime, headers) = media_file_response(
                row.bind(py),
                name.as_deref(),
                attachment,
                download,
                &cache,
                file.bind(py).getattr("name")?.extract()?,
            )?;
            let viewer = if audience {
                let sections = py.import("lock_policy")?.getattr("media_sections")?;
                Some(media_viewer_access(
                    uid,
                    id.bind(py),
                    request.bind(py),
                    &sections,
                )?)
            } else {
                None
            };
            (file, size, mime, headers, viewer).into_py_any(py)
        })
    })
}

#[pyfunction]
fn workbench_upload_input(request: Value, ident: Value, filename: Value) -> Task {
    Task::new(move |io| async move {
        let (uid, path, target, temp, limit, reserve) = Python::attach(|py| -> PyResult<_> {
            let app = py.import("media_workbench")?;
            let uid = request
                .bind(py)
                .getattr("state")?
                .getattr("user")?
                .getattr("id")?
                .extract::<i64>()?;
            app.getattr("operations")?.call_method1("check", (uid,))?;
            let (path, job): (Value, Value) =
                app.call_method1("owned", (&request, ident))?.extract()?;
            app.call_method1("uploading", (&path,))?;
            let (target, temp, limit, reserve): (Value, Value, i128, i128) = media_upload_plan(
                path.bind(py),
                job.bind(py),
                &app.getattr("spool")?,
                app.getattr("FILE_MAX")?.extract()?,
                filename.bind(py),
                &app.getattr("fail")?,
            )?
            .extract()?;
            app.getattr("STAGED")?.call_method1("add", (&path,))?;
            Ok((uid, path, target, temp, limit, reserve))
        })?;
        let result = async {
            let output = Python::attach(|py| temp.call_method1(py, "open", ("xb",)))?;
            let (body, stream, folder, staging) = Python::attach(|py| {
                (
                    request.clone_ref(py),
                    output.clone_ref(py),
                    path.clone_ref(py),
                    temp.clone_ref(py),
                )
            });
            let size = copy_input(io, body, stream, folder, staging, limit, reserve).await;
            Python::attach(|py| {
                output.call_method0(py, "close")?;
                let app = py.import("media_workbench")?;
                let paths = (
                    path.bind(py).clone(),
                    temp.bind(py).clone(),
                    target.into_bound(py),
                );
                let actions = (
                    app.getattr("auth")?.getattr("recheck")?,
                    app.getattr("operations")?.getattr("check")?,
                    app.getattr("os")?.getattr("utime")?,
                );
                workbench_finish_input(
                    request.bind(py),
                    uid,
                    size?.extract(py)?,
                    paths,
                    actions,
                    &app.getattr("fail")?,
                    &app.getattr("HTTPException")?,
                )
            })
        }
        .await;
        Python::attach(|py| {
            let app = py.import("media_workbench")?;
            let spool = app.getattr("spool")?;
            let result = result.or_else(|e| {
                if !e.is_instance_of::<PyOSError>(py) {
                    return Err(e);
                }
                if spool
                    .getattr("SPACE_ERRORS")?
                    .contains(e.value(py).getattr("errno")?)?
                {
                    app.call_method1(
                        "fail",
                        (507, "media_space", "Недостаточно места для обработки медиа"),
                    )?;
                }
                Err(PyErr::from_value(app.call_method1(
                    "HTTPException",
                    (503, app.getattr("forms")?.getattr("STORAGE")?),
                )?))
            });
            media_close_upload(
                path.bind(py),
                temp.bind(py),
                &app.getattr("STAGED")?,
                &spool.getattr("write")?,
            )?;
            result.map(|()| py.None())
        })
    })
}

#[pyfunction]
fn workbench_result_bytes(path: Value) -> Task {
    Task::new(move |io| async move {
        let source = Python::attach(|py| {
            py.import("media_spool")?
                .call_method1("open_regular", (path,))
                .map(Bound::unbind)
        })?;
        let result = async {
            loop {
                let chunk = io
                    .wait(|py| {
                        py.import("audio")?
                            .call_method1("file_io", (source.getattr(py, "read")?, 1 << 20))
                    })
                    .await?;
                if !Python::attach(|py| chunk.is_truthy(py))? {
                    return Ok(Python::attach(|py| py.None()));
                }
                io.emit(chunk).await?;
            }
        }
        .await;
        Python::attach(|py| source.call_method0(py, "close"))?;
        result
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(media_prepare_archive, m)?)?;
    m.add_function(wrap_pyfunction!(media_prepare_file, m)?)?;
    m.add_function(wrap_pyfunction!(workbench_upload_input, m)?)?;
    m.add_function(wrap_pyfunction!(workbench_result_bytes, m)?)
}
