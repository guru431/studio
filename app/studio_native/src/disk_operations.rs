//! Операции WebDAV с повторной проверкой доступа, ограничениями загрузки и выдачей ZIP.
use crate::{
    async_task::{Task, Value},
    disk_archive::{DiskArchive, disk_selection},
    disk_requests::{disk_assert_item, disk_check_status},
    disk_resources::{TransferBudget, disk_collections, disk_download_headers, disk_put_headers},
    disk_transfers::{DiskDownload, disk_issue},
    disk_wire::{disk_archive_error, disk_archive_listing, disk_archive_needed, disk_upload_slot},
    sqlite::Obj as V,
};
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList, PySet};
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
fn disk_archive_plan(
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
fn disk_stream_plan<'py>(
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
fn disk_stage(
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
fn disk_begin_upload(uploads: &Bound<'_, PySet>, uid: i64, fail: &V<'_>) -> PyResult<()> {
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
fn disk_upload_request<'py>(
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
fn disk_check_library<'py>(root: &V<'py>, fail: &V<'py>) -> PyResult<V<'py>> {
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
pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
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
