//! Выдача файлов, допуск к медиатеке и проверка очереди после загрузки.
use crate::{
    agent_json::json_decode,
    disk_archive::archive_ids,
    media_control::{media_capabilities, media_release, media_unavailable},
    media_index::media_disposition,
    media_inventory::media_range,
    media_records::{media_archive_entries, media_archive_expire, media_archive_get},
    media_runner::media_source_status,
    media_workbench::{library_change_name, library_response, media_release_cache},
    sqlite::Obj as V,
    workbench_upload::{media_finish_upload, media_retry_folder},
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet, PyTuple};
type D<'py> = Bound<'py, PyDict>;
type L<'py> = Bound<'py, PyList>;
type Pair<'py> = (V<'py>, V<'py>);
type Triple<'py> = (V<'py>, V<'py>, V<'py>);
type Archive<'py> = (L<'py>, D<'py>, V<'py>, D<'py>);
type Continuation<'py> = (V<'py>, V<'py>, V<'py>, Option<V<'py>>);

#[pyfunction]
fn media_share_row<'py>(
    uid: i64,
    ident: &V<'py>,
    remote: &V<'py>,
    output: &V<'py>,
    local: &V<'py>,
    video: bool,
) -> PyResult<V<'py>> {
    let row = remote.call1((uid, ident))?;
    if row.is_none() {
        return local.call1((uid, ident));
    }
    if video {
        output.call((row,), Some(&obj!(ident.py(),"with_chain"=>false)))
    } else {
        output.call1((row,))
    }
}

#[pyfunction]
pub(super) fn document_pdf_layers<'py>(
    data: &V<'py>,
    scans: bool,
    worker: &V<'py>,
    pages: &V<'py>,
    threshold: usize,
) -> PyResult<V<'py>> {
    let py = data.py();
    if worker.call_method0("enabled")?.is_truthy()? {
        let operation = if scans {
            "pdf_scan_pages"
        } else {
            "pdf_layer_pages"
        };
        let files = PyList::new(py, [("source.pdf", data)])?;
        let result = PyList::empty(py);
        let convert = py.get_type::<PyTuple>();
        for page in worker.call_method1("run", (operation, files))?.try_iter()? {
            result.append(convert.call1((page?,))?)?;
        }
        return Ok(result.into_any());
    }
    let options = obj!(py,"threshold"=>threshold);
    if scans {
        options.set_item("scans", true)?;
    }
    pages.call((data,), Some(&options))
}

#[pyfunction]
fn speech_part_limit(conn: &V<'_>, local: usize, external: usize) -> PyResult<usize> {
    Ok(if conn.getattr("kind")?.eq("srvllm")? {
        local
    } else {
        external
    })
}

#[pyfunction]
pub(super) fn media_archive_request(
    media_ids: &L<'_>,
    maximum: usize,
    archives: &D<'_>,
    now: &V<'_>,
    lifetime: f64,
    error: &V<'_>,
) -> PyResult<(Vec<String>, f64)> {
    let Some(ids) = archive_ids(media_ids, maximum)? else {
        return Err(PyErr::from_value(error.call1((
            400,
            obj!(error.py(),"code"=>"invalid","message"=>"неверный список файлов"),
        ))?));
    };
    let created = now.call0()?.extract()?;
    media_archive_expire(archives, created, lifetime)?;
    Ok((ids, created))
}

#[pyfunction]
pub(super) fn media_archive_lookup<'py>(
    archives: &D<'py>,
    uid: &V<'py>,
    token: &V<'py>,
    now: f64,
    lifetime: f64,
    error: &V<'py>,
    gone: &V<'py>,
) -> PyResult<V<'py>> {
    match media_archive_get(archives, uid, token, now, lifetime)? {
        Some(held) => Ok(held),
        None => Err(PyErr::from_value(error.call1((404, gone))?)),
    }
}

#[pyfunction]
pub(super) fn media_archive_plan<'py>(
    rows: &L<'py>,
    directory: &V<'py>,
    uid: i64,
    zone_for: &V<'py>,
    now: &V<'py>,
) -> PyResult<Archive<'py>> {
    let py = rows.py();
    let (entries, assets) = media_archive_entries(rows, directory)?;
    let zone = zone_for.call1((uid,))?;
    let day = py
        .import("datetime")?
        .getattr("datetime")?
        .call_method1("fromtimestamp", (now.call0()?, &zone))?
        .call_method1("strftime", ("%Y-%m-%d",))?;
    let headers = obj!(py,"Content-Disposition"=>media_disposition(&format!("studio-{day}.zip")),"Cache-Control"=>"no-store","X-Content-Type-Options"=>"nosniff");
    Ok((entries, assets, zone, headers))
}

