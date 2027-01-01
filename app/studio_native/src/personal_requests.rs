//! Точки проверки прав на файлы MCP, загрузки и выдача проверенных снимков по ссылке.
use crate::{
    download_tickets::{mcp_stream_headers, personal_preview_lookup, personal_upload_headers},
    link_delivery::{file_link_slot, file_source_valid},
    media_ledger::file_link_find,
    personal_delivery::{personal_link_target, personal_redeem_ticket, personal_take_snapshot},
    personal_files::{personal_entry, personal_range},
    sqlite::Obj as V,
};
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::{PyOSError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet, PyString};
type D<'py> = Bound<'py, PyDict>;
type Pair<'py> = (V<'py>, V<'py>);
type Triple<'py> = (V<'py>, V<'py>, V<'py>);
type Four<'py> = (V<'py>, V<'py>, V<'py>, V<'py>);

fn refuse<T>(error: &V<'_>, message: &str, code: &str, status: u16) -> PyResult<T> {
    Err(PyErr::from_value(error.call1((message, code, status))?))
}

#[pyfunction]
pub(super) fn personal_post_reply<'py>(
    code: u16,
    reply: &V<'py>,
    failed: &V<'py>,
) -> PyResult<V<'py>> {
    if code != 200 {
        return Err(PyErr::from_value(failed.call1((code, reply))?));
    }
    if reply.is_instance_of::<PyDict>() || reply.is_instance_of::<PyList>() {
        Ok(reply.clone())
    } else {
        Ok(PyDict::new(reply.py()).into_any())
    }
}

#[pyfunction]
pub(super) fn personal_lookup_entry<'py>(
    reply: &V<'py>,
    name: &V<'py>,
    maximum: usize,
    missing: &V<'py>,
) -> PyResult<D<'py>> {
    match personal_entry(reply, name, maximum)? {
        Some(entry) => Ok(entry),
        None => Err(PyErr::from_value(
            missing.call1(("Файла нет на сервере MCP",))?,
        )),
    }
}

#[pyfunction]
pub(super) fn personal_get_ticket<'py>(
    session: &V<'py>,
    path: &V<'py>,
    preview: bool,
    kind_of: &V<'py>,
    ticket: &V<'py>,
    refused: &V<'py>,
) -> PyResult<D<'py>> {
    let py = session.py();
    if !preview {
        return Ok(obj!(py,"url"=>ticket.call1((session,"file",path))?));
    }
    let kind = kind_of.call1((path,))?;
    if !kind.is_truthy()? {
        return refuse(
            refused,
            "Для этого формата нет предпросмотра",
            "invalid",
            422,
        );
    }
    Ok(obj!(py,"url"=>ticket.call1((session,"preview",path))?,"kind"=>kind))
}

#[pyfunction]
pub(super) fn personal_ticket_session<'py>(
    uid: &V<'py>,
    sid: &V<'py>,
    encoded: &V<'py>,
    limits: (usize, V<'py>),
    checks: Four<'py>,
    session: &V<'py>,
    failures: Pair<'py>,
) -> PyResult<Triple<'py>> {
    let py = uid.py();
    let (item, kind, value) = match personal_redeem_ticket(uid, sid, encoded, limits, checks) {
        Err(e) if e.value(py).is_instance(&failures.0)? => {
            return Err(PyErr::from_value(failures.1.call0()?));
        }
        other => other?,
    };
    Ok((
        session.call((item,), Some(&obj!(py,"uid"=>uid)))?,
        kind,
        value,
    ))
}

#[pyfunction]
pub(super) fn personal_stream_response<'py>(
    reply: &V<'py>,
    name: &V<'py>,
    inline: &V<'py>,
    missing: &V<'py>,
    refuse: &V<'py>,
    disposition: &V<'py>,
) -> PyResult<Option<D<'py>>> {
    let status = reply.getattr("status_code")?.extract()?;
    let outgoing = mcp_stream_headers(status, &reply.getattr("headers")?, None)?;
    if status == 416 {
        return Ok(outgoing);
    }
    if status == 404 {
        return Err(PyErr::from_value(missing.call0()?));
    }
    let Some(fields) = outgoing else {
        return Err(PyErr::from_value(refuse.call1(("Файл MCP недоступен",))?));
    };
    if inline.is_none() {
        fields.set_item("Content-Disposition", disposition.call1((name,))?)?;
    }
    Ok(Some(fields))
}

