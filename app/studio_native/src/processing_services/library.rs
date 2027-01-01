//! Папки медиатеки, занятые места в очереди и выдача результатов.
use crate::{
    async_task::{Task, Value},
    gallery_requests::workbench_recording,
    media_requests::{workbench_change, workbench_library_access},
    media_runner::media_job_page,
    media_staging::{media_result_headers, owner_jobs},
    sqlite::Obj,
    workbench_jobs::queue_space,
    worker_control::expire_staged,
    worker_operations::workbench_results,
};
use pyo3::IntoPyObjectExt;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet, PyString};

#[pyfunction]
fn workbench_queue(path: &Obj<'_>, uid: &Obj<'_>, inputs: u64) -> PyResult<()> {
    let py = path.py();
    let app = py.import("media_workbench")?;
    let spool = app.getattr("spool")?;
    let folders = spool.call_method1("jobs", (path,))?;
    let idle = spool.getattr("UPLOAD_IDLE")?.extract::<f64>()?;
    let now = app.getattr("time")?.getattr("time")?;
    // Во время загрузки место принадлежит запросу, даже если статус давно не обновлялся.
    expire_staged(
        &folders,
        &app.getattr("STAGED")?,
        &spool.getattr("status")?,
        |folder, file| {
            let age = now.call0()?.extract::<f64>()?
                - file
                    .call_method0("stat")?
                    .getattr("st_mtime")?
                    .extract::<f64>()?;
            if age > idle {
                folder
                    .call_method1("joinpath", ("cancel",))?
                    .call_method0("touch")?;
                spool.call_method1("write", (file, obj!(py, "state"=>"cancelled")))?;
            }
            Ok(())
        },
    )?;
    let space = app.getattr("shutil")?.getattr("disk_usage")?;
    if let Some(error) = queue_space(path, uid, inputs, &spool, &space)? {
        return Err(PyErr::from_value(app.call_method1("HTTPException", error)?));
    }
    Ok(())
}

#[pyfunction]
fn workbench_list_jobs<'py>(uid: &Obj<'py>) -> PyResult<Bound<'py, PyDict>> {
    let py = uid.py();
    let app = py.import("media_workbench")?;
    let spool = app.getattr("spool")?;
    let root = spool.call_method0("root")?;
    if root.is_none() {
        return media_job_page(&PyList::empty(py));
    }
    let items = owner_jobs(
        &spool.call_method1("jobs", (root,))?,
        uid,
        &spool.getattr("read")?,
        |folder| {
            folder
                .call_method1("joinpath", ("purge",))?
                .call_method0("exists")?
                .is_truthy()
        },
        &app.getattr("describe")?,
    )?;
    media_job_page(&items)
}

#[pyfunction]
fn workbench_load_library(uid: i64, root: Value, access: Option<(Value, Value)>) -> Task {
    Task::new(move |io| async move {
        let entries = io
            .wait(|py| {
                let read = py
                    .import("media_workbench")?
                    .getattr("library")?
                    .getattr("read")?;
                py.import("asyncio")?
                    .call_method1("to_thread", (read, root, uid))
            })
            .await?;
        Python::attach(|py| {
            let app = py.import("media_workbench")?;
            let usage = app.getattr("library")?.getattr("usage")?;
            if let Some((request, sources)) = access {
                let checks = (
                    app.getattr("auth")?.getattr("recheck")?,
                    app.getattr("operations")?.getattr("check")?,
                    usage,
                );
                workbench_library_access(
                    request.bind(py),
                    uid,
                    entries.bind(py).cast()?,
                    sources.bind(py),
                    checks,
                    &app.getattr("fail")?,
                )?
                .into_py_any(py)
            } else {
                let result = obj!(py, "found"=>entries.is_truthy(py)?);
                result.call_method1("update", (usage.call1((entries,))?,))?;
                Ok(result.into_any().unbind())
            }
        })
    })
}

