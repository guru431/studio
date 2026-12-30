//! Диапазоны HTTP, лимиты загрузки и страницы заданий медиатеки.
use crate::schema::{at, is, items};
use crate::text::trim;
use crate::workbench::seconds;
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyInt, PyList, PyString};
use std::collections::HashSet;

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;

fn bound(py: Python<'_>, s: &str) -> Option<u128> {
    if s.is_ascii() {
        return (s.len() <= 20 && s.bytes().all(|c| c.is_ascii_digit()))
            .then(|| s.parse().ok())
            .flatten();
    }
    if s.chars().count() > 20
        || !PyString::new(py, s)
            .call_method0("isdecimal")
            .ok()?
            .is_truthy()
            .ok()?
    {
        return None;
    }
    py.get_type::<PyInt>().call1((s,)).ok()?.extract().ok()
}

/// Один диапазон `bytes=a-b`, `a-` или `-n` → (начало, конец включительно); UNSATISFIABLE — 416
/// (начало за концом файла, `-0`, `-n` у пустого файла). None — заголовок не наш одиночный диапазон (несколько диапазонов,
/// другая единица, `5-1`, мусор): его не замечают, ответ — файл целиком (RFC 9110 §14.2).
#[pyfunction]
pub fn byte_range<'py>(py: Python<'py>, header: &str, size: u64) -> PyResult<Option<Value<'py>>> {
    let size = u128::from(size);
    let Some((a, b)) = trim(header)
        .strip_prefix("bytes=")
        .and_then(|v| v.split_once('-'))
    else {
        return Ok(None);
    };
    let unsatisfied = || "unsatisfiable".into_bound_py_any(py).map(Some);
    if a.is_empty() {
        let Some(len) = bound(py, b) else {
            return Ok(None);
        };
        if len == 0 || size == 0 {
            return unsatisfied();
        }
        return (size.saturating_sub(len), size - 1)
            .into_bound_py_any(py)
            .map(Some);
    }
    let Some(start) = bound(py, a) else {
        return Ok(None);
    };
    let end = if b.is_empty() {
        size.saturating_sub(1)
    } else {
        let Some(end) = bound(py, b) else {
            return Ok(None);
        };
        if end < start {
            return Ok(None);
        }
        end
    };
    if start >= size {
        return unsatisfied();
    }
    (start, end.min(size - 1)).into_bound_py_any(py).map(Some)
}

fn flag(data: &Value<'_>, path: &[&str]) -> bool {
    at(data, path).is_some_and(|v| v.is_truthy().unwrap_or(false))
}

fn copy_keys(out: &Dict<'_>, source: &Dict<'_>, keys: &[&str]) -> PyResult<()> {
    for &key in keys {
        if let Some(value) = source.get_item(key)? {
            out.set_item(key, value)?;
        }
    }
    Ok(())
}

#[pyfunction]
pub fn job_metadata<'py>(job: &Dict<'py>) -> PyResult<Dict<'py>> {
    let py = job.py();
    let out = PyDict::new(py);
    copy_keys(&out, job, &["owner", "kind", "proxy_sealed"])?;
    out.set_item(
        "edit",
        obj!(py, "asr" => flag(job, &["edit", "asr"]), "remote" => flag(job, &["edit", "remote"])),
    )?;
    out.set_item(
        "download",
        obj!(py,
            "proxy" => at(job, &["download", "proxy"]),
            "fallback_routes" => flag(job, &["download", "fallback_routes"]),
        ),
    )?;
    Ok(out)
}

#[pyfunction]
pub fn download_view<'py>(
    ident: &str,
    job: &Dict<'py>,
    info: &Dict<'py>,
    active: &Value<'py>,
    cancelled: bool,
    details: bool,
) -> PyResult<Dict<'py>> {
    let py = job.py();
    let out = obj!(py,
        "id" => ident,
        "kind" => job.get_item("kind")?,
        "created" => job.get_item("created")?,
        "destination" => job.call_method1("get", ("destination", ""))?,
    );
    copy_keys(
        &out,
        info,
        &[
            "state",
            "progress",
            "file_progress",
            "reason",
            "retry",
            "disk_free",
        ],
    )?;
    let running = active.contains(info.get_item("state")?)?;
    if running && cancelled {
        out.set_item("state", "stopping")?;
    }
    let transfers = info
        .get_item("transfers")?
        .unwrap_or_else(|| PyList::empty(py).into_any());
    if transfers.is_truthy()? {
        out.set_item("name", transfers.get_item(-1)?.get_item("name")?)?;
    }
    if details {
        out.set_item("command", info.call_method1("get", ("command", ""))?)?;
        out.set_item("transfers", &transfers)?;
        if running && is(job, &["kind"], "download") {
            let n = items(at(job, &["download", "urls"])).count();
            let index = info
                .get_item("item")?
                .map(|v| v.extract::<usize>())
                .transpose()?
                .unwrap_or(0);
            out.set_item(
                "waiting",
                n.saturating_sub(index)
                    .saturating_sub(usize::from(transfers.is_truthy()?)),
            )?;
        }
    }
    Ok(out)
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub fn download_page(
    result: &Dict<'_>,
    info: &Dict<'_>,
    files: &List<'_>,
    assets: &Value<'_>,
    entries: &Value<'_>,
    offset: usize,
    changes: &List<'_>,
    transcribe_type: &Value<'_>,
) -> PyResult<()> {
    let end = offset.saturating_add(100);
    let page = files.get_slice(offset, end);
    result.set_item("files", &page)?;
    if !assets.is_none() {
        let visible = PyList::empty(result.py());
        for key in assets.cast::<PyList>()?.get_slice(offset, end) {
            visible.append(entries.contains(&key)?.then_some(key))?;
        }
        result.set_item("assets", visible)?;
    }
    result.set_item("offset", offset)?;
    result.set_item("changes", changes.get_slice(offset, end))?;
    let inherited = changes
        .iter()
        .take(files.len())
        .filter(|v| v.eq("inherited").unwrap_or(false))
        .count();
    if inherited != 0 {
        result.set_item("changed_count", files.len() - inherited)?;
    }
    let mut usable = Vec::new();
    for (i, name) in page.iter().enumerate() {
        if transcribe_type.call1((name,))?.is_truthy()? {
            usable.push(i + offset);
        }
    }
    result.set_item("transcribable", usable)?;
    result.set_item("file_count", files.len())?;
    result.set_item("archive", flag(info, &["archive"]))
}

