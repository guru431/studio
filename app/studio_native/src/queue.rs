//! Порядок ожидания по картам шлюза и оценка по завершённым заданиям.
use pyo3::prelude::*;
use pyo3::types::PyDict;
use std::collections::BTreeMap;

#[pyfunction]
pub fn typical_seconds(rows: &Bound<'_, PyAny>) -> PyResult<Option<f64>> {
    let mut times = Vec::new();
    for row in rows.try_iter()? {
        if let Some(t) = row?
            .get_item(0)?
            .extract::<Option<f64>>()?
            .filter(|t| *t > 0.)
        {
            times.push(t);
        }
    }
    if times.is_empty() {
        return Ok(None);
    }
    times.sort_unstable_by(f64::total_cmp);
    let half = times.len() / 2;
    Ok(Some(if times.len() % 2 == 1 {
        times[half]
    } else {
        (times[half - 1] + times[half]) / 2.
    }))
}

struct Entry<'py> {
    item: Bound<'py, PyAny>,
    since: f64,
    phase: String,
}

#[pyfunction]
pub fn card_status<'py>(
    entries: &Bound<'py, PyAny>,
    minutes: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyDict>> {
    let mut groups = BTreeMap::new();
    for item in entries.try_iter()? {
        let item = item?;
        let gpu = item.getattr("gpu")?.extract::<(String, Option<u16>)>()?;
        groups.entry(gpu).or_insert_with(Vec::new).push(Entry {
            phase: item.getattr("phase")?.extract()?,
            since: item.getattr("since")?.extract()?,
            item,
        });
    }
    let py = entries.py();
    let out = PyDict::new(py);
    for same in groups.values_mut() {
        same.sort_by(|a, b| a.since.total_cmp(&b.since));
        let holder = ["busy", "maybe"]
            .into_iter()
            .find_map(|p| same.iter().find(|e| e.phase == p));
        let mut waiting = same
            .iter()
            .filter(|e| e.phase != "busy" && !holder.is_some_and(|h| h.item.is(&e.item)))
            .peekable();
        if waiting.peek().is_none() {
            continue;
        }
        let (kind, estimate) = if let Some(h) = holder {
            (h.item.getattr("kind")?, minutes.call1((&h.item,))?)
        } else {
            (py.None().into_bound(py), py.None().into_bound(py))
        };
        for (ahead, e) in waiting.enumerate() {
            if holder.is_some() || e.phase != "queued" {
                out.set_item(
                    e.item.getattr("key")?,
                    obj!(py, "busy" => &kind, "minutes" => &estimate, "ahead" => ahead),
                )?;
            }
        }
    }
    Ok(out)
}
