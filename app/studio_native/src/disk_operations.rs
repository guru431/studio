//! Операции WebDAV с повторной проверкой доступа, ограничениями загрузки и выдачей ZIP.
use crate::{
    async_task::{Io, Task, Value},
    disk_archive::{DiskArchive, disk_selection},
    disk_requests::{disk_assert_item, disk_check_status, disk_export_selection, disk_public_link},
    disk_resources::{TransferBudget, disk_collections, disk_download_headers, disk_put_headers},
    disk_transfers::{DiskDownload, disk_issue},
    disk_wire::{disk_archive_error, disk_archive_listing, disk_archive_needed, disk_upload_slot},
    sqlite::Obj as V,
    transfer_settings::disk_transfer_headers,
};
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::{PyOSError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList, PySet, PySlice};
type D<'py> = Bound<'py, PyDict>;
type Pair<'py> = (V<'py>, V<'py>);
type Triple<'py> = (V<'py>, V<'py>, V<'py>);

#[pyfunction]
fn disk_action_request<'py>(
    body: &V<'py>,
    status: u16,
    tree: &V<'py>,
    parts: &V<'py>,
    access: Triple<'py>,
    url: &V<'py>,
    error: &V<'py>,
) -> PyResult<Pair<'py>> {
    let (request, row, check) = access;
    let folder = body.getattr("folder")?.is_truthy()?;
    disk_assert_item(status, tree, parts, folder, error)?;
    check.call1((request, row))?;
    let method = body.getattr("action")?.call_method0("upper")?;
    Ok((
        method,
        url.call((parts,), Some(&obj!(body.py(),"folder"=>folder)))?,
    ))
}

fn archive_result<T>(result: PyResult<T>, selecting: bool, fail: &V<'_>) -> PyResult<T> {
    let py = fail.py();
    if let Err(e) = &result {
        if e.is_instance_of::<PyValueError>(py) {
            fail.call1(disk_archive_error(e.value(py), selecting)?)?;
        }
    }
    result
}

#[pyfunction]
fn disk_download_items<'py>(
    parent: Vec<String>,
    items: &Bound<'py, PyList>,
    path_max: usize,
    fail: &V<'py>,
) -> PyResult<(Bound<'py, PyList>, bool)> {
    let selected = archive_result(disk_selection(parent, items, path_max), true, fail)?;
    let archive = disk_archive_needed(&selected)?;
    Ok((selected, archive))
}

#[pyfunction]
fn disk_next_folder<'py>(plan: &V<'py>, children: &V<'py>, fail: &V<'py>) -> PyResult<V<'py>> {
    archive_result(plan.call_method1("next_folder", (children,)), false, fail)
}

#[pyfunction]
pub(super) fn disk_archive_plan(
    access: (Value, Value, Value),
    parent: Value,
    items: Py<PyList>,
    limits: (usize, usize, u64, usize),
    listing: Value,
    fail: Value,
) -> Task {
    let (request, row, auth) = access;
    Task::new(move |io| async move {
        let empty = Python::attach(|py| PyList::empty(py).unbind());
        let children = if Python::attach(|py| disk_archive_listing(items.bind(py)))? {
            Some(
                io.wait(|py| listing.bind(py).call1((&request, &row, &auth, &parent)))
                    .await?,
            )
        } else {
            None
        };
        let mut plan = Python::attach(|py| {
            let root = match children {
                Some(response) => response.bind(py).get_item("items")?.cast_into::<PyList>()?,
                None => empty.bind(py).clone(),
            };
            DiskArchive::new(
                items.bind(py),
                &root,
                parent.bind(py).len()?,
                limits.0,
                limits.1,
                limits.2,
                limits.3,
            )
        })?;
        let mut listed = empty;
        while let Some(path) = Python::attach(|py| {
            archive_result(plan.next_folder(listed.bind(py)), false, fail.bind(py))
                .map(|parts| parts.map(Bound::unbind))
        })? {
            let children = io
                .wait(|py| listing.bind(py).call1((&request, &row, &auth, path)))
                .await?;
            listed = Python::attach(|py| -> PyResult<_> {
                Ok(children
                    .bind(py)
                    .get_item("items")?
                    .cast_into::<PyList>()?
                    .unbind())
            })?;
        }
        Ok(Python::attach(|py| plan.plan(py).into_any().unbind()))
    })
}

