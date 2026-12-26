//! Адреса локального посредника, подтверждённые результаты, состояние и файлы архива.
use crate::text::lines;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyInt, PyList, PySet};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;

#[pyfunction]
pub fn service_urls<'py>(counts: &Dict<'py>, proxy: &str) -> PyResult<Dict<'py>> {
    let services = PyDict::new(counts.py());
    for (kind, suffix) in [("asr", ""), ("remote", "/v1")] {
        let Some(count) = counts.get_item(kind)? else {
            continue;
        };
        let n = count
            .extract::<u8>()
            .ok()
            .filter(|n| *n <= 100 && count.is_exact_instance_of::<PyInt>())
            .ok_or_else(|| PyValueError::new_err("service count"))?;
        if n != 0 {
            let addresses = (0..n)
                .map(|i| format!("{proxy}/studio-{kind}/{i}{suffix}"))
                .collect::<Vec<_>>();
            services.set_item(kind, addresses.join(" "))?;
        }
    }
    Ok(services)
}

#[pyfunction]
pub fn finished_outputs<'py>(
    outputs: &Value<'py>,
    finished: &Dict<'py>,
    interrupted: bool,
) -> PyResult<(List<'py>, Dict<'py>)> {
    let files = PyList::empty(outputs.py());
    let downloads = PyDict::new(outputs.py());
    for item in outputs.try_iter()? {
        let (file, name): (Value, Value) = item?.extract()?;
        let entry = finished.get_item(file)?;
        if interrupted && entry.is_none() {
            continue;
        }
        files.append(&name)?;
        if let Some(archive) = entry.filter(|v| !v.is_none()) {
            downloads.set_item(name, archive)?;
        }
    }
    Ok((files, downloads))
}

#[pyfunction]
pub fn finish_media(
    status: &Dict<'_>,
    transfers: &List<'_>,
    files: &List<'_>,
    failed: bool,
    reason: &str,
    now: f64,
) -> PyResult<()> {
    let terminal = if reason == "cancelled" {
        "cancelled"
    } else if failed || !reason.is_empty() {
        "failed"
    } else {
        "done"
    };
    if status.contains("retry")? {
        status.del_item("retry")?;
    }
    if terminal == "done" {
        for item in transfers {
            for key in item.cast::<PyDict>()?.keys() {
                if !key.eq("name")? {
                    item.set_item(key, 100)?;
                }
            }
        }
        status.set_item("progress", 100)?;
        status.set_item("file_progress", 100)?;
    }
    status.set_item("state", terminal)?;
    status.set_item("finished", now)?;
    status.set_item("reason", reason)?;
    status.set_item("file_count", files.len())?;
    status.set_item("archive", files.len() > 1)?;
    status.set_item("files", files.get_slice(0, 100))
}

#[pyfunction]
pub fn result_archive<'py>(
    names: &List<'py>,
    changes: &List<'py>,
    assets: Option<&List<'py>>,
    indexed: Option<&Dict<'py>>,
) -> PyResult<Option<List<'py>>> {
    let py = names.py();
    let chosen = PySet::empty(py)?;
    let out = PyList::empty(py);
    for (i, name) in names.iter().enumerate() {
        if i >= changes.len() || !changes.get_item(i)?.eq("inherited")? {
            chosen.add(&name)?;
            if assets.is_none() {
                out.append((name, py.None()))?;
            }
        }
    }
    if chosen.is_empty() {
        return Ok(None);
    }
    if let Some(assets) = assets {
        let entries = indexed.ok_or_else(|| PyValueError::new_err("library"))?;
        for (name, id) in names.iter().zip(assets.iter()) {
            if entries.contains(&id)? && chosen.contains(&name)? {
                out.append((name, id))?;
            }
        }
    }
    Ok(Some(out))
}

#[pyfunction]
pub fn media_details<'py>(info: &Value<'py>) -> PyResult<Dict<'py>> {
    let py = info.py();
    let files = info.get_item("files")?.cast_into::<PyList>()?;
    let log = info.get_item("log")?;
    let rows = lines(log.extract()?).collect::<Vec<_>>();
    let results = PyList::empty(py);
    if let Some(ids) = info.cast::<PyDict>()?.get_item("assets")? {
        for (name, id) in files.iter().zip(ids.try_iter()?) {
            let id = id?;
            if id.is_truthy()? {
                results.append(obj!(py, "name" => name, "id" => id))?;
            }
        }
    }
    Ok(
        obj!(py, "files" => files, "log" => &rows[rows.len().saturating_sub(20)..], "results" => results),
    )
}
