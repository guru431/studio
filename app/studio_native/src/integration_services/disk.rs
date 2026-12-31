//! WebDAV. Подготовка файла не занимает слот отправки, первый блок
//! скачивания проверяется до ответа, при закрытии SSE ждём остановку PUT.
use super::{Io, Reply, Task, Value};
use crate::bounded_body::read_limited;
use crate::disk_operations::{disk_check_library, disk_stream_plan, disk_upload_request};
use crate::disk_requests::{
    disk_account_finish, disk_account_start, disk_multistatus, disk_validate_payload,
};
use crate::disk_transfers::disk_upload_event;
use crate::disk_wire::{disk_download_failure, disk_file_stream};
use crate::sqlite::write_in;
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::{PyOSError, PyTimeoutError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList};

type Connection = (Value, Value, Value);

#[pyfunction]
fn disk_read_model(request: Value, model: Value, limit: usize) -> Task {
    Task::new(move |io| async move {
        let raw = io
            .wait(|py| {
                py.import("yandex_disk")?
                    .call_method1("member", (&request,))?;
                py.import("forms")?
                    .call_method1("read_body", (&request, limit))
            })
            .await?;
        Python::attach(|py| {
            let disk = py.import("yandex_disk")?;
            py.import("auth")?.call_method1("recheck", (&request,))?;
            disk.call_method1("member", (request,))?;
            // Ответ об ошибке не возвращает путь и пароль из исходного JSON.
            disk_validate_payload(
                model.bind(py),
                raw.bind(py),
                &disk.getattr("ValidationError")?,
                &disk.getattr("HTTPException")?,
            )
            .map(Bound::unbind)
        })
    })
}

#[pyfunction]
fn disk_save_account(request: Value, account: Value, add: bool, encrypt: Value) -> Task {
    Task::new(move |io| async move {
        let saved = io
            .wait(|py| {
                let disk = py.import("yandex_disk")?;
                disk.call_method1("read_model", (&request, disk.getattr("Credentials")?))
            })
            .await?;
        let (uid, previous) = Python::attach(|py| -> PyResult<_> {
            let disk = py.import("yandex_disk")?;
            let lookup = (
                disk.getattr("member")?,
                disk.getattr("require_account")?,
                disk.getattr("account_rows")?,
            );
            let (uid, row) = disk_account_start(
                request.bind(py),
                saved.bind(py),
                account.bind(py),
                add,
                lookup,
                &disk.getattr("HTTPException")?,
            )?;
            Ok((uid, row.into_py_any(py)?))
        })?;
        io.wait(|py| {
            let saved = saved.bind(py);
            let credentials = py.import("httpx")?.call_method1(
                "BasicAuth",
                (saved.getattr("login")?, saved.getattr("password")?),
            )?;
            py.import("yandex_disk")?
                .call_method1("verify_root", (credentials,))
        })
        .await?;
        Python::attach(|py| {
            let disk = py.import("yandex_disk")?;
            let db = py.import("state")?.getattr("DB")?;
            let checks = (
                disk.getattr("check_connection")?,
                py.import("auth")?.getattr("recheck")?,
                disk.getattr("member")?,
            );
            let lookup = (
                disk.getattr("account_rows")?,
                disk.getattr("connection_changed")?,
            );
            let store = (
                disk.getattr("accounts")?,
                disk.getattr("credentials")?,
                encrypt.into_bound(py),
            );
            write_in(&db, true, || {
                let out = disk_account_finish(
                    &db,
                    uid,
                    request.bind(py),
                    previous.bind(py),
                    saved.bind(py),
                    add,
                    checks,
                    lookup,
                    store,
                    &disk.getattr("HTTPException")?,
                )?;
                Ok(out.into_any().unbind())
            })
        })
    })
}

#[pyfunction]
fn receive(response: Value, xml: bool) -> Task {
    Task::new(move |io| async move {
        let status: u16 = Python::attach(|py| response.bind(py).getattr("status_code")?.extract())?;
        if !xml || status != 207 {
            return Python::attach(|py| (status, py.None()).into_py_any(py));
        }
        let bytes = io
            .wait(|py| {
                let blocks = response.bind(py).call_method0("aiter_bytes")?;
                let maximum = py.import("yandex_disk")?.getattr("XML_MAX")?.extract()?;
                py.import("studio_native")?
                    .call_method1("execute", (read_limited(&blocks, maximum)?,))
            })
            .await?;
        Python::attach(|py| {
            let disk = py.import("yandex_disk")?;
            if bytes.is_none(py) {
                disk.call_method1(
                    "fail",
                    (
                        502,
                        "yandex_disk_listing",
                        "Список папок на Яндекс Диске слишком большой",
                    ),
                )?;
            }
            let tree = disk_multistatus(
                bytes.bind(py),
                &disk.getattr("ElementTree")?,
                &disk.getattr("DAVTree")?,
                &disk.getattr("HTTPException")?,
            )?;
            (status, tree).into_py_any(py)
        })
    })
}

