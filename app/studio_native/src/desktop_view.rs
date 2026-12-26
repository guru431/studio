//! Проверка статуса, версии кадра и доступных типов ввода для рабочего стола.
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyInt, PyList, PyString};
type Dict<'py> = Bound<'py, PyDict>;
type Value<'py> = Bound<'py, PyAny>;

use crate::{binary::base64_data, relay::valid_id, remote::clean_monitors, schema::at};
use std::collections::HashSet;

fn bad() -> PyErr {
    PyValueError::new_err("desktop")
}

fn number(value: &Value<'_>) -> Option<u32> {
    value
        .is_exact_instance_of::<PyInt>()
        .then(|| value.extract::<u32>().ok())
        .flatten()
}

#[pyfunction]
pub fn desktop_status<'py>(data: &Value<'py>) -> PyResult<Dict<'py>> {
    let py = data.py();
    let flag = |name| {
        at(data, &[name])
            .filter(|v| v.is_exact_instance_of::<PyBool>())
            .ok_or_else(bad)
    };
    let mut resolutions = vec![];
    if let Some(raw) = at(data, &["resolutions"]) {
        let list = raw.cast::<PyList>().map_err(|_| bad())?;
        if !(1..=16).contains(&list.len()) {
            return Err(bad());
        }
        let mut seen = HashSet::new();
        for value in list {
            resolutions.push(
                number(&value)
                    .filter(|n| (640..=2560).contains(n) && seen.insert(*n))
                    .ok_or_else(bad)?,
            );
        }
    } else {
        resolutions.push(1600);
    }
    Ok(obj!(py,"enabled"=>flag("enabled")?,"active"=>flag("active")?,"resolutions"=>resolutions))
}

#[pyfunction]
pub fn desktop_start<'py>(data: &Value<'py>) -> PyResult<Dict<'py>> {
    let control = at(data, &["control"]).filter(valid_id).ok_or_else(bad)?;
    let monitors = clean_monitors(
        &at(data, &["monitors"]).unwrap_or_else(|| data.py().None().into_bound(data.py())),
    )?;
    let monitor = at(data, &["monitor"])
        .and_then(|v| number(&v))
        .ok_or_else(bad)?;
    if !monitors
        .iter()
        .any(|row| at(&row, &["id"]).is_some_and(|id| id.eq(monitor).unwrap_or(false)))
    {
        return Err(bad());
    }
    Ok(obj!(data.py(),"control"=>control,"monitors"=>monitors,"monitor"=>monitor))
}

#[pyfunction]
pub fn desktop_frame<'py>(
    data: &Value<'py>,
    maximum: usize,
    edge: u32,
    monitor: u32,
    android: bool,
) -> PyResult<Dict<'py>> {
    let image = at(data, &["image"])
        .filter(|v| v.is_instance_of::<PyString>())
        .ok_or_else(bad)?;
    if !(4..=maximum).contains(&image.len()?) {
        return Err(bad());
    }
    let raw = base64_data(&image).map_err(|_| bad())?;
    if !raw.as_bytes().starts_with(b"\xff\xd8\xff")
        || !raw.as_bytes().ends_with(b"\xff\xd9")
        || !at(data, &["monitor"]).is_some_and(|v| v.eq(monitor).unwrap_or(false))
    {
        return Err(bad());
    }
    let out = obj!(data.py(),"image"=>image);
    for (key, max) in [
        ("width", edge),
        ("height", edge),
        ("screen_width", 32768),
        ("screen_height", 32768),
    ] {
        let value = at(data, &[key])
            .and_then(|v| number(&v))
            .filter(|n| (1..=max).contains(n))
            .ok_or_else(bad)?;
        out.set_item(key, value)?;
    }
    if android {
        let token = at(data, &["frame_id"]).filter(valid_id).ok_or_else(bad)?;
        let angle = at(data, &["orientation"])
            .and_then(|v| number(&v))
            .filter(|n| matches!(n, 0 | 90 | 180 | 270))
            .ok_or_else(bad)?;
        out.set_item("frame_id", token)?;
        out.set_item("orientation", angle)?;
    }
    out.set_item("monitor", monitor)?;
    Ok(out)
}

#[pyfunction]
pub fn desktop_input(data: &Value<'_>, android: bool) -> PyResult<bool> {
    let events = data.get_item("events")?.cast_into::<PyList>()?;
    let frame = at(data, &["frame_id"]).is_some_and(|v| v.is_truthy().unwrap_or(false));
    let orientation = at(data, &["orientation"]).is_some_and(|v| !v.is_none());
    if android && (events.len() != 1 || !frame || !orientation)
        || !android && (frame || orientation)
    {
        return Ok(false);
    }
    for event in events {
        let kind = event.get_item("type")?;
        let name = kind.extract::<&str>()?;
        let touch = matches!(
            name,
            "tap"
                | "double_tap"
                | "long_press"
                | "swipe"
                | "back"
                | "home"
                | "recents"
                | "takeover"
                | "release"
        );
        if name != "text" && touch != android {
            return Ok(false);
        }
    }
    Ok(true)
}

#[pyfunction]
pub fn desktop_clipboard<'py>(data: &Value<'py>, maximum: usize) -> PyResult<Dict<'py>> {
    let text = at(data, &["text"])
        .filter(|v| v.is_instance_of::<PyString>())
        .ok_or_else(bad)?;
    if text.len()? > maximum || text.contains("\0")? {
        return Err(bad());
    }
    Ok(obj!(data.py(),"text"=>text))
}