#[pyfunction]
fn disk_store_download<'py>(
    downloads: &D<'py>,
    uid: i64,
    row: &V<'py>,
    items: &V<'py>,
    now: f64,
    actions: Triple<'py>,
    limits: (f64, usize),
) -> PyResult<D<'py>> {
    let (issue, token_urlsafe, connection) = actions;
    let token = token_urlsafe.call1((18,))?;
    let account = row.get_item("id")?;
    let stamp = connection.call1((row.get_item("secret_enc")?,))?;
    let held = issue.call1((now, uid, account, stamp, items))?;
    disk_issue(
        downloads,
        token.extract()?,
        held.cast::<DiskDownload>()?,
        limits.0,
        limits.1,
    )?;
    Ok(obj!(downloads.py(),"id"=>token))
}

#[pyfunction]
pub(super) fn disk_stream_plan<'py>(
    held: &V<'py>,
    row: &V<'py>,
    request: &V<'py>,
    auth: &V<'py>,
    now: &V<'py>,
    streams: Pair<'py>,
) -> PyResult<(V<'py>, (&'static str, D<'py>))> {
    let items = held.getattr("items")?;
    let credentials = auth.call1((row,))?;
    let (single, name): (bool, String) = held.call_method1("begin", (now.call0()?,))?.extract()?;
    let (stream, source) = if single {
        (streams.0, items.get_item(0)?.get_item(0)?)
    } else {
        (streams.1, items)
    };
    let content = stream.call1((request, row, credentials, source))?;
    Ok((content, disk_download_headers(held.py(), &name, single)?))
}

#[pyfunction]
fn disk_folder_created<'py>(
    status: Option<u16>,
    report: bool,
    response: &V<'py>,
    error: &V<'py>,
) -> PyResult<V<'py>> {
    let py = response.py();
    if let Some(code) = status {
        disk_check_status(code, vec![201], error)?;
    }
    if report {
        return Ok(obj!(py,"created"=>status.is_some()).into_any());
    }
    response.call((), Some(&obj!(py,"status_code"=>204)))
}

#[pyfunction]
fn disk_move_folder<'py>(
    status: u16,
    tree: &V<'py>,
    parts: &V<'py>,
    target: &V<'py>,
    access: Triple<'py>,
    url: &V<'py>,
    error: &V<'py>,
) -> PyResult<Option<(V<'py>, D<'py>)>> {
    let py = tree.py();
    let (request, row, check) = access;
    disk_check_status(status, vec![207], error)?;
    if !disk_collections(tree)?.contains(parts)? {
        return Err(PyErr::from_value(error.call1((
            404,
            obj!(py,"code"=>"yandex_disk_missing","message"=>"Папка на Яндекс Диске не найдена"),
        ))?));
    }
    if parts.eq(target)? {
        return Ok(None);
    }
    check.call1((request, row))?;
    let opts = obj!(py,"folder"=>true);
    let path = url.call((parts,), Some(&opts))?;
    let destination = url.call((target,), Some(&opts))?;
    Ok(Some((
        path,
        obj!(py,"Destination"=>destination,"Overwrite"=>"F"),
    )))
}

#[pyfunction]
fn disk_stage_chunk(
    mut budget: PyRefMut<'_, TransferBudget>,
    chunk: &V<'_>,
    directory: &V<'_>,
    usage: &V<'_>,
    fail: &V<'_>,
) -> PyResult<bool> {
    stage_chunk(&mut budget, chunk, directory, usage, fail)
}