#[pyfunction]
fn exchange(_timer: Value, method: Value, path: Value, options: Py<PyDict>, xml: bool) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            let url = py.import("yandex_disk")?.getattr("ORIGIN")?.add(path)?;
            let context = py.import("state")?.getattr("HTTP")?.call_method(
                "stream",
                (method, url),
                Some(options.bind(py)),
            )?;
            py.import("studio_native")?
                .call_method1("within", (context, wrap_pyfunction!(receive, py)?, xml))
        })
        .await
    })
}

#[pyfunction]
fn disk_webdav(
    auth: Value,
    method: Value,
    path: Value,
    wait: Value,
    xml: bool,
    headers: Value,
    options: Py<PyDict>,
) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            let out = obj!(py, "Accept-Encoding"=>"identity");
            if headers.is_truthy(py)? {
                out.call_method1("update", (headers,))?;
            }
            let options = options.bind(py);
            options.set_item("headers", out)?;
            options.set_item("auth", auth)?;
            options.set_item("follow_redirects", false)?;
            let timer = py.import("asyncio")?.call_method1("timeout", (wait,))?;
            py.import("studio_native")?.call_method1(
                "within",
                (
                    timer,
                    wrap_pyfunction!(exchange, py)?,
                    method,
                    path,
                    options,
                    xml,
                ),
            )
        })
        .await
        .or_else(|error| {
            Python::attach(|py| {
                let http = py.import("httpx")?;
                let failure = if error.is_instance_of::<PyTimeoutError>(py)
                    || error.matches(py, &http.getattr("TimeoutException")?)?
                {
                    (504, "yandex_disk_timeout", "Яндекс Диск не ответил вовремя")
                } else if error.matches(py, &http.getattr("HTTPError")?)? {
                    (
                        502,
                        "yandex_disk_upstream",
                        "Яндекс Диск не выполнил запрос",
                    )
                } else {
                    return Err(error);
                };
                py.import("yandex_disk")?
                    .call_method1("fail", failure)
                    .map(Bound::unbind)
            })
        })
    })
}

#[pyfunction]
fn disk_get_bytes(request: Value, row: Value, auth: Value, parts: Value) -> Task {
    Task::new(move |io| async move {
        let stack = Python::attach(|py| {
            py.import("contextlib")?
                .call_method0("AsyncExitStack")
                .map(Bound::unbind)
        })?;
        let response = io.wait(|py| {
            let disk = py.import("yandex_disk")?;
            disk.call_method1("check_connection", (&request, &row))?;
            let url = disk.getattr("ORIGIN")?.add(disk.call_method1("url_path", (parts,))?)?;
            let options = obj!(py, "auth"=>auth, "follow_redirects"=>false, "headers"=>obj!(py, "Accept-Encoding"=>"identity"));
            let context = py.import("state")?.getattr("HTTP")?.call_method("stream", ("GET", url), Some(&options))?;
            stack.bind(py).call_method1("enter_async_context", (context,))
        }).await?;
        let result = async {
            let chunks = Python::attach(|py| {
                let disk = py.import("yandex_disk")?;
                let response = response.bind(py);
                disk.call_method1("check_status", (response.getattr("status_code")?, (200,)))?;
                response
                    .call_method1("aiter_bytes", (disk.getattr("CHUNK")?,))?
                    .call_method0("__aiter__")
                    .map(Bound::unbind)
            })?;
            while let Some(bytes) = io.next(&chunks).await? {
                Python::attach(|py| {
                    py.import("yandex_disk")?
                        .call_method1("check_connection", (&request, &row))
                        .map(drop)
                })?;
                io.emit(bytes).await?;
            }
            Ok(Python::attach(|py| py.None()))
        }
        .await;
        io.wait(|py| stack.bind(py).call_method0("aclose")).await?;
        result
    })
}