#[pyfunction]
pub(super) fn media_viewer_access<'py>(
    uid: i64,
    mid: &V<'py>,
    request: &V<'py>,
    sections: &V<'py>,
) -> PyResult<Pair<'py>> {
    let viewer = request.getattr("state")?.getattr("user")?.getattr("id")?;
    let visible = if viewer.eq(uid)? {
        sections.call1((uid, mid))?
    } else {
        PySet::new(mid.py(), ["chat"])?.into_any()
    };
    Ok((viewer, visible))
}

#[pyfunction]
pub(super) fn media_transfer_plan<'py>(
    request: &V<'py>,
    size: u64,
    headers: &V<'py>,
) -> PyResult<(u16, u64, u64, V<'py>)> {
    let spec = request
        .getattr("headers")?
        .call_method1("get", ("range",))?;
    let (status, start, length, fields) = media_range(request.py(), spec.extract()?, size)?;
    Ok((status, start, length, headers.bitor(fields)?))
}

#[pyfunction]
fn workbench_tool<'py>(
    default: &V<'py>,
    refresh: bool,
    enabled: &V<'py>,
    lock: &V<'py>,
    tool: &V<'py>,
    now: &V<'py>,
    options: Triple<'py>,
) -> PyResult<V<'py>> {
    if !enabled.eq("1")? {
        return Ok(default.clone());
    }
    let py = lock.py();
    lock.call_method0("__enter__")?;
    let select = || {
        tool.call_method1(
            "select",
            (
                default,
                refresh,
                now.call0()?,
                options.0,
                options.1,
                options.2,
            ),
        )
    };
    let result = select();
    lock.call_method1("__exit__", (py.None(), py.None(), py.None()))?;
    result
}

#[pyfunction]
pub(super) fn workbench_broker_socket<'py>(
    root: &V<'py>,
    is_socket: &V<'py>,
) -> PyResult<Option<V<'py>>> {
    if root.is_none() {
        return Ok(None);
    }
    let py = root.py();
    root.call_method(
        "mkdir",
        (),
        Some(&obj!(py,"mode"=>0o700,"parents"=>true,"exist_ok"=>true)),
    )?;
    let socket = root.call_method1("joinpath", ("egress.sock",))?;
    if socket.call_method0("exists")?.is_truthy()?
        && is_socket
            .call1((socket.call_method0("stat")?.getattr("st_mode")?,))?
            .is_truthy()?
    {
        socket.call_method0("unlink")?;
    }
    Ok(Some(socket))
}

#[pyfunction]
fn workbench_capabilities<'py>(
    spool: &V<'py>,
    config: &V<'py>,
    proxy: &V<'py>,
    now: &V<'py>,
) -> PyResult<D<'py>> {
    let py = spool.py();
    let path = spool.call_method0("root")?;
    let empty = PyDict::new(py);
    let worker = if path.is_truthy()? {
        spool
            .call_method1(
                "read",
                (path.call_method1("joinpath", ("worker.json",))?, empty),
            )?
            .cast_into::<PyDict>()?
    } else {
        empty
    };
    let settings = config.call0()?;
    let server = proxy.call_method0("server")?;
    let address = if server.is_truthy()? {
        proxy.call_method1("address", (server.getattr("url")?,))?
    } else {
        py.None().into_bound(py)
    };
    media_capabilities(
        &worker,
        settings.cast()?,
        !server.is_none(),
        &address,
        spool.getattr("UPLOAD_MAX")?.extract()?,
        now.call0()?.extract()?,
    )
}

#[pyfunction]
pub(super) fn workbench_change<'py>(
    body: &V<'py>,
    uid: i64,
    check: &V<'py>,
    fail: &V<'py>,
) -> PyResult<V<'py>> {
    let py = body.py();
    check.call1((uid,))?;
    match library_change_name(
        body.getattr("action")?.extract()?,
        &body.getattr("name")?,
        &body.getattr("ids")?,
    ) {
        Err(e) if e.is_instance_of::<PyValueError>(py) => {
            fail.call1(e.value(py).getattr("args")?.cast::<PyTuple>()?)?;
            Err(e)
        }
        other => other,
    }
}

#[pyfunction]
pub(super) fn workbench_file_response<'py>(
    name: &str,
    preview: bool,
    types: &D<'py>,
    fail: &V<'py>,
) -> PyResult<Option<D<'py>>> {
    let fields = library_response(name, preview, types)?;
    if fields.is_none() {
        fail.call1((415, "preview", "Предпросмотр недоступен"))?;
    }
    Ok(fields)
}