#[pyfunction]
fn workbench_browse_library(uid: i64, parent: Value, sources: Value) -> Task {
    Task::new(move |io| async move {
        let root = Python::attach(|py| -> PyResult<_> {
            let app = py.import("media_workbench")?;
            if app.getattr("spool")?.call_method0("root")?.is_none()
                && !parent.is_truthy(py)?
                && !sources.is_truthy(py)?
            {
                return Ok(None);
            }
            Ok(Some(app.call_method0("library_root")?.unbind()))
        })?;
        let Some(root) = root else {
            return Python::attach(|py| obj!(py, "available"=>false).into_py_any(py));
        };
        io.wait(|py| {
            let read = py
                .import("media_workbench")?
                .getattr("core")?
                .getattr("library_browse")?;
            py.import("asyncio")?
                .call_method1("to_thread", (read, root, uid, parent, sources))
        })
        .await
    })
}

#[pyfunction]
fn workbench_change_library(uid: i64, body: Value) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            let app = py.import("media_workbench")?;
            let name = workbench_change(
                body.bind(py),
                uid,
                &app.getattr("operations")?.getattr("check")?,
                &app.getattr("fail")?,
            )?;
            let change = app.getattr("core")?.getattr("library_change_request")?;
            py.import("asyncio")?.call_method1(
                "to_thread",
                (change, app.call_method0("library_root")?, uid, body, name),
            )
        })
        .await
    })
}

#[pyfunction]
fn workbench_download_result(request: Value, id: Value, file: Value, changed: bool) -> Task {
    Task::new(move |io| async move {
        let (path, job, names, archive) = Python::attach(|py| -> PyResult<_> {
            let app = py.import("media_workbench")?;
            let (path, job): (Obj, Obj) = app.call_method1("owned", (request, id))?.extract()?;
            let names =
                workbench_results(&path, &app.getattr("spool")?, false, &app.getattr("fail")?)?;
            let archive = file.is_none(py) && names.is_truthy()?;
            Ok((path.unbind(), job.unbind(), names.unbind(), archive))
        })?;
        let contents = io
            .wait(|py| {
                let core = py.import("media_workbench")?.getattr("core")?;
                let aio = py.import("asyncio")?;
                if archive {
                    aio.call_method1(
                        "to_thread",
                        (
                            core.getattr("workbench_result_archive")?,
                            path,
                            &job,
                            names,
                            changed,
                        ),
                    )
                } else {
                    aio.call_method1(
                        "to_thread",
                        (core.getattr("workbench_result_file")?, path, names, file),
                    )
                }
            })
            .await?;
        Python::attach(|py| (job, archive, contents).into_py_any(py))
    })
}

#[pyfunction]
fn workbench_archive_chunks<'py>(request: &Obj<'py>, entries: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = request.py();
    let app = py.import("media_workbench")?;
    let uid = request.getattr("state")?.getattr("user")?.getattr("id")?;
    let media = app.getattr("media")?;
    let options =
        obj!(py, "strict"=>true, "opener"=>app.getattr("spool")?.getattr("open_regular")?);
    let chunks = media.call_method(
        "_zip",
        (entries, media.call_method1("user_zone", (&uid,))?),
        Some(&options),
    )?;
    let operation = app.getattr("core")?.call_method1(
        "media_archive_chunks",
        (
            chunks,
            app.getattr("iterate_in_threadpool")?,
            request,
            uid,
            py.None(),
        ),
    )?;
    app.call_method1("stream", (operation,))
}

fn archive<'py>(request: &Obj<'py>, entries: &Obj<'py>, library: bool) -> PyResult<Obj<'py>> {
    let py = request.py();
    let app = py.import("media_workbench")?;
    let chunks = workbench_archive_chunks(request, entries)?;
    let headers = if library {
        let name = app
            .getattr("media")?
            .call_method1("disposition", ("media.zip",))?;
        obj!(py, "Cache-Control"=>"private, no-store", "Content-Disposition"=>name)
    } else {
        media_result_headers(py, "media.zip", true)?
    };
    app.call_method(
        "StreamingResponse",
        (chunks,),
        Some(&obj!(py, "media_type"=>"application/zip", "headers"=>headers)),
    )
}