#[pyfunction]
fn disk_download_response(request: Value, token: Value) -> Task {
    Task::new(move |io| async move {
        let (held, stream, mime, headers) = Python::attach(|py| -> PyResult<_> {
            let disk = py.import("yandex_disk")?;
            let (held, row) = disk
                .call_method1("_download", (&request, token))?
                .extract()?;
            let methods = (disk.getattr("disk_bytes")?, disk.getattr("disk_archive")?);
            let (stream, (mime, headers)) = disk_stream_plan(
                &held,
                &row,
                request.bind(py),
                &disk.getattr("account_auth")?,
                &py.import("clock")?.getattr("NOW")?,
                methods,
            )?;
            Ok((held.unbind(), stream.unbind(), mime, headers.unbind()))
        })?;
        let first = io.next(&stream).await.or_else(|error| {
            Python::attach(|py| {
                if error.matches(py, &py.import("asyncio")?.getattr("CancelledError")?)?
                    || error.matches(py, &py.import("yandex_disk")?.getattr("HTTPException")?)?
                    || error.matches(py, &py.import("httpx")?.getattr("HTTPError")?)?
                {
                    return Err(PyErr::from_value(disk_download_failure(
                        held.bind(py),
                        error.value(py),
                        false,
                    )?));
                }
                Err(error)
            })
        })?;
        Python::attach(|py| {
            let first = first.unwrap_or_else(|| PyBytes::new(py, b"").into_any().unbind());
            let content = py
                .import("studio_native")?
                .call_method1("stream", (disk_file_stream(held, stream, first),))?;
            let options = obj!(py, "media_type"=>mime, "headers"=>headers);
            py.import("yandex_disk")?
                .call_method("StreamingResponse", (content,), Some(&options))
                .map(Bound::unbind)
        })
    })
}

#[pyfunction]
fn disk_put(
    connection: Connection,
    parts: Value,
    stream: Value,
    size: u64,
    wait: Value,
    progress: Value,
) -> Task {
    Task::new(move |io| async move {
        let status = io
            .wait(|py| {
                let (request, row, auth) = connection;
                let disk = py.import("yandex_disk")?;
                disk.call_method1("check_connection", (&request, row))?;
                let methods = (disk.getattr("url_path")?, disk.getattr("chunks")?);
                let (path, content, headers) = disk_upload_request(
                    request.bind(py),
                    stream.bind(py),
                    progress.bind(py),
                    size,
                    parts.bind(py),
                    methods,
                )?;
                let options = obj!(py, "wait"=>wait, "content"=>content, "headers"=>headers);
                disk.call_method("dav", (auth, "PUT", path), Some(&options))
            })
            .await?;
        Python::attach(|py| {
            py.import("yandex_disk")?
                .call_method1("check_status", (status.bind(py).get_item(0)?, (201, 204)))?;
            Ok(py.None())
        })
    })
}

struct Export {
    request: Value,
    row: Value,
    auth: Value,
    parts: Value,
    uid: i64,
    target: Value,
    size: u64,
}

impl Export {
    async fn wait(&self, io: &Io, task: &Value, sent: &Py<PyList>) -> PyResult<()> {
        let event = |bytes| {
            Python::attach(|py| {
                disk_upload_event(Some(bytes), self.size, &py.None().into_bound(py))?
                    .into_py_any(py)
            })
        };
        io.emit(event(0)?).await?;
        while !Python::attach(|py| task.bind(py).call_method0("done")?.is_truthy())? {
            io.wait(|py| {
                py.import("asyncio")?.call_method(
                    "wait",
                    (PyList::new(py, [task])?,),
                    Some(&obj!(py, "timeout"=>1)),
                )
            })
            .await?;
            let current = Python::attach(|py| -> PyResult<Option<u64>> {
                if task.bind(py).call_method0("done")?.is_truthy()? {
                    return Ok(None);
                }
                py.import("yandex_disk")?
                    .call_method1("check_connection", (&self.request, &self.row))?;
                sent.bind(py).get_item(0)?.extract().map(Some)
            })?;
            if let Some(current) = current {
                io.emit(event(current)?).await?;
            }
        }
        io.wait(|py| Ok(task.clone_ref(py).into_bound(py))).await?;
        Ok(())
    }