#[pyfunction]
pub(super) fn workbench_release_check<'py>(
    cache: &D<'py>,
    worker: &V<'py>,
    kind: &str,
    now: f64,
) -> PyResult<(&'static str, &'static str, Option<D<'py>>)> {
    let (tool, url) = if kind == "download" {
        (
            "yt-dlp",
            "https://api.github.com/repos/yt-dlp/yt-dlp/releases/latest",
        )
    } else {
        ("ffmpeg", "https://ffmpeg.org/download.html")
    };
    let cached = media_release_cache(
        cache,
        worker,
        tool,
        now,
        &worker.py().None().into_bound(worker.py()),
    )?;
    Ok((tool, url, cached))
}

#[pyfunction]
pub(super) fn workbench_release_reply(response: &V<'_>, tool: &str) -> PyResult<String> {
    response.call_method0("raise_for_status")?;
    let latest = if tool == "yt-dlp" {
        json_decode(&response.getattr("content")?)?.get_item("tag_name")?
    } else {
        response.getattr("text")?
    };
    media_release(latest.extract()?, tool == "ffmpeg")
}

#[pyfunction]
pub(super) fn workbench_library_access<'py>(
    request: &V<'py>,
    uid: i64,
    entries: &D<'py>,
    sources: &V<'py>,
    actions: Triple<'py>,
    fail: &V<'py>,
) -> PyResult<D<'py>> {
    let (recheck, check, usage) = actions;
    recheck.call1((request,))?;
    check.call1((uid,))?;
    let free = usage.call1((entries,))?.get_item("free")?.extract()?;
    if let Some(error) = media_source_status(entries, sources, free)? {
        fail.call1(error)?;
    }
    Ok(entries.clone())
}

#[pyfunction]
pub(super) fn workbench_check_job(
    body: &V<'_>,
    worker: &D<'_>,
    settings: &D<'_>,
    relative: &V<'_>,
    fail: &V<'_>,
) -> PyResult<bool> {
    if let Some(error) = media_unavailable(body, worker, settings)? {
        fail.call1(error)?;
    }
    let destination = body.getattr("destination")?;
    if destination.is_truthy()? {
        relative.call1((destination,))?;
    }
    let kind = body.getattr("kind")?;
    Ok(kind.eq("download")? || kind.eq("edit")?)
}

#[pyfunction]
pub(super) fn workbench_continuation<'py>(
    request: &V<'py>,
    ident: &V<'py>,
    owned: &V<'py>,
    continuation: &V<'py>,
    spool: &V<'py>,
    error: &V<'py>,
) -> PyResult<Continuation<'py>> {
    let (path, original): Pair = owned.call1((request, ident))?.extract()?;
    let folder = continuation.call1((&path,))?;
    let job = media_retry_folder(&folder, request, spool, owned, error)?;
    Ok((path, original, folder, job))
}

#[pyfunction]
pub(super) fn workbench_finish_input<'py>(
    request: &V<'py>,
    uid: i64,
    size: u64,
    paths: Triple<'py>,
    actions: Triple<'py>,
    fail: &V<'py>,
    error: &V<'py>,
) -> PyResult<()> {
    if size == 0 {
        fail.call1((422, "media_input", "Пустой файл"))?;
    }
    let (recheck, check, utime) = actions;
    recheck.call1((request,))?;
    check.call1((uid,))?;
    media_finish_upload(&paths.0, &paths.1, &paths.2, &utime, error)
}
pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(media_share_row, m)?)?;
    m.add_function(wrap_pyfunction!(document_pdf_layers, m)?)?;
    m.add_function(wrap_pyfunction!(speech_part_limit, m)?)?;
    m.add_function(wrap_pyfunction!(media_archive_request, m)?)?;
    m.add_function(wrap_pyfunction!(media_archive_lookup, m)?)?;
    m.add_function(wrap_pyfunction!(media_archive_plan, m)?)?;
    m.add_function(wrap_pyfunction!(media_viewer_access, m)?)?;
    m.add_function(wrap_pyfunction!(media_transfer_plan, m)?)?;
    m.add_function(wrap_pyfunction!(workbench_tool, m)?)?;
    m.add_function(wrap_pyfunction!(workbench_broker_socket, m)?)?;
    m.add_function(wrap_pyfunction!(workbench_capabilities, m)?)?;
    m.add_function(wrap_pyfunction!(workbench_change, m)?)?;
    m.add_function(wrap_pyfunction!(workbench_file_response, m)?)?;
    m.add_function(wrap_pyfunction!(workbench_release_check, m)?)?;
    m.add_function(wrap_pyfunction!(workbench_release_reply, m)?)?;
    m.add_function(wrap_pyfunction!(workbench_library_access, m)?)?;
    m.add_function(wrap_pyfunction!(workbench_check_job, m)?)?;
    m.add_function(wrap_pyfunction!(workbench_continuation, m)?)?;
    m.add_function(wrap_pyfunction!(workbench_finish_input, m)?)?;
    Ok(())
}
