//! Учет записей медиатеки и архивов без доступа к диску и базе.
use crate::archive::media_names;
use crate::text::trim;
use pyo3::exceptions::PyKeyError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

type Value<'py> = Bound<'py, PyAny>;
type List<'py> = Bound<'py, PyList>;
type Dict<'py> = Bound<'py, PyDict>;

#[pyfunction]
fn media_storage_path(
    uid: i64,
    mime: &str,
    ident: &str,
    now: f64,
    extensions: &Dict<'_>,
) -> PyResult<(String, String)> {
    let datetime = extensions.py().import("datetime")?;
    let utc = datetime.getattr("timezone")?.getattr("utc")?;
    let day = datetime
        .getattr("datetime")?
        .call_method1("fromtimestamp", (now, utc))?;
    let year = day.getattr("year")?.extract::<i32>()?;
    let month = day.getattr("month")?.extract::<u8>()?;
    let ext = extensions
        .get_item(mime)?
        .map(|s| s.extract::<String>())
        .transpose()?
        .unwrap_or_else(|| ".bin".to_owned());
    Ok((
        ident.to_owned(),
        format!("u{uid}/{year:04}/{month:02}/{ident}{ext}"),
    ))
}

#[pyfunction]
pub(super) fn media_purge_values<'py>(
    uid: &Value<'py>,
    rows: &Value<'py>,
    now: &Value<'py>,
) -> PyResult<List<'py>> {
    let values = PyList::empty(rows.py());
    for row in rows.try_iter()? {
        let row = row?;
        values.append((row.get_item(0)?, uid, row.get_item(1)?, now.call0()?))?;
    }
    Ok(values)
}

#[pyfunction]
pub(super) fn media_waiting_filter<'py>(
    uid: &Value<'py>,
    saving: &Value<'py>,
) -> PyResult<(String, List<'py>)> {
    let args = PyList::empty(uid.py());
    let mut clauses = Vec::new();
    if !uid.is_none() {
        args.append(uid)?;
        clauses.push("user_id = ?".to_owned());
    }
    let count = args.len();
    for ident in saving.try_iter()? {
        args.append(ident?)?;
    }
    if args.len() > count {
        let marks = vec!["?"; args.len() - count].join(", ");
        clauses.push(format!("media_id NOT IN ({marks})"));
    }
    let prefix = if clauses.is_empty() {
        String::new()
    } else {
        format!("WHERE {}", clauses.join(" AND "))
    };
    Ok((prefix, args))
}

#[pyfunction]
pub(super) fn media_orphan_batch<'py>(
    rows: &Value<'py>,
    saving: &Value<'py>,
    now: &Value<'py>,
) -> PyResult<(List<'py>, List<'py>, List<'py>)> {
    let py = rows.py();
    let queued = PyList::empty(py);
    let ids = PyList::empty(py);
    let files = PyList::empty(py);
    for row in rows.try_iter()? {
        let row = row?;
        let key = row.get_item("id")?;
        if saving.contains(&key)? {
            continue;
        }
        let path = row.get_item("rel_path")?;
        queued.append((&key, row.get_item("user_id")?, &path, now.call0()?))?;
        ids.append((&key,))?;
        files.append((key, path))?;
    }
    Ok((queued, ids, files))
}

#[pyfunction]
pub(super) fn media_archive_expire(archives: &Dict<'_>, now: f64, ttl: f64) -> PyResult<()> {
    let mut expired = Vec::new();
    for (key, value) in archives {
        if now - value.get_item(2)?.extract::<f64>()? > ttl {
            expired.push(key);
        }
    }
    for key in expired {
        archives.del_item(key)?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn media_archive_create<'py>(
    archives: &Dict<'py>,
    uid: &Value<'py>,
    token: &Value<'py>,
    rows: &List<'py>,
    now: f64,
    keep: usize,
) -> PyResult<Dict<'py>> {
    let ids = PyList::empty(archives.py());
    for row in rows {
        ids.append(row.get_item("id")?)?;
    }
    archives.set_item(token, (uid, ids, now))?;
    if keep > 0 {
        let mut owned = Vec::new();
        for (key, value) in archives {
            if value.get_item(0)?.eq(uid)? {
                owned.push(key);
            }
        }
        let count = owned.len().saturating_sub(keep);
        for key in owned.into_iter().take(count) {
            archives.del_item(key)?;
        }
    }
    Ok(obj!(archives.py(),"id"=>token,"files"=>rows.len()))
}

