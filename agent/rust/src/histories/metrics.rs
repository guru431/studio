//! Метки времени и накопительные показатели подзадач у разных CLI.
use super::{finite, get, history_number, iso};
use pyo3::prelude::*;
use pyo3::types::PyDict;

#[pyfunction]
pub(super) fn task_timestamp(value: Bound<'_, PyAny>) -> PyResult<Option<Bound<'_, PyAny>>> {
    let py = value.py();
    if let Some(n) = finite(&value) {
        if n <= 100_000_000_000.0 {
            return Ok(Some(value));
        }
        return Ok(Some((n / 1000.0).into_pyobject(py)?.into_any()));
    }
    Ok(iso(&value)
        .filter(|n| *n >= 0.0)
        .map(|n| n.into_pyobject(py).unwrap().into_any()))
}

#[pyfunction]
fn task_numeric<'py>(
    row: &Bound<'py, PyDict>,
    fields: Vec<String>,
) -> PyResult<Bound<'py, PyDict>> {
    let result = PyDict::new(row.py());
    for key in fields {
        if let Some(value) = history_number(get(row, &key)?) {
            result.set_item(key, value)?;
        }
    }
    Ok(result)
}

#[pyfunction(signature=(row, *, now, started=false, ended=false, patch=None, usage=None))]
pub(crate) fn task_update<'py>(
    row: Bound<'py, PyDict>,
    now: &Bound<'py, PyAny>,
    started: bool,
    ended: bool,
    patch: Option<&Bound<'py, PyAny>>,
    usage: Option<&Bound<'py, PyAny>>,
) -> PyResult<Bound<'py, PyDict>> {
    let py = row.py();
    let empty = py.None().into_bound(py);
    let patch = patch.unwrap_or(&empty);
    let usage = usage.unwrap_or(&empty);
    if let Some(start) = task_timestamp(get(patch, "start_time")?)? {
        row.set_item("started_at", start)?;
    } else if started && get(&row, "started_at")?.is_none() {
        row.set_item("started_at", now)?;
    }
    if started && row.contains("ended_at")? {
        row.del_item("ended_at")?;
    }
    if let Some(end) = task_timestamp(get(patch, "end_time")?)? {
        row.set_item("ended_at", end)?;
    } else if ended && get(&row, "ended_at")?.is_none() {
        row.set_item("ended_at", now)?;
    }
    for key in ["total_tokens", "duration_ms"] {
        if let Some(value) = history_number(get(usage, key)?) {
            let previous = get(&row, key)?;
            if previous.is_none() || value.gt(previous)? {
                row.set_item(key, value)?;
            }
        }
    }
    if ended && !(usage.is_instance_of::<PyDict>() && usage.contains("duration_ms")?) {
        let start = get(&row, "started_at")?;
        if !start.is_none() {
            let duration = get(&row, "ended_at")?.sub(start)?.mul(1000)?;
            if duration.gt(0)? {
                row.set_item("duration_ms", duration)?;
            } else {
                row.set_item("duration_ms", 0)?;
            }
        }
    }
    Ok(row)
}

pub(super) fn register(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(task_timestamp, module)?)?;
    module.add_function(wrap_pyfunction!(task_numeric, module)?)
}