fn stage_chunk(
    budget: &mut TransferBudget,
    chunk: &V<'_>,
    directory: &V<'_>,
    usage: &V<'_>,
    fail: &V<'_>,
) -> PyResult<bool> {
    if !budget.accept(chunk)? {
        fail.call1((
            413,
            "yandex_disk_size",
            "Файл слишком большой для загрузки на Яндекс Диск",
        ))?;
    }
    let nonempty = chunk.is_truthy()?;
    if nonempty && !budget.fits(usage.call1((directory,))?.getattr("free")?.extract()?) {
        fail.call1((
            507,
            "yandex_disk_storage",
            "На сервере Studio недостаточно места для загрузки",
        ))?;
    }
    Ok(nonempty)
}

#[pyfunction]
pub(super) fn disk_stage(
    input: Value,
    output: Value,
    limits: (i128, i128),
    directory: Value,
    usage: Value,
    fail: Value,
) -> Task {
    let mut budget = TransferBudget::new(limits.0, limits.1);
    Task::new(move |io| async move {
        while let Some(chunk) = io.next(&input).await? {
            let write = Python::attach(|py| {
                stage_chunk(
                    &mut budget,
                    chunk.bind(py),
                    directory.bind(py),
                    usage.bind(py),
                    fail.bind(py),
                )
            })?;
            if write {
                io.wait(|py| {
                    py.import("asyncio")?
                        .call_method1("to_thread", (output.getattr(py, "write")?, chunk))
                })
                .await?;
            }
        }
        Python::attach(|py| {
            output.call_method1(py, "seek", (0,))?;
            budget.size.into_py_any(py)
        })
    })
}