#[pyfunction]
pub(super) fn media_archive_get<'py>(
    archives: &Dict<'py>,
    uid: &Value<'py>,
    token: &Value<'py>,
    now: f64,
    ttl: f64,
) -> PyResult<Option<Value<'py>>> {
    if let Some(value) = archives.get_item(token)? {
        if value.get_item(0)?.eq(uid)? && now - value.get_item(2)?.extract::<f64>()? <= ttl {
            return Ok(Some(value.get_item(1)?));
        }
    }
    Ok(None)
}

#[pyfunction]
pub(super) fn media_archive_entries<'py>(
    rows: &List<'py>,
    directory: &Value<'py>,
) -> PyResult<(List<'py>, Dict<'py>)> {
    let py = rows.py();
    let entries = PyList::empty(py);
    let assets = PyDict::new(py);
    for (name, row) in media_names(rows)?.into_iter().zip(rows) {
        let path = directory.call_method1("joinpath", (row.get_item("rel_path")?,))?;
        let ids = if let Some(value) = assets.get_item(&path)? {
            value.cast_into::<PyList>()?
        } else {
            let ids = PyList::empty(py);
            assets.set_item(&path, &ids)?;
            ids
        };
        ids.append(row.get_item("id")?)?;
        entries.append((name, path, row.get_item("created")?))?;
    }
    Ok((entries, assets))
}

#[pyfunction]
pub(super) fn library_unpublished<'py>(
    entries: &Dict<'py>,
    previous: &Value<'py>,
) -> PyResult<Vec<Value<'py>>> {
    let mut ids = Vec::new();
    for (key, row) in entries {
        if !previous.contains(&key)? && !row.get_item("size")?.is_none() {
            ids.push(key);
        }
    }
    Ok(ids)
}

#[pyfunction]
pub(super) fn library_item<'py>(
    entries: &Dict<'py>,
    ident: &Value<'py>,
    folder: bool,
) -> PyResult<Value<'py>> {
    let item = entries.as_any().get_item(ident)?;
    if folder != item.get_item("size")?.is_none() {
        return Err(PyKeyError::new_err(ident.clone().unbind()));
    }
    Ok(item)
}

#[pyfunction]
pub(super) fn library_destination<'py>(
    job: &Dict<'py>,
    legacy: bool,
) -> PyResult<(String, Option<Value<'py>>)> {
    let mut destination = job
        .get_item("destination")?
        .map(|s| s.extract::<String>())
        .transpose()?
        .unwrap_or_default();
    destination = trim(&destination).to_owned();
    if legacy && (destination.starts_with('.') || destination.contains('\\')) {
        destination.clear();
    }
    let history = if legacy {
        let row = job.as_any();
        Some(
            (row.get_item("owner")?, row.get_item("kind")?, &destination)
                .into_pyobject(job.py())?
                .into_any(),
        )
    } else {
        None
    };
    Ok((destination, history))
}

#[pyfunction]
pub(super) fn library_committed(existing: &Value<'_>, entries: &Dict<'_>) -> PyResult<bool> {
    if !existing.is_truthy()? {
        return Ok(false);
    }
    for key in existing.try_iter()? {
        if !entries.contains(key?)? {
            return Ok(false);
        }
    }
    Ok(true)
}

#[pyfunction]
pub(super) fn library_transfers<'py>(
    prepared: &Dict<'py>,
    folder: &Value<'py>,
    ids: &Value<'py>,
    copies: &Value<'py>,
) -> PyResult<(List<'py>, List<'py>)> {
    let links = PyList::empty(folder.py());
    let names = PyList::empty(folder.py());
    for i in copies.try_iter()? {
        let i = i?;
        let source = prepared.as_any().get_item(&i)?.get_item(0)?;
        let target = folder.call_method1("joinpath", (ids.get_item(i)?,))?;
        names.append(target.getattr("name")?)?;
        links.append((source, target))?;
    }
    Ok((links, names))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(media_storage_path, m)?)?;
    m.add_function(wrap_pyfunction!(media_purge_values, m)?)?;
    m.add_function(wrap_pyfunction!(media_waiting_filter, m)?)?;
    m.add_function(wrap_pyfunction!(media_orphan_batch, m)?)?;
    m.add_function(wrap_pyfunction!(media_archive_expire, m)?)?;
    m.add_function(wrap_pyfunction!(media_archive_create, m)?)?;
    m.add_function(wrap_pyfunction!(media_archive_get, m)?)?;
    m.add_function(wrap_pyfunction!(media_archive_entries, m)?)?;
    m.add_function(wrap_pyfunction!(library_unpublished, m)?)?;
    m.add_function(wrap_pyfunction!(library_item, m)?)?;
    m.add_function(wrap_pyfunction!(library_destination, m)?)?;
    m.add_function(wrap_pyfunction!(library_committed, m)?)?;
    m.add_function(wrap_pyfunction!(library_transfers, m)?)?;
    Ok(())
}