#[pyfunction]
pub fn download_limit(
    download: &Value<'_>,
    confirmed: bool,
    maximum: u64,
    clip: u64,
    amount: u64,
    confirm_seconds: u64,
) -> PyResult<Option<&'static str>> {
    if !download.is_truthy()? || flag(download, &["metadata_only"]) {
        return Ok(None);
    }
    let urls = download.get_item("urls")?;
    let mut count = urls.len()? as u64;
    let mut unbounded = false;
    if flag(download, &["playlist_items"]) {
        let playlist = download.get_item("playlist_items")?;
        let mut size = 0u64;
        for item in playlist.extract::<&str>()?.split(',') {
            let (a, b) = item.split_once('-').unwrap_or((item, item));
            let index = |v: &str| {
                v.parse::<u32>()
                    .map(u64::from)
                    .map_err(|_| PyValueError::new_err("playlist"))
            };
            size += index(b)?.saturating_sub(index(a)?) + 1;
        }
        count = count.saturating_mul(size);
    } else if flag(download, &["playlist_end"]) {
        let end = download.get_item("playlist_end")?.extract::<u64>()?;
        let start = at(download, &["playlist_start"])
            .and_then(|v| v.extract::<u64>().ok())
            .unwrap_or(1);
        count = count.saturating_mul(end.saturating_sub(start).saturating_add(1));
    } else {
        unbounded = flag(download, &["full_playlist"])
            || flag(download, &["playlist_start"])
            || items(Some(urls)).any(|v| {
                v.extract::<&str>()
                    .is_ok_and(|s| s.contains("/playlist") || s.contains("list="))
            });
    }
    if maximum != 0 && (count > maximum || unbounded) {
        return Ok(Some("playlist"));
    }
    let duration = if flag(download, &["trim_end"]) {
        let start = if flag(download, &["trim_start"]) {
            seconds(download.get_item("trim_start")?.extract()?)?
        } else {
            0.
        };
        Some(seconds(download.get_item("trim_end")?.extract()?)? - start)
    } else {
        None
    };
    if clip != 0 && duration.is_none_or(|d| d > clip as f64) {
        return Ok(Some("clip"));
    }
    if !confirmed
        && (amount != 0 && (unbounded || count >= amount)
            || confirm_seconds != 0 && duration.is_none_or(|d| d >= confirm_seconds as f64))
    {
        return Ok(Some("media_confirm"));
    }
    Ok(None)
}

#[pyfunction]
pub fn library_move<'py>(
    entries: &Dict<'py>,
    batch: &Dict<'py>,
    parent: &str,
    prefix: &str,
    old: &str,
) -> PyResult<Dict<'py>> {
    if batch.contains(parent)? {
        return Err(PyValueError::new_err(()));
    }
    let mut paths = HashSet::new();
    for (key, item) in entries {
        if !batch.contains(key)? {
            paths.insert(item.get_item("path")?.extract::<String>()?);
        }
    }
    let previous = if old.is_empty() {
        String::new()
    } else {
        format!("{old}/")
    };
    let out = PyDict::new(entries.py());
    for (key, item) in batch {
        let path = item.get_item("path")?;
        let path = path.extract::<&str>()?;
        let new = format!("{prefix}{}", path.strip_prefix(&previous).unwrap_or(path));
        let depth = new.split('/').filter(|s| !matches!(*s, "" | ".")).count()
            + usize::from(new.starts_with('/'));
        if depth > 32 || paths.contains(&new) {
            return Err(PyValueError::new_err(()));
        }
        out.set_item(key, new)?;
    }
    Ok(out)
}