#[pyfunction]
pub(super) fn personal_local_entries<'py>(
    uid: i64,
    path: &V<'py>,
    after: &V<'py>,
    section: &V<'py>,
    order: Pair<'py>,
    actions: Triple<'py>,
) -> PyResult<V<'py>> {
    let (valid, entries, missing) = actions;
    if path.is_truthy()?
        || (after.is_truthy()? && !valid.call_method1("fullmatch", (after,))?.is_truthy()?)
    {
        return Err(PyErr::from_value(missing.call0()?));
    }
    entries.call(
        (uid, after, section),
        Some(&obj!(path.py(),"sort"=>order.0,"direction"=>order.1)),
    )
}

#[pyfunction]
pub(super) fn personal_preview_item<'py>(
    uid: i64,
    mid: &V<'py>,
    valid: &V<'py>,
    files: &V<'py>,
    missing: &V<'py>,
) -> PyResult<V<'py>> {
    if valid.call_method1("fullmatch", (mid,))?.is_truthy()? {
        let rows = files.call((uid,), Some(&obj!(mid.py(),"mid"=>mid,"limit"=>1)))?;
        if rows.is_truthy()? {
            return rows.get_item(0)?.get_item("download_name");
        }
    }
    Err(PyErr::from_value(missing.call0()?))
}

#[pyfunction]
fn personal_preview_options<'py>(
    name: &V<'py>,
    kind: &V<'py>,
    preview: &V<'py>,
    limits: Pair<'py>,
    missing: &V<'py>,
) -> PyResult<(V<'py>, bool, V<'py>)> {
    let kind = if kind.is_truthy()? {
        kind.clone()
    } else {
        preview.call1((name,))?
    };
    let web = match kind.extract::<&str>().ok() {
        Some("html" | "svg") => true,
        Some("pdf" | "text" | "office") => false,
        _ => return Err(PyErr::from_value(missing.call0()?)),
    };
    Ok((kind, web, if web { limits.0 } else { limits.1 }))
}

#[pyfunction]
pub(super) fn personal_preview_plan<'py>(
    key: &V<'py>,
    name: &V<'py>,
    selected: Pair<'py>,
    limits: Triple<'py>,
    cache: &D<'py>,
    handlers: Triple<'py>,
) -> PyResult<V<'py>> {
    let py = key.py();
    let (kind, page) = selected;
    let (web_max, plain_max, office_max) = limits;
    let (preview, missing, now) = handlers;
    let (kind, web, limit) =
        personal_preview_options(name, &kind, &preview, (web_max, plain_max), &missing)?;
    let office = kind.eq("office")?;
    let page = if office && !page.is_truthy()? {
        1.into_bound_py_any(py)?
    } else if office || kind.eq("pdf")? {
        page
    } else {
        py.None().into_bound(py)
    };
    let cached = if office {
        personal_preview_lookup(cache, key, now.call0()?.extract()?)?
    } else {
        None
    };
    let suffix = if office && cached.is_none() {
        let value = name
            .extract::<&str>()?
            .rsplit('.')
            .next()
            .unwrap_or_default();
        Some(format!(".{}", value.to_lowercase()))
    } else {
        None
    };
    (
        kind,
        web,
        page,
        if office { office_max } else { limit },
        cached,
        suffix,
    )
        .into_bound_py_any(py)
}

#[pyfunction]
pub(super) fn personal_utf8_preview(content: &[u8], refused: &V<'_>) -> PyResult<String> {
    let data = content.strip_prefix(b"\xef\xbb\xbf").unwrap_or(content);
    match std::str::from_utf8(data) {
        Ok(s) => Ok(s.to_owned()),
        Err(_) => refuse(
            refused,
            "Не удалось открыть предпросмотр файла",
            "invalid",
            422,
        ),
    }
}

#[pyfunction]
pub(super) fn personal_request_range(
    header: &str,
    maximum: u64,
    refused: &V<'_>,
) -> PyResult<(u64, u64)> {
    let py = refused.py();
    match personal_range(py, header, maximum) {
        Err(e) if e.is_instance_of::<PyValueError>(py) => {
            match e.value(py).str()?.to_string().as_str() {
                "limit" => refuse(refused, "Кусок больше предела", "too_big", 413),
                "range" => refuse(refused, "Неверный Content-Range", "invalid", 422),
                _ => refuse(
                    refused,
                    "Нужен Content-Range: bytes a-b/total",
                    "invalid",
                    422,
                ),
            }
        }
        other => other,
    }
}

#[pyfunction]
pub(super) fn personal_chunk_request<'py>(
    path: &str,
    header: &V<'py>,
    headers: &V<'py>,
    sizes: (u64, usize),
    files: &V<'py>,
    timeout: &V<'py>,
    refused: &V<'py>,
) -> PyResult<(D<'py>, V<'py>)> {
    let (total, length) = sizes;
    if files.get_item("max_upload")?.lt(total)? {
        return refuse(refused, "Файл больше предела сервера MCP", "too_big", 413);
    }
    let outgoing = personal_upload_headers(path, header, headers)?;
    Ok((outgoing, timeout.add(length.div_ceil(512 << 10))?))
}