#[pyfunction]
fn disk_stream_chunk(
    request: &V<'_>,
    progress: &V<'_>,
    size: usize,
    live: &V<'_>,
    fail: &V<'_>,
) -> PyResult<()> {
    let state = request.getattr("state")?;
    let uid = state.getattr("user")?.getattr("id")?;
    let sections = PySet::new(request.py(), ["media"])?;
    if !live
        .call1((state.getattr("digest")?, uid, sections))?
        .is_truthy()?
    {
        fail.call1((423, "locked", "Раздел заблокирован"))?;
    }
    if !progress.is_none() {
        progress.set_item(0, progress.get_item(0)?.add(size)?)?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn disk_begin_upload(
    uploads: &Bound<'_, PySet>,
    uid: i64,
    fail: &V<'_>,
) -> PyResult<()> {
    if !disk_upload_slot(uploads, uid)? {
        fail.call1((
            429,
            "yandex_disk_busy",
            "Дождитесь завершения текущей выгрузки на Яндекс Диск",
        ))?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn disk_upload_request<'py>(
    request: &V<'py>,
    stream: &V<'py>,
    progress: &V<'py>,
    size: u64,
    parts: &V<'py>,
    actions: Pair<'py>,
) -> PyResult<(V<'py>, V<'py>, D<'py>)> {
    let py = request.py();
    let path = actions.0.call1((parts,))?;
    let content = if size == 0 {
        PyBytes::new(py, b"").into_any()
    } else {
        actions.1.call1((stream, request, progress))?
    };
    Ok((path, content, disk_put_headers(py, size)?))
}

#[pyfunction]
pub(super) fn disk_check_library<'py>(root: &V<'py>, fail: &V<'py>) -> PyResult<V<'py>> {
    let folder = root.call0()?;
    if folder.is_none() {
        fail.call1((
            503,
            "media_worker",
            "Обработчик медиа на сервере недоступен",
        ))?;
    }
    Ok(folder)
}
#[pyfunction]
fn disk_upload_chunks(stream: Value, request: Value, progress: Value) -> Task {
    Task::new(move |io| async move {
        loop {
            let data = io
                .wait(|py| {
                    py.import("async_file")?.call_method1(
                        "file_io",
                        (
                            stream.getattr(py, "read")?,
                            py.import("yandex_disk")?.getattr("CHUNK")?,
                        ),
                    )
                })
                .await?;
            let size = Python::attach(|py| data.bind(py).len())?;
            if size == 0 {
                return Ok(Python::attach(|py| py.None()));
            }
            Python::attach(|py| {
                disk_stream_chunk(
                    request.bind(py),
                    progress.bind(py),
                    size,
                    &py.import("lock_policy")?.getattr("stream_live")?,
                    &py.import("yandex_disk")?.getattr("fail")?,
                )
            })?;
            io.emit(data).await?;
        }
    })
}

struct Connection {
    request: Value,
    row: Value,
    auth: Value,
}

impl Connection {
    fn select(py: Python<'_>, request: Value) -> PyResult<Self> {
        let (row, auth) = py
            .import("yandex_disk")?
            .call_method1("selected_connection", (&request,))?
            .extract()?;
        Ok(Self { request, row, auth })
    }

    fn check(&self, py: Python<'_>) -> PyResult<()> {
        py.import("yandex_disk")?
            .call_method1("check_connection", (&self.request, &self.row))
            .map(drop)
    }

    fn access<'py>(&self, py: Python<'py>) -> PyResult<Triple<'py>> {
        Ok((
            self.request.bind(py).clone(),
            self.row.bind(py).clone(),
            py.import("yandex_disk")?.getattr("check_connection")?,
        ))
    }

    async fn properties(&self, io: &Io, parts: &Value, folder: bool) -> PyResult<(u16, Value)> {
        let reply = io
            .wait(|py| {
                py.import("yandex_disk")?.call_method(
                    "properties",
                    (&self.auth, parts),
                    Some(&obj!(py,"folder"=>folder)),
                )
            })
            .await?;
        Python::attach(|py| reply.extract(py))
    }

    async fn submit(
        &self,
        io: &Io,
        method: &str,
        path: Value,
        headers: Value,
        expected: Vec<u16>,
    ) -> PyResult<Value> {
        let response = io
            .wait(|py| {
                py.import("yandex_disk")?.call_method(
                    "dav",
                    (&self.auth, method, path),
                    Some(&obj!(py,"headers"=>headers)),
                )
            })
            .await?;
        Python::attach(|py| {
            let status = response.bind(py).get_item(0)?.extract()?;
            disk_check_status(
                status,
                expected,
                &py.import("yandex_disk")?.getattr("HTTPException")?,
            )?;
            Ok(py.None())
        })
    }
}

fn existing_path(py: Python<'_>, body: &Value) -> PyResult<Value> {
    py.import("yandex_disk")?
        .call_method(
            "path_parts",
            (body.getattr(py, "path")?,),
            Some(&obj!(py,"empty"=>false)),
        )
        .map(Bound::unbind)
}

#[pyfunction]
pub(super) fn disk_do_action(request: Value, body: Value) -> Task {
    Task::new(move |io| async move {
        let (conn, parts, folder, headers) = Python::attach(|py| -> PyResult<_> {
            let app = py.import("yandex_disk")?;
            let parts = existing_path(py, &body)?;
            let conn = Connection::select(py, request)?;
            let headers = disk_transfer_headers(
                body.bind(py),
                parts.bind(py),
                &app.getattr("path_parts")?,
                &app.getattr("child_path")?,
                &app.getattr("fail")?,
            )?;
            Ok((
                conn,
                parts,
                body.getattr(py, "folder")?.extract(py)?,
                headers.unbind(),
            ))
        })?;
        let (status, tree) = conn.properties(&io, &parts, folder).await?;
        let (method, path) = Python::attach(|py| -> PyResult<(String, Value)> {
            let app = py.import("yandex_disk")?;
            let (method, path) = disk_action_request(
                body.bind(py),
                status,
                tree.bind(py),
                parts.bind(py),
                conn.access(py)?,
                &app.getattr("url_path")?,
                &app.getattr("HTTPException")?,
            )?;
            Ok((method.extract()?, path.unbind()))
        })?;
        conn.submit(&io, &method, path, headers, vec![200, 201, 204])
            .await
    })
}

#[pyfunction]
pub(super) fn disk_add_folder(request: Value, body: Value) -> Task {
    Task::new(move |io| async move {
        let (parts, conn) = Python::attach(|py| -> PyResult<_> {
            let app = py.import("yandex_disk")?;
            let parent = app.call_method1("path_parts", (body.getattr(py, "path")?,))?;
            let parts = app.call_method1("child_path", (parent, body.getattr(py, "name")?))?;
            Ok((parts.unbind(), Connection::select(py, request)?))
        })?;
        let reply = io
            .wait(|py| {
                let app = py.import("yandex_disk")?;
                let path =
                    app.call_method("url_path", (&parts,), Some(&obj!(py,"folder"=>true)))?;
                app.call_method1("dav", (&conn.auth, "MKCOL", path))
            })
            .await?;
        let code = Python::attach(|py| reply.bind(py).get_item(0)?.extract::<u16>())?;
        let mut status = Some(code);
        if matches!(code, 405 | 409 | 412)
            && Python::attach(|py| body.bind(py).getattr("existing")?.is_truthy())?
        {
            Python::attach(|py| conn.check(py))?;
            let (found, tree) = conn.properties(&io, &parts, true).await?;
            if found == 207
                && Python::attach(|py| disk_collections(tree.bind(py))?.contains(&parts))?
            {
                status = None;
            }
        }
        Python::attach(|py| {
            let app = py.import("yandex_disk")?;
            disk_folder_created(
                status,
                body.getattr(py, "report")?.extract(py)?,
                &app.getattr("Response")?,
                &app.getattr("HTTPException")?,
            )
            .map(Bound::unbind)
        })
    })
}

#[pyfunction]
pub(super) fn disk_rename_folder(request: Value, body: Value) -> Task {
    Task::new(move |io| async move {
        let (parts, target, conn) = Python::attach(|py| -> PyResult<_> {
            let parts = existing_path(py, &body)?;
            let parent = parts.bind(py).get_item(PySlice::new(py, 0, -1, 1))?;
            let target = py
                .import("yandex_disk")?
                .call_method1("child_path", (parent, body.getattr(py, "name")?))?;
            Ok((parts, target.unbind(), Connection::select(py, request)?))
        })?;
        let (status, tree) = conn.properties(&io, &parts, true).await?;
        let movement = Python::attach(|py| {
            let app = py.import("yandex_disk")?;
            disk_move_folder(
                status,
                tree.bind(py),
                parts.bind(py),
                target.bind(py),
                conn.access(py)?,
                &app.getattr("url_path")?,
                &app.getattr("HTTPException")?,
            )
            .map(|pair| pair.map(|(path, headers)| (path.unbind(), headers.into_any().unbind())))
        })?;
        if let Some((path, headers)) = movement {
            conn.submit(&io, "MOVE", path, headers, vec![201, 204])
                .await
        } else {
            Ok(Python::attach(|py| py.None()))
        }
    })
}

#[pyfunction]
pub(super) fn disk_publish_item(request: Value, body: Value) -> Task {
    Task::new(move |io| async move {
        let (parts, conn) = Python::attach(|py| -> PyResult<_> {
            Ok((existing_path(py, &body)?, Connection::select(py, request)?))
        })?;
        let reply = io
            .wait(|py| {
                let app = py.import("yandex_disk")?;
                let path = app.call_method(
                    "url_path",
                    (&parts,),
                    Some(&obj!(py,"folder"=>body.getattr(py,"folder")?)),
                )?;
                let headers = obj!(py,"Content-Type"=>"application/xml");
                app.call_method(
                    "dav",
                    (&conn.auth, "PROPPATCH", path),
                    Some(
                        &obj!(py,"xml"=>true,"content"=>app.getattr("PUBLISH")?,"headers"=>headers),
                    ),
                )
            })
            .await?;
        Python::attach(|py| {
            let app = py.import("yandex_disk")?;
            conn.check(py)?;
            let (status, tree): (u16, V<'_>) = reply.into_bound(py).extract()?;
            Ok(disk_public_link(
                status,
                &tree,
                parts.bind(py),
                app.getattr("PUBLIC_URL")?.extract()?,
                &app.getattr("PUBLIC_HOSTS")?,
                &app.getattr("HTTPException")?,
            )?
            .into_any()
            .unbind())
        })
    })
}

#[pyfunction]
pub(super) fn disk_list_media(request: Value, body: Value) -> Task {
    Task::new(move |io| async move {
        let conn = Python::attach(|py| Connection::select(py, request))?;
        let entries = io
            .wait(|py| {
                let app = py.import("yandex_disk")?;
                let root = disk_check_library(
                    &app.getattr("media_spool")?.getattr("root")?,
                    &app.getattr("fail")?,
                )?;
                let uid = app.call_method1("member", (&conn.request,))?;
                py.import("asyncio")?.call_method1(
                    "to_thread",
                    (app.getattr("media_library")?.getattr("read")?, root, uid),
                )
            })
            .await?;
        Python::attach(|py| {
            let app = py.import("yandex_disk")?;
            let items = disk_export_selection(
                entries.bind(py),
                &body.bind(py).getattr("ids")?,
                &app.getattr("media_library")?,
                &app.getattr("HTTPException")?,
            )?;
            conn.check(py)?;
            Ok(obj!(py,"items"=>items).into_any().unbind())
        })
    })
}

#[pyfunction]
pub(super) fn disk_issue_download(request: Value, body: Value) -> Task {
    Task::new(move |io| async move {
        let (conn, parent, mut items, archive) = Python::attach(|py| -> PyResult<_> {
            let app = py.import("yandex_disk")?;
            let conn = Connection::select(py, request)?;
            let parent = app.call_method1("path_parts", (body.getattr(py, "path")?,))?;
            let (items, archive) = disk_download_items(
                parent.extract()?,
                body.bind(py).getattr("items")?.cast()?,
                app.getattr("PATH_MAX")?.extract()?,
                &app.getattr("fail")?,
            )?;
            Ok((conn, parent.unbind(), items.into_any().unbind(), archive))
        })?;
        if archive {
            items = io
                .wait(|py| {
                    py.import("yandex_disk")?.call_method1(
                        "_timed_archive_plan",
                        (&conn.request, &conn.row, &conn.auth, parent, items),
                    )
                })
                .await?;
            Python::attach(|py| conn.check(py))?;
        }
        Python::attach(|py| {
            let a = py.import("yandex_disk")?;
            let media = a.getattr("media")?;
            let actions = (
                a.getattr("Download")?,
                a.getattr("secrets")?.getattr("token_urlsafe")?,
                a.getattr("connection_id")?,
            );
            let limits = (
                media.getattr("ARCHIVE_TTL_SEC")?.extract()?,
                media.getattr("ARCHIVE_KEEP")?.extract()?,
            );
            Ok(disk_store_download(
                a.getattr("DOWNLOADS")?.cast()?,
                a.call_method1("member", (&conn.request,))?.extract()?,
                conn.row.bind(py),
                items.bind(py),
                py.import("clock")?.call_method0("NOW")?.extract()?,
                actions,
                limits,
            )?
            .into_any()
            .unbind())
        })
    })
}

#[pyfunction]
fn disk_complete_upload(
    connection: (Value, Value, Value),
    parts: Value,
    length: Option<u64>,
    stream: Value,
) -> Task {
    Task::new(move |io| async move {
        let (request, row, auth) = connection;
        let size = io
            .wait(|py| {
                py.import("yandex_disk")?
                    .call_method1("stage", (&request, &stream))
            })
            .await?;
        io.wait(|py| {
            let app = py.import("yandex_disk")?;
            if let Some(expected) = length {
                if size.bind(py).ne(expected)? {
                    app.call_method1(
                        "fail",
                        (422, "yandex_disk_input", "Проверьте данные Яндекс Диска"),
                    )?;
                }
            }
            app.call_method1("check_destination", (&request, &row, &auth, &parts))
        })
        .await?;
        io.wait(|py| {
            py.import("yandex_disk")?
                .call_method1("put_stream", (request, row, auth, parts, stream, size))
        })
        .await
    })
}

#[pyfunction]
fn disk_receive_upload(request: Value) -> Task {
    Task::new(move |io| async move {
        let (conn, uid, parts, length, stack) = Python::attach(|py| -> PyResult<_> {
            let app = py.import("yandex_disk")?;
            let conn = Connection::select(py, request)?;
            let request = conn.request.bind(py);
            let uid = request
                .getattr("state")?
                .getattr("user")?
                .getattr("id")?
                .unbind();
            let (parts, length) = crate::transfer_settings::disk_upload_fields(
                &request.getattr("headers")?,
                app.getattr("PATH_MAX")?.extract()?,
                app.getattr("UPLOAD_MAX")?.extract()?,
                &app.getattr("fail")?,
            )?
            .extract()?;
            let stack = py.import("contextlib")?.call_method0("ExitStack")?;
            Ok((conn, uid, parts, length, stack.unbind()))
        })?;
        let result = io
            .wait(|py| {
                let app = py.import("yandex_disk")?;
                let directory = py.import("state")?.getattr("CFG")?.getattr("tmp_dir")?;
                directory.call_method(
                    "mkdir",
                    (),
                    Some(&obj!(py,"mode"=>0o700,"exist_ok"=>true)),
                )?;
                let stack = stack.bind(py);
                stack.call_method1("enter_context", (app.call_method1("upload_slot", (uid,))?,))?;
                let file = app.getattr("tempfile")?.call_method(
                    "TemporaryFile",
                    (),
                    Some(&obj!(py,"dir"=>directory)),
                )?;
                let stream = stack.call_method1("enter_context", (file,))?;
                let upload = disk_complete_upload(
                    (conn.request, conn.row, conn.auth),
                    parts,
                    length,
                    stream.unbind(),
                );
                py.import("studio_native")?
                    .call_method1("execute", (upload,))
            })
            .await;
        Python::attach(|py| {
            let completed = stack.call_method0(py, "close").and(result);
            match completed {
                Err(e) if e.is_instance_of::<PyOSError>(py) => py
                    .import("yandex_disk")?
                    .call_method1(
                        "fail",
                        (
                            507,
                            "yandex_disk_storage",
                            "На сервере Studio недостаточно места для загрузки",
                        ),
                    )
                    .map(Bound::unbind),
                other => other,
            }
        })
    })
}

#[pyfunction]
fn disk_check_destination(request: Value, row: Value, auth: Value, parts: Value) -> Task {
    Task::new(move |io| async move {
        let result = io
            .wait(|py| {
                let app = py.import("yandex_disk")?;
                app.call_method1("check_connection", (request, row))?;
                app.call_method1("properties", (auth, parts))
            })
            .await?;
        Python::attach(|py| {
            let status = result.bind(py).get_item(0)?.extract::<u16>()?;
            let error = py.import("yandex_disk")?.getattr("HTTPException")?;
            disk_check_status(if status == 207 { 412 } else { status }, vec![404], &error)?;
            Ok(py.None())
        })
    })
}

#[pyfunction]
fn disk_verify_root(auth: Value) -> Task {
    Task::new(move |io| async move {
        let result = io
            .wait(|py| {
                let options = obj!(py, "folder"=>true);
                py.import("yandex_disk")?.call_method(
                    "properties",
                    (auth, pyo3::types::PyTuple::empty(py)),
                    Some(&options),
                )
            })
            .await?;
        Python::attach(|py| {
            let answer = result.bind(py);
            let status = answer.get_item(0)?.extract()?;
            if let Some(issue) =
                crate::disk_resources::disk_root_error(status, &answer.get_item(1)?)?
            {
                py.import("yandex_disk")?.call_method1("fail", issue)?;
            }
            Ok(py.None())
        })
    })
}

#[pyfunction]
fn disk_check_account(request: Value, id: Value) -> Task {
    Task::new(move |io| async move {
        let row = Python::attach(|py| {
            let app = py.import("yandex_disk")?;
            let owner = app.call_method1("member", (&request,))?;
            app.call_method1("require_account", (owner, id))
                .map(Bound::unbind)
        })?;
        io.wait(|py| {
            let app = py.import("yandex_disk")?;
            app.call_method1("verify_root", (app.call_method1("account_auth", (&row,))?,))
        })
        .await?;
        Python::attach(|py| {
            py.import("yandex_disk")?
                .call_method1("check_connection", (request, row))
                .map(Bound::unbind)
        })
    })
}

#[pyfunction]
fn disk_read_folder(request: Value, connection: Option<(Value, Value, Value)>) -> Task {
    Task::new(move |io| async move {
        let (conn, parent) = if let Some((row, auth, parent)) = connection {
            (Connection { request, row, auth }, parent)
        } else {
            let body = io
                .wait(|py| {
                    let app = py.import("yandex_disk")?;
                    app.call_method1("read_model", (&request, app.getattr("Folder")?))
                })
                .await?;
            Python::attach(|py| -> PyResult<_> {
                let parts = py
                    .import("yandex_disk")?
                    .call_method1("path_parts", (body.getattr(py, "path")?,))?;
                Ok((Connection::select(py, request)?, parts.unbind()))
            })?
        };
        let result = io
            .wait(|py| {
                let options = obj!(py,"depth"=>1,"folder"=>true);
                py.import("yandex_disk")?.call_method(
                    "properties",
                    (&conn.auth, &parent),
                    Some(&options),
                )
            })
            .await?;
        Python::attach(|py| {
            conn.check(py)?;
            let answer = result.bind(py);
            let status = answer.get_item(0)?.extract()?;
            let error = py.import("yandex_disk")?.getattr("HTTPException")?;
            let folder = crate::disk_requests::disk_listing(
                status,
                &answer.get_item(1)?,
                parent.bind(py),
                &error,
            )?;
            Ok(folder.into_any().unbind())
        })
    })
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(disk_receive_upload, m)?)?;
    m.add_function(wrap_pyfunction!(disk_check_destination, m)?)?;
    m.add_function(wrap_pyfunction!(disk_verify_root, m)?)?;
    m.add_function(wrap_pyfunction!(disk_check_account, m)?)?;
    m.add_function(wrap_pyfunction!(disk_read_folder, m)?)?;
    m.add_function(wrap_pyfunction!(disk_do_action, m)?)?;
    m.add_function(wrap_pyfunction!(disk_add_folder, m)?)?;
    m.add_function(wrap_pyfunction!(disk_rename_folder, m)?)?;
    m.add_function(wrap_pyfunction!(disk_publish_item, m)?)?;
    m.add_function(wrap_pyfunction!(disk_list_media, m)?)?;
    m.add_function(wrap_pyfunction!(disk_issue_download, m)?)?;
    m.add_function(wrap_pyfunction!(disk_complete_upload, m)?)?;
    m.add_function(wrap_pyfunction!(disk_upload_chunks, m)?)?;
    m.add_function(wrap_pyfunction!(disk_stage, m)?)?;
    m.add_function(wrap_pyfunction!(disk_archive_plan, m)?)?;
    m.add_function(wrap_pyfunction!(disk_action_request, m)?)?;
    m.add_function(wrap_pyfunction!(disk_download_items, m)?)?;
    m.add_function(wrap_pyfunction!(disk_next_folder, m)?)?;
    m.add_function(wrap_pyfunction!(disk_store_download, m)?)?;
    m.add_function(wrap_pyfunction!(disk_stream_plan, m)?)?;
    m.add_function(wrap_pyfunction!(disk_folder_created, m)?)?;
    m.add_function(wrap_pyfunction!(disk_move_folder, m)?)?;
    m.add_function(wrap_pyfunction!(disk_stage_chunk, m)?)?;
    m.add_function(wrap_pyfunction!(disk_stream_chunk, m)?)?;
    m.add_function(wrap_pyfunction!(disk_begin_upload, m)?)?;
    m.add_function(wrap_pyfunction!(disk_upload_request, m)?)?;
    m.add_function(wrap_pyfunction!(disk_check_library, m)?)?;
    Ok(())
}
