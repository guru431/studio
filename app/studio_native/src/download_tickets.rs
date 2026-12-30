//! Проверка уже расшифрованных билетов, диапазонов и заголовков выдачи файлов.
use crate::media_inventory::media_range;
use crate::url_fields::url64;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Ticket<'py> = (Value<'py>, Value<'py>, Value<'py>);

fn invalid() -> PyErr {
    PyValueError::new_err("ticket")
}

fn valid_time(
    issued: &Value<'_>,
    now: &Value<'_>,
    ttl: &Value<'_>,
    inclusive: bool,
) -> PyResult<bool> {
    let age = now.sub(issued)?;
    Ok(age.ge(0)?
        && if inclusive {
            age.le(ttl)?
        } else {
            age.lt(ttl)?
        })
}

#[pyfunction]
pub(super) fn personal_ticket<'py>(
    fields: &Value<'py>,
    uid: &Value<'py>,
    sid: &Value<'py>,
    now: &Value<'py>,
    ttl: &Value<'py>,
) -> PyResult<Ticket<'py>> {
    let fields = fields.cast::<PyList>().map_err(|_| invalid())?;
    if fields.len() != 6 || !fields.get_item(0)?.eq(uid)? || !fields.get_item(1)?.eq(sid)? {
        return Err(invalid());
    }
    let kind = fields.get_item(3)?;
    if !matches!(
        kind.extract::<&str>().ok(),
        Some("file" | "zip" | "preview")
    ) || !valid_time(&fields.get_item(4)?, now, ttl, true)?
    {
        return Err(invalid());
    }
    Ok((fields.get_item(2)?, kind, fields.get_item(5)?))
}

#[pyfunction]
pub(crate) fn section_ticket<'py>(
    fields: &Value<'py>,
    uid: &Value<'py>,
    section: &Value<'py>,
    kind: &Value<'py>,
    now: &Value<'py>,
    ttl: &Value<'py>,
) -> PyResult<Ticket<'py>> {
    let fields = fields.cast::<PyList>().map_err(|_| invalid())?;
    if fields.len() < 6
        || !fields.get_item(0)?.eq(uid)?
        || !fields.get_item(3)?.eq(section)?
        || !fields.get_item(4)?.eq(kind)?
        || !valid_time(&fields.get_item(5)?, now, ttl, true)?
    {
        return Err(invalid());
    }
    Ok((
        fields.get_item(1)?,
        fields.get_item(2)?,
        fields.get_slice(6, fields.len()).into_any(),
    ))
}

fn identifier(text: &str) -> bool {
    text.len() == 32
        && text
            .bytes()
            .all(|c| c.is_ascii_digit() || matches!(c, b'a'..=b'f'))
}

#[pyfunction]
pub(super) fn personal_cookie<'py>(
    fields: &Value<'py>,
    scope: &Value<'py>,
    now: &Value<'py>,
    ttl: &Value<'py>,
) -> PyResult<Ticket<'py>> {
    let fields = fields.cast::<PyList>().map_err(|_| invalid())?;
    if fields.len() < 3
        || !fields.get_item(0)?.eq(scope)?
        || !fields.get_item(1)?.extract::<&str>().is_ok_and(identifier)
        || !valid_time(&fields.get_item(2)?, now, ttl, false)?
    {
        return Err(invalid());
    }
    Ok((
        fields.get_item(1)?,
        fields.get_item(2)?,
        fields.get_slice(3, fields.len()).into_any(),
    ))
}

#[pyfunction]
pub(super) fn personal_download<'py>(
    kind: &str,
    value: &Value<'py>,
) -> PyResult<Option<(String, Dict<'py>, Value<'py>)>> {
    let py = value.py();
    if kind == "file" && value.is_instance_of::<PyString>() {
        let path = value.extract::<&str>()?;
        return Ok(Some((
            "/files/content".into(),
            obj!(py,"X-Studio-Path"=>url64(path.as_bytes())),
            value.call_method1("rpartition", ("/",))?.get_item(2)?,
        )));
    }
    if kind == "zip" {
        if let Ok(parts) = value.cast::<PyList>() {
            if parts.len() == 2 {
                let id = parts.get_item(0)?.str()?;
                if id.to_str().is_ok_and(identifier) {
                    return Ok(Some((
                        format!("/files/zip/{id}"),
                        PyDict::new(py),
                        parts.get_item(1)?.str()?.into_any(),
                    )));
                }
            }
        }
    }
    Ok(None)
}

#[pyfunction]
pub(super) fn personal_upload_headers<'py>(
    path: &str,
    range: &Value<'py>,
    headers: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let out = obj!(range.py(),"X-Studio-Path"=>url64(path.as_bytes()),"Content-Range"=>range);
    for key in ["X-Studio-Upload-Id", "X-Studio-Upload-Checksum"] {
        let value = headers.call_method1("get", (key,))?;
        if value.is_truthy()? {
            out.set_item(key, value)?;
        }
    }
    Ok(out)
}

