//! «Мои файлы» после выбора доступных серверов и расшифровки имён.
use crate::{
    computers::flag,
    schema::{at, items},
    storage::{preview_kind, storage_entry, storage_listing, storage_name, storage_size},
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyInt, PyList, PySlice, PyString};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;

#[pyfunction]
pub fn personal_entry<'py>(
    reply: &Value<'py>,
    name: &Value<'py>,
    limit: usize,
) -> PyResult<Option<Dict<'py>>> {
    for row in items(at(reply, &["entries"])) {
        if let Some(key) = at(&row, &["name"]).and_then(|v| storage_name(&v, limit)) {
            if key.eq(name)? && !flag(&row, "dir") {
                return storage_entry(&row, name).map(Some);
            }
        }
    }
    Ok(None)
}

#[pyfunction]
pub fn personal_listing<'py>(
    reply: &Value<'py>,
    path: &str,
    limit: usize,
    maximum: usize,
    media: &Dict<'py>,
    text: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let listed = storage_listing(reply, path, limit, maximum)?;
    for entry in items(at(&listed, &["entries"])) {
        if !flag(&entry, "dir") {
            entry.set_item(
                "preview_kind",
                preview_kind(entry.get_item("name")?.extract()?, media, text)?,
            )?;
        }
    }
    Ok(listed)
}

#[pyfunction]
pub fn personal_servers<'py>(
    rows: &Value<'py>,
    chunk: &Value<'py>,
    local: bool,
    sections: &Value<'py>,
    found: &Value<'py>,
) -> PyResult<Bound<'py, PyList>> {
    let py = rows.py();
    let result = PyList::empty(py);
    for row in rows.try_iter()? {
        let row = row?;
        let files = row.get_item(3)?;
        let size = files.get_item("chunk")?;
        result.append(obj!(py, "sid" => row.get_item(0)?, "name" => row.get_item(1)?,
            "max_upload" => files.get_item("max_upload")?, "chunk" => if size.gt(chunk)? { chunk } else { &size },
            "protected" => row.get_item(2)?.is_truthy()?))?;
    }
    if local {
        let studio = obj!(py, "sid" => 0, "name" => "Студия", "local" => true);
        if !found.is_none() {
            let selected = PyList::empty(py);
            for section in sections.try_iter()? {
                let section = section?;
                if found.contains(&section)? {
                    selected.append(section)?;
                }
            }
            studio.set_item("sections", selected)?;
        }
        result.append(studio)?;
    }
    Ok(result)
}

fn reply_size<'py>(item: &Value<'py>) -> PyResult<Value<'py>> {
    storage_size(&at(item, &["size"]).unwrap_or_else(|| item.py().None().into_bound(item.py())))
}

#[pyfunction]
pub fn personal_trash<'py>(reply: &Value<'py>, maximum: usize) -> PyResult<Bound<'py, PyList>> {
    let py = reply.py();
    let result = PyList::empty(py);
    for item in items(Some(reply.clone())).take(maximum) {
        let Some(id) = at(&item, &["id"]) else {
            continue;
        };
        let Ok(key) = id.extract::<&str>() else {
            continue;
        };
        if key.len() != 32 || !key.bytes().all(|c| matches!(c, b'0'..=b'9' | b'a'..=b'f')) {
            continue;
        }
        if let Some(path) = at(&item, &["path"]).filter(|s| s.is_instance_of::<PyString>()) {
            result.append(obj!(py, "id" => id, "path" => path, "deleted" => at(&item, &["deleted"]), "size" => reply_size(&item)?))?;
        }
    }
    Ok(result)
}

#[pyfunction]
pub fn personal_zip<'py>(
    path: &str,
    exclude: &Bound<'py, PyList>,
    limit: usize,
) -> PyResult<(Dict<'py>, String)> {
    let data = obj!(exclude.py(), "path" => path);
    for name in exclude.iter() {
        if storage_name(&name, limit).is_none() || name.eq(".")? || name.eq("..")? {
            return Err(PyValueError::new_err("name"));
        }
    }
    if !exclude.is_empty() {
        data.set_item("exclude", exclude)?;
    }
    let name = path
        .rsplit('/')
        .next()
        .filter(|s| !s.is_empty())
        .unwrap_or("files");
    Ok((data, format!("{name}.zip")))
}

#[pyfunction]
pub fn personal_range(py: Python<'_>, header: &str, chunk: u64) -> PyResult<(u64, u64)> {
    if header == "bytes */0" {
        return Ok((0, 0));
    }
    let bad_format = || PyValueError::new_err("format");
    let (start, rest) = header
        .strip_prefix("bytes ")
        .and_then(|s| s.split_once('-'))
        .ok_or_else(bad_format)?;
    let (end, total) = rest.split_once('/').ok_or_else(bad_format)?;
    let number = |part: &str| -> PyResult<u64> {
        if !(1..=15).contains(&part.chars().count()) {
            return Err(bad_format());
        }
        if part.bytes().all(|c| c.is_ascii_digit()) {
            return part.parse().map_err(|_| bad_format());
        }
        // Python \d accepts all Unicode decimal digits.
        let value = PyString::new(py, part);
        if !value.call_method0("isdecimal")?.is_truthy()? {
            return Err(bad_format());
        }
        py.get_type::<PyInt>().call1((value,))?.extract()
    };
    let (start, end, total) = (number(start)?, number(end)?, number(total)?);
    if start > end || end >= total {
        return Err(PyValueError::new_err("range"));
    }
    let length = end - start + 1;
    if length > chunk {
        return Err(PyValueError::new_err("limit"));
    }
    Ok((length, total))
}

#[pyfunction]
pub fn personal_upload<'py>(reply: &Value<'py>) -> PyResult<Dict<'py>> {
    Ok(obj!(reply.py(), "done" => flag(reply, "done"), "size" => reply_size(reply)?))
}

#[pyfunction]
pub fn personal_preview_name(
    name: &str,
    force_text: bool,
    media: &Dict<'_>,
    text: &Value<'_>,
) -> PyResult<String> {
    let lower = name.to_lowercase();
    if lower.ends_with(".srt")
        || lower.ends_with(".vtt")
        || (force_text && preview_kind(name, media, text)? != "text")
    {
        Ok(format!("{name}.txt"))
    } else {
        Ok(name.into())
    }
}

#[pyfunction]
pub fn personal_preview_text<'py>(kind: &str, text: &Value<'py>) -> PyResult<Value<'py>> {
    let py = text.py();
    match kind {
        "svg" => PyString::new(
            py,
            "<!doctype html><meta charset=\"utf-8\"><body style=\"margin:0\">",
        )
        .add(text),
        "text" => text.get_item(PySlice::new(py, 0, 60_000, 1)),
        _ => Ok(text.clone()),
    }
}

#[pyfunction]
pub fn personal_link_card<'py>(
    key: &Value<'py>,
    sid: &Value<'py>,
    server: &Value<'py>,
    name: &Value<'py>,
    size: &Value<'py>,
    created: &Value<'py>,
    expires: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let py = key.py();
    let empty = PyString::new(py, "");
    Ok(obj!(py, "id" => key, "sid" => sid, "server" => server,
        "name" => if name.is_truthy()? { name } else { empty.as_any() },
        "size" => size, "created" => created, "expires" => expires))
}