#[pyfunction]
fn workbench_library_response(request: Value, items: Value, preview: Option<bool>) -> Task {
    Task::new(move |io| async move {
        let result = io
            .wait(|py| {
                let app = py.import("media_workbench")?;
                let root = app.call_method0("library_root")?;
                let uid = request
                    .bind(py)
                    .getattr("state")?
                    .getattr("user")?
                    .getattr("id")?;
                let core = app.getattr("core")?;
                let aio = app.getattr("asyncio")?;
                if let Some(preview) = preview {
                    aio.call_method1(
                        "to_thread",
                        (
                            core.getattr("library_asset_request")?,
                            root,
                            uid,
                            items,
                            preview,
                        ),
                    )
                } else {
                    aio.call_method1(
                        "to_thread",
                        (core.getattr("library_zip_request")?, root, uid, items),
                    )
                }
            })
            .await?;
        Python::attach(|py| {
            if preview.is_none() {
                return archive(request.bind(py), result.bind(py), true).map(Bound::unbind);
            }
            let (target, fields): (Obj, Bound<PyDict>) = result.extract(py)?;
            py.import("media_workbench")?
                .call_method("FileResponse", (target,), Some(&fields))
                .map(Bound::unbind)
        })
    })
}

#[pyfunction]
fn workbench_result_response(request: Value, ident: Value, file: Value, changed: bool) -> Task {
    Task::new(move |io| async move {
        let lookup = Python::attach(|py| {
            workbench_download_result(request.clone_ref(py), ident, file, changed)
        });
        let result = super::workers::nested(&io, lookup).await?;
        Python::attach(|py| {
            let (job, zipped, contents): (Obj, bool, Obj) = result.extract(py)?;
            if zipped {
                return archive(request.bind(py), &contents, false).map(Bound::unbind);
            }
            let (target, size, headers): (Obj, u64, Obj) = contents.extract()?;
            let check = Bound::new(
                py,
                super::files::StreamAccess {
                    request: request.clone_ref(py),
                    viewer: job.get_item("owner")?.unbind(),
                    sections: PySet::new(py, ["media"])?.into_any().unbind(),
                },
            )?;
            let opener = py.import("media_spool")?.getattr("open_regular")?;
            super::files::media_range_response(
                &target,
                size,
                PyString::new(py, "application/octet-stream").as_any(),
                request.bind(py),
                &headers,
                check.as_any(),
                Some(opener),
            )
            .map(Bound::unbind)
        })
    })
}

#[pyfunction]
fn workbench_transcribe_result(request: Value, id: Value, file: Value) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            let app = py.import("media_workbench")?;
            let (target, filename): (Obj, Obj) = app
                .call_method1("finished_file", (&request, id, file))?
                .extract()?;
            let transcripts = app.getattr("transcripts")?;
            let tools = (
                app.getattr("transcribe_type")?,
                app.getattr("quote")?,
                transcripts.clone(),
            );
            let (name, mime, conn, model, language, length) = workbench_recording(
                request.bind(py),
                &target,
                &filename,
                tools,
                &app.getattr("fail")?,
                &app.getattr("forms")?.getattr("NOT_AUDIO")?,
            )?;
            let stream = app.call_method1("result_bytes", (target,))?;
            transcripts.call_method(
                "enqueue_stream",
                (request, stream, name, mime, conn, model, language),
                Some(&obj!(py, "length"=>length)),
            )
        })
        .await
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(workbench_archive_chunks, m)?)?;
    m.add_function(wrap_pyfunction!(workbench_library_response, m)?)?;
    m.add_function(wrap_pyfunction!(workbench_result_response, m)?)?;
    m.add_function(wrap_pyfunction!(workbench_queue, m)?)?;
    m.add_function(wrap_pyfunction!(workbench_list_jobs, m)?)?;
    m.add_function(wrap_pyfunction!(workbench_load_library, m)?)?;
    m.add_function(wrap_pyfunction!(workbench_browse_library, m)?)?;
    m.add_function(wrap_pyfunction!(workbench_change_library, m)?)?;
    m.add_function(wrap_pyfunction!(workbench_download_result, m)?)?;
    m.add_function(wrap_pyfunction!(workbench_transcribe_result, m)?)
}