#[pyfunction]
pub(super) fn mcp_stream_headers<'py>(
    status: u16,
    headers: &Value<'py>,
    maximum: Option<u64>,
) -> PyResult<Option<Dict<'py>>> {
    let out = PyDict::new(headers.py());
    for key in ["content-length", "content-range", "accept-ranges"] {
        if !(status == 416 && key == "content-length") && headers.contains(key)? {
            out.set_item(key, headers.get_item(key)?)?;
        }
    }
    if status == 416 {
        return Ok(Some(out));
    }
    if !matches!(status, 200 | 206)
        || !headers
            .call_method1("get", ("content-encoding", "identity"))?
            .eq("identity")?
    {
        return Ok(None);
    }
    if let Some(raw) = out.get_item("content-length")? {
        let text = raw.extract::<&str>()?;
        let digits = if maximum.is_some() { 10 } else { 15 };
        if text.len() > digits
            || !text.bytes().all(|c| c.is_ascii_digit())
            || maximum.is_some_and(|max| text.parse::<u64>().is_ok_and(|n| n > max))
        {
            return Ok(None);
        }
    }
    out.set_item("X-Content-Type-Options", "nosniff")?;
    if maximum.is_some() {
        out.set_item("Content-Security-Policy", "sandbox; default-src 'none'")?;
    } else {
        out.set_item("Cache-Control", "private, no-store")?;
        out.set_item("Content-Security-Policy", "default-src 'none'; sandbox")?;
    }
    Ok(Some(out))
}

#[pyfunction]
pub(super) fn personal_link_range<'py>(
    header: &str,
    size: u64,
    base: &Dict<'py>,
    disposition: &Value<'py>,
) -> PyResult<(u16, u64, u64, Dict<'py>)> {
    let mut range = media_range(base.py(), Some(header), size)?;
    // У одноразовой ссылки даже неразобранный непустой Range даёт 416.
    if range.0 == 200 && !header.is_empty() {
        range = (
            416,
            0,
            0,
            obj!(base.py(),"Content-Range"=>format!("bytes */{size}")),
        );
    }
    let (status, start, length, extra) = range;
    let headers = base.copy()?;
    headers.set_item("Accept-Ranges", "bytes")?;
    headers.set_item("X-Content-Type-Options", "nosniff")?;
    headers.set_item("Content-Disposition", disposition)?;
    headers.set_item("Content-Security-Policy", "default-src 'none'; sandbox")?;
    headers.update(extra.as_mapping())?;
    Ok((status, start, length, headers))
}

#[pyfunction]
pub(super) fn snapshot_evictions<'py>(
    cache: &Dict<'py>,
    incoming: u64,
    max_entries: usize,
    max_bytes: u64,
) -> PyResult<List<'py>> {
    let removed = PyList::empty(cache.py());
    let mut total = u128::from(incoming);
    for (_, entry) in cache {
        total += u128::from(entry.get_item(1)?.extract::<u64>()?);
    }
    for (key, entry) in cache {
        if cache.len() - removed.len() < max_entries && total <= u128::from(max_bytes) {
            break;
        }
        total -= u128::from(entry.get_item(1)?.extract::<u64>()?);
        removed.append(key)?;
    }
    Ok(removed)
}

#[pyfunction]
pub(super) fn personal_preview_lookup<'py>(
    cache: &Dict<'py>,
    key: &Value<'py>,
    now: f64,
) -> PyResult<Option<Value<'py>>> {
    let mut expired = Vec::new();
    for (id, entry) in cache {
        if entry.get_item(0)?.le(now)? {
            expired.push(id);
        }
    }
    for id in expired {
        cache.del_item(id)?;
    }
    cache
        .get_item(key)?
        .map(|item| item.get_item(1))
        .transpose()
}

#[pyfunction]
pub(super) fn personal_preview_store(
    cache: &Dict<'_>,
    key: &Value<'_>,
    expires: f64,
    value: &Value<'_>,
    maximum: usize,
) -> PyResult<()> {
    while cache.len() >= maximum {
        let Some((old, _)) = cache.iter().next() else {
            break;
        };
        cache.del_item(old)?;
    }
    cache.set_item(key, (expires, value))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(personal_ticket, m)?)?;
    m.add_function(wrap_pyfunction!(section_ticket, m)?)?;
    m.add_function(wrap_pyfunction!(personal_cookie, m)?)?;
    m.add_function(wrap_pyfunction!(personal_download, m)?)?;
    m.add_function(wrap_pyfunction!(personal_upload_headers, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_stream_headers, m)?)?;
    m.add_function(wrap_pyfunction!(personal_link_range, m)?)?;
    m.add_function(wrap_pyfunction!(snapshot_evictions, m)?)?;
    m.add_function(wrap_pyfunction!(personal_preview_lookup, m)?)?;
    m.add_function(wrap_pyfunction!(personal_preview_store, m)?)?;
    Ok(())
}
