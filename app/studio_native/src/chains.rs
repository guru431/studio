//! Снимки цепочек и восстановление прежних записей галереи по идентификаторам.
use crate::gallery::fields;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet};
type Value<'py> = Bound<'py, PyAny>;
type List<'py> = Bound<'py, PyList>;

fn snapshot<'py>(row: &Value<'py>, keys: &[&str]) -> PyResult<Option<List<'py>>> {
    let raw = row.get_item("chain")?;
    if raw.is_none() {
        return Ok(None);
    }
    let list = row
        .py()
        .import("json")?
        .call_method1("loads", (raw,))?
        .cast_into::<PyList>()?;
    let last = list.as_any().get_item(-1)?.cast_into::<PyDict>()?;
    for &key in keys {
        last.set_item(key, row.get_item(key)?)?;
    }
    Ok(Some(list))
}

#[pyfunction]
pub fn image_chain<'py>(
    row: &Value<'py>,
    lookup: &Value<'py>,
    limit: usize,
) -> PyResult<List<'py>> {
    let py = row.py();
    let mut row = row.clone();
    let mut tail = Vec::new();
    let seen = PySet::empty(py)?;
    let prefix = loop {
        if let Some(saved) = snapshot(&row, &["media_id", "seed"])? {
            break saved;
        }
        let step = fields(
            &row,
            &[
                "model", "prompt", "size", "seed", "strength", "created", "media_id",
            ],
        )?;
        let source = row.get_item("source_media_id")?;
        let kind = if row.get_item("mask_media_id")?.is_truthy()? {
            "brush"
        } else if source.is_truthy()? {
            "edit"
        } else {
            "generation"
        };
        step.set_item("kind", kind)?;
        step.set_item("image_id", row.get_item("id")?)?;
        tail.push(step);
        seen.add(row.get_item("id")?)?;
        if source.is_none() || tail.len() >= limit {
            break PyList::empty(py);
        }
        row = lookup.call1((&source,))?;
        if row.is_none() {
            break PyList::new(py, [obj!(py, "kind" => "upload", "media_id" => source)])?;
        }
        if seen.contains(row.get_item("id")?)? {
            break PyList::empty(py);
        }
    };
    for step in tail.into_iter().rev() {
        prefix.append(step)?;
    }
    Ok(prefix)
}

#[pyfunction]
pub fn video_chain<'py>(row: &Value<'py>, source: &Value<'py>) -> PyResult<List<'py>> {
    if let Some(saved) = snapshot(row, &["media_id", "prompt", "prompt_source"])? {
        return Ok(saved);
    }
    let step = fields(
        row,
        &[
            "prompt",
            "prompt_source",
            "seconds",
            "quality",
            "created",
            "media_id",
        ],
    )?;
    step.set_item("kind", "video")?;
    step.set_item("video_id", row.get_item("id")?)?;
    let prefix = source
        .call1((row.get_item("source_media_id")?,))?
        .cast_into::<PyList>()?;
    let out = prefix.get_slice(0, prefix.len());
    out.append(step)?;
    Ok(out)
}

#[pyfunction]
pub fn video_counts<'py>(
    rows: &Value<'py>,
    parents: &Bound<'py, PyDict>,
    lookup: &Value<'py>,
    limit: usize,
) -> PyResult<Bound<'py, PyDict>> {
    let py = rows.py();
    let counts = PyDict::new(py);
    let load = py.import("json")?.getattr("loads")?;
    for row in rows.try_iter()? {
        let row = row?;
        let saved = row.get_item("chain")?;
        if !saved.is_none() {
            counts.set_item(row.get_item("id")?, load.call1((saved,))?.len()?)?;
            continue;
        }
        let mut count = 1;
        let mut source = row.get_item("source_media_id")?;
        let seen = PySet::empty(py)?;
        while !source.is_none() {
            let Some(parent) = parents.get_item(&source)? else {
                count += lookup.call1((source,))?.len()?;
                break;
            };
            let id = parent.get_item("id")?;
            if seen.contains(&id)? {
                break;
            }
            if let Some(steps) = parent.get_item("steps")?.extract::<Option<usize>>()? {
                count += steps;
                break;
            }
            count += 1;
            seen.add(id)?;
            if seen.len() >= limit {
                break;
            }
            source = parent.get_item("source_media_id")?;
        }
        counts.set_item(row.get_item("id")?, count)?;
    }
    Ok(counts)
}
