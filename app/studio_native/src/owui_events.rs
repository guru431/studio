//! Состояния ответов, файловые заголовки и поток Open WebUI.
use crate::owui_flow::owui_release;
use crate::owui_send::owui_raster;
use crate::schema::{at, is};
use crate::text::trim;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyString};
use regex::Regex;
use std::sync::LazyLock;

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;

#[pyfunction]
pub fn owui_idle(
    started: &Dict<'_>,
    turns: &Dict<'_>,
    watched: bool,
    since: f64,
    now: f64,
    timeout: f64,
) -> PyResult<bool> {
    let mut expired = Vec::new();
    for (mid, start) in started {
        if now - start.extract::<f64>()? >= 86400. {
            expired.push(mid);
        }
    }
    for mid in expired {
        if turns.contains(&mid)? {
            turns.del_item(&mid)?;
        }
        started.del_item(mid)?;
    }
    Ok(!watched && turns.is_empty() && now - since >= timeout)
}

#[pyfunction]
pub fn owui_session_id<'py>(py: Python<'py>, body: &str) -> PyResult<Option<Value<'py>>> {
    let parsed = match py.import("json")?.call_method1("loads", (body,)) {
        Ok(value) => value,
        Err(e) if e.is_instance_of::<PyValueError>(py) => return Ok(None),
        Err(e) => return Err(e),
    };
    Ok(at(&parsed, &["sid"])
        .filter(|v| v.is_instance_of::<PyString>() && v.is_truthy().unwrap_or(false)))
}

#[pyfunction]
pub fn owui_settle<'py>(
    event: &Value<'py>,
    turns: &Dict<'py>,
    started: &Dict<'py>,
    inactive: &Dict<'py>,
    now: &Value<'py>,
) -> PyResult<(bool, Option<&'static str>)> {
    let Some((messages, unknown, notice)) = owui_release(event, turns)? else {
        return Ok((false, None));
    };
    if unknown {
        inactive.set_item(event.get_item("chat_id")?, now)?;
        if inactive.len() > 128 {
            if let Some((oldest, _)) = inactive.iter().next() {
                inactive.del_item(oldest)?;
            }
        }
    }
    for mid in messages {
        turns.del_item(&mid)?;
        if started.contains(&mid)? {
            started.del_item(mid)?;
        }
    }
    Ok((true, notice))
}

#[pyfunction]
pub fn owui_upload_mime(py: Python<'_>, raw: &str) -> (String, bool) {
    static MIME: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r"^[a-z0-9][a-z0-9!#$&^_.+-]{0,63}/[a-z0-9][a-z0-9!#$&^_.+-]{0,127}$").unwrap()
    });
    let mut mime = trim(raw.split(';').next().unwrap_or_default()).to_lowercase();
    if !MIME.is_match(&mime) {
        mime = "application/octet-stream".into();
    }
    let image = owui_raster(&PyString::new(py, &mime));
    (mime, image)
}

#[pyfunction]
pub fn owui_file_headers<'py>(py: Python<'py>, mime: &str) -> PyResult<Dict<'py>> {
    let headers = obj!(py,"Cache-Control"=>"no-store","X-Content-Type-Options"=>"nosniff","Content-Security-Policy"=>"sandbox; default-src 'none'");
    let lower = mime.to_lowercase();
    if !["image/", "audio/", "video/"]
        .iter()
        .any(|prefix| lower.starts_with(prefix))
        || trim(lower.split(';').next().unwrap_or_default()) == "image/svg+xml"
    {
        headers.set_item("Content-Disposition", "attachment")?;
    }
    Ok(headers)
}

#[pyfunction]
pub fn owui_event_stream(event: &Dict<'_>) -> PyResult<(String, bool)> {
    let py = event.py();
    let kind = event.as_any().get_item("type")?;
    let kind = kind.extract::<&str>()?;
    let payload = event.copy()?;
    payload.del_item("type")?;
    let options = obj!(py,"ensure_ascii"=>true,"allow_nan"=>false);
    let raw = py
        .import("json")?
        .call_method("dumps", (payload,), Some(&options))?;
    Ok((
        format!("event: {kind}\ndata: {}\n\n", raw.extract::<&str>()?),
        kind == "link" && is(event, &["state"], "relogin"),
    ))
}