    async fn upload(&self, io: &Io, stack: &Value) -> PyResult<()> {
        let stream = io
            .wait(|py| {
                let slot = py
                    .import("yandex_disk")?
                    .call_method1("upload_slot", (self.uid,))?;
                let stack = stack.bind(py);
                stack.call_method1("enter_context", (slot,))?;
                let context = py
                    .import("async_file")?
                    .call_method1("reading", (&self.target,))?;
                stack.call_method1("enter_async_context", (context,))
            })
            .await?;
        let (sent, task) = Python::attach(|py| -> PyResult<_> {
            let sent = PyList::new(py, [0])?;
            let options = obj!(py, "wait"=>4 * 3600, "progress"=>&sent);
            let args = (
                &self.request,
                &self.row,
                &self.auth,
                &self.parts,
                stream,
                self.size,
            );
            let put = py
                .import("yandex_disk")?
                .call_method("put_stream", args, Some(&options))?;
            let task = py.import("asyncio")?.call_method1("create_task", (put,))?;
            Ok((sent.unbind(), task.unbind()))
        })?;
        let result = self.wait(io, &task, &sent).await;
        io.wait(|py| {
            task.call_method0(py, "cancel")?;
            py.import("asyncio")?.call_method(
                "gather",
                (&task,),
                Some(&obj!(py, "return_exceptions"=>true)),
            )
        })
        .await?;
        result
    }

    fn progress(self) -> Task {
        Task::new(move |io| async move {
            let stack = Python::attach(|py| {
                py.import("contextlib")?
                    .call_method0("AsyncExitStack")
                    .map(Bound::unbind)
            })?;
            let upload = self.upload(&io, &stack).await;
            let result = io
                .wait(|py| stack.bind(py).call_method0("aclose"))
                .await
                .and(upload);
            let event = Python::attach(|py| -> Reply {
                let detail = match result {
                    Ok(()) => py.None().into_bound(py),
                    Err(e)
                        if e.matches(py, &py.import("yandex_disk")?.getattr("HTTPException")?)? =>
                    {
                        e.value(py).getattr("detail")?
                    }
                    Err(e) if e.is_instance_of::<PyOSError>(py) => {
                        py.import("forms")?.getattr("STORAGE")?
                    }
                    Err(e) => return Err(e),
                };
                disk_upload_event(None, self.size, &detail)?.into_py_any(py)
            })?;
            io.emit(event).await?;
            Ok(Python::attach(|py| py.None()))
        })
    }
}

#[pyfunction]
fn disk_export_media(request: Value) -> Task {
    Task::new(move |io| async move {
        let body = io
            .wait(|py| {
                let disk = py.import("yandex_disk")?;
                disk.call_method1("read_model", (&request, disk.getattr("MediaFile")?))
            })
            .await?;
        let (row, auth, parts, uid, root) = Python::attach(|py| -> PyResult<_> {
            let disk = py.import("yandex_disk")?;
            let (row, auth): (Value, Value) = disk
                .call_method1("selected_connection", (&request,))?
                .extract()?;
            let parts = disk.call_method(
                "path_parts",
                (body.getattr(py, "path")?,),
                Some(&obj!(py, "empty"=>false)),
            )?;
            let uid = request
                .bind(py)
                .getattr("state")?
                .getattr("user")?
                .getattr("id")?
                .extract::<i64>()?;
            let root = disk_check_library(
                &py.import("media_spool")?.getattr("root")?,
                &disk.getattr("fail")?,
            )?;
            Ok((row, auth, parts.unbind(), uid, root.unbind()))
        })?;
        let file = io
            .wait(|py| {
                let locate = py
                    .import("studio_native")?
                    .getattr("core")?
                    .getattr("disk_export_file")?;
                py.import("asyncio")?
                    .call_method1("to_thread", (locate, root, uid, body.getattr(py, "id")?))
            })
            .await?;
        let (target, size) = Python::attach(|py| file.extract(py))?;
        io.wait(|py| {
            py.import("yandex_disk")?
                .call_method1("check_destination", (&request, &row, &auth, &parts))
        })
        .await?;
        let export = Export {
            request,
            row,
            auth,
            parts,
            uid,
            target,
            size,
        };
        Python::attach(|py| {
            py.import("studio_native")?
                .call_method1("stream", (export.progress(),))
                .map(Bound::unbind)
        })
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(disk_read_model, m)?)?;
    m.add_function(wrap_pyfunction!(disk_save_account, m)?)?;
    m.add_function(wrap_pyfunction!(disk_webdav, m)?)?;
    m.add_function(wrap_pyfunction!(disk_get_bytes, m)?)?;
    m.add_function(wrap_pyfunction!(disk_download_response, m)?)?;
    m.add_function(wrap_pyfunction!(disk_put, m)?)?;
    m.add_function(wrap_pyfunction!(disk_export_media, m)?)
}