#[pyfunction]
pub(super) fn personal_reply_field<'py>(reply: &V<'py>, key: &str) -> PyResult<D<'py>> {
    let py = reply.py();
    let value = reply.call_method1("get", (key,))?;
    let out = PyDict::new(py);
    if value.is_instance_of::<PyString>() {
        out.set_item(key, value)?;
    } else {
        out.set_item(key, "")?;
    }
    Ok(out)
}

#[pyfunction]
pub(super) fn personal_copy_body<'py>(body: &V<'py>, validate: &V<'py>) -> PyResult<D<'py>> {
    let py = body.py();
    let path = validate.call1((body.getattr("path")?,))?;
    let destination = validate.call(
        (body.getattr("destination")?,),
        Some(&obj!(py,"root"=>true)),
    )?;
    let data = obj!(py,"path"=>path,"destination"=>destination);
    let artifact = body.getattr("artifact_id")?;
    if artifact.is_truthy()? {
        data.set_item("artifact_id", artifact)?;
    }
    Ok(data)
}

#[pyfunction]
pub(super) fn personal_link_session<'py>(
    row: &V<'py>,
    source: &V<'py>,
    plain: &V<'py>,
    stamp: &V<'py>,
    session: &V<'py>,
    gone: &V<'py>,
) -> PyResult<Triple<'py>> {
    let item = source.call1((row,))?;
    let Some((path, name)) = personal_link_target(row, &item, plain, stamp)? else {
        return Err(PyErr::from_value(gone.call0()?));
    };
    let context = session.call(
        (item,),
        Some(&obj!(row.py(),"uid"=>row.get_item("user_id")?)),
    )?;
    Ok((context, path, name))
}

#[pyfunction]
pub(super) fn personal_live_link<'py>(
    db: &V<'py>,
    lid: &V<'py>,
    session: &V<'py>,
    now: &V<'py>,
    source: &V<'py>,
    gone: &V<'py>,
) -> PyResult<()> {
    let row = file_link_find(db, false, lid, &now.call0()?)?;
    let item = source.call1((row,))?;
    if !file_source_valid(&item, &session.getattr("stamp")?, &session.getattr("url")?)? {
        return Err(PyErr::from_value(gone.call0()?));
    }
    Ok(())
}

#[pyfunction]
pub(super) fn personal_open_slot<'py>(
    sets: (Bound<'py, PySet>, Bound<'py, PySet>),
    lid: &V<'py>,
    ip: &V<'py>,
    maximum: usize,
    headers: &D<'py>,
    error: &V<'py>,
) -> PyResult<()> {
    if !file_link_slot(&sets.0, &sets.1, lid, ip, maximum)? {
        let py = error.py();
        let fields = headers.copy()?;
        fields.set_item("Retry-After", "2")?;
        let detail =
            obj!(py,"code"=>"file_busy","message"=>"Подождите, пока завершится скачивание");
        return Err(PyErr::from_value(
            error.call((429, detail), Some(&obj!(py,"headers"=>fields)))?,
        ));
    }
    Ok(())
}

#[pyfunction]
pub(super) fn personal_snapshot_file<'py>(
    cache: &D<'py>,
    key: &V<'py>,
    temp: &V<'py>,
    directory: &V<'py>,
    gone: &V<'py>,
) -> PyResult<(V<'py>, bool)> {
    let py = cache.py();
    if let Some(snapshot) = personal_take_snapshot(cache, key, false)? {
        return Ok((snapshot, true));
    }
    match temp.call((), Some(&obj!(py,"dir"=>directory))) {
        Err(e) if e.is_instance_of::<PyOSError>(py) => Err(PyErr::from_value(gone.call0()?)),
        result => Ok((result?, false)),
    }
}

#[pyfunction]
fn personal_snapshot_chunk(
    digest: &V<'_>,
    chunk: &V<'_>,
    snapshot: &V<'_>,
    directory: &V<'_>,
    reserve: u64,
    usage: &V<'_>,
    gone: &V<'_>,
) -> PyResult<bool> {
    digest.call_method1("update", (chunk,))?;
    snapshot_writable(snapshot, chunk.len()?, directory, reserve, usage, gone)
}

pub(super) fn snapshot_writable(
    snapshot: &V<'_>,
    size: usize,
    directory: &V<'_>,
    reserve: u64,
    usage: &V<'_>,
    gone: &V<'_>,
) -> PyResult<bool> {
    if snapshot.is_none() {
        return Ok(false);
    }
    let available = usage.call1((directory,))?.getattr("free")?;
    if available.lt(reserve.saturating_add(size as u64))? {
        return Err(PyErr::from_value(gone.call0()?));
    }
    Ok(true)
}

#[pyfunction]
fn personal_link_token<'py>(
    db: &V<'py>,
    token: &V<'py>,
    pattern: &V<'py>,
    digest: &V<'py>,
    now: &V<'py>,
    gone: &V<'py>,
) -> PyResult<V<'py>> {
    if !pattern.call_method1("fullmatch", (token,))?.is_truthy()? {
        return Err(PyErr::from_value(gone.call0()?));
    }
    file_link_find(db, true, &digest.call1((token,))?, &now.call0()?)
}

#[pyfunction]
pub(super) fn personal_link_attempt<'py>(
    db: &V<'py>,
    request: &V<'py>,
    token: &V<'py>,
    limits: (usize, u64),
    controls: Triple<'py>,
    checks: Four<'py>,
    errors: Pair<'py>,
) -> PyResult<V<'py>> {
    let py = db.py();
    let (origin, throttle, address) = controls;
    let (pattern, digest, now, gone) = checks;
    let (http, headers) = errors;
    // Учитываем попытку до чтения токена и любых сетевых запросов.
    origin.call1((request,))?;
    if let Err(e) = throttle.call1(("file_link", address.call1((request,))?, limits.0, limits.1)) {
        if !e.is_instance(py, &http) {
            return Err(e);
        }
        let detail = obj!(py, "code"=>"file_locked", "message"=>"слишком много попыток — подождите 15 минут");
        return Err(PyErr::from_value(
            http.call((429, detail), Some(&obj!(py,"headers"=>headers)))?,
        ));
    }
    personal_link_token(db, token, &pattern, &digest, &now, &gone)
}

#[pyfunction]
pub(super) fn personal_link_response(reply: &V<'_>, gone: &V<'_>) -> PyResult<()> {
    if !reply.getattr("status_code")?.eq(200)?
        || !reply
            .getattr("headers")?
            .call_method1("get", ("content-encoding", "identity"))?
            .eq("identity")?
    {
        return Err(PyErr::from_value(gone.call0()?));
    }
    Ok(())
}

#[pyfunction]
pub(super) fn personal_snapshot_open(
    row: &V<'_>,
    cached: bool,
    digest: &V<'_>,
    plain: &V<'_>,
    session: &V<'_>,
    live: &V<'_>,
    gone: &V<'_>,
) -> PyResult<()> {
    if !cached && !digest.eq(plain.call1((row.get_item("content_digest")?,))?)? {
        return Err(PyErr::from_value(gone.call0()?));
    }
    live.call1((row.get_item("id")?, session))?;
    Ok(())
}
pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(personal_preview_plan, m)?)?;
    m.add_function(wrap_pyfunction!(personal_link_attempt, m)?)?;
    m.add_function(wrap_pyfunction!(personal_post_reply, m)?)?;
    m.add_function(wrap_pyfunction!(personal_lookup_entry, m)?)?;
    m.add_function(wrap_pyfunction!(personal_get_ticket, m)?)?;
    m.add_function(wrap_pyfunction!(personal_ticket_session, m)?)?;
    m.add_function(wrap_pyfunction!(personal_stream_response, m)?)?;
    m.add_function(wrap_pyfunction!(personal_local_entries, m)?)?;
    m.add_function(wrap_pyfunction!(personal_preview_item, m)?)?;
    m.add_function(wrap_pyfunction!(personal_preview_options, m)?)?;
    m.add_function(wrap_pyfunction!(personal_utf8_preview, m)?)?;
    m.add_function(wrap_pyfunction!(personal_request_range, m)?)?;
    m.add_function(wrap_pyfunction!(personal_chunk_request, m)?)?;
    m.add_function(wrap_pyfunction!(personal_reply_field, m)?)?;
    m.add_function(wrap_pyfunction!(personal_copy_body, m)?)?;
    m.add_function(wrap_pyfunction!(personal_link_session, m)?)?;
    m.add_function(wrap_pyfunction!(personal_live_link, m)?)?;
    m.add_function(wrap_pyfunction!(personal_open_slot, m)?)?;
    m.add_function(wrap_pyfunction!(personal_snapshot_file, m)?)?;
    m.add_function(wrap_pyfunction!(personal_snapshot_chunk, m)?)?;
    m.add_function(wrap_pyfunction!(personal_link_token, m)?)?;
    m.add_function(wrap_pyfunction!(personal_link_response, m)?)?;
    m.add_function(wrap_pyfunction!(personal_snapshot_open, m)?)?;
    Ok(())
}
