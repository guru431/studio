//! План выдачи диапазонов, очереди удаления и индекс публикаций медиатеки.
use crate::downloads::byte_range;
use crate::media_index::media_disposition;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet, PyString};
use std::collections::{HashMap, HashSet};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;

#[pyfunction]
pub fn media_usage<'py>(rows: &Value<'py>, kinds: &Value<'py>) -> PyResult<Dict<'py>> {
    let py = rows.py();
    let mut groups = HashMap::new();
    for row in rows.try_iter()? {
        let row = row?;
        groups.insert(
            row.get_item("kind")?.extract::<String>()?,
            (
                row.get_item("files")?.extract::<i64>()?,
                row.get_item("bytes")?.extract::<i64>()?,
            ),
        );
    }
    let cards = PyList::empty(py);
    let (mut count, mut size) = (0i128, 0i128);
    for kind in kinds.try_iter()? {
        let kind = kind?;
        let (files, bytes) = groups
            .get(kind.extract::<&str>()?)
            .copied()
            .unwrap_or_default();
        count += i128::from(files);
        size += i128::from(bytes);
        cards.append(obj!(py,"kind"=>kind,"files"=>files,"bytes"=>bytes))?;
    }
    Ok(obj!(py,"kinds"=>cards,"total"=>obj!(py,"files"=>count,"bytes"=>size)))
}

#[pyfunction]
pub fn media_unknown(
    columns: &Value<'_>,
    references: &Dict<'_>,
    exceptions: HashSet<(String, String)>,
) -> PyResult<Vec<String>> {
    let mut known = exceptions;
    for (table, names) in references {
        let table = table.extract::<&str>()?;
        for name in names.try_iter()? {
            known.insert((table.to_owned(), name?.extract()?));
        }
    }
    let mut unknown = Vec::new();
    for row in columns.try_iter()? {
        let row = row?;
        let key = (row.get_item(0)?.extract()?, row.get_item(1)?.extract()?);
        if !known.contains(&key) {
            unknown.push(format!("{}.{}", key.0, key.1));
        }
    }
    unknown.sort();
    Ok(unknown)
}

#[pyfunction]
pub fn media_pending<'py>(rows: &Value<'py>, saving: &Value<'py>) -> PyResult<List<'py>> {
    let out = PyList::empty(rows.py());
    for row in rows.try_iter()? {
        let row = row?;
        let id = row.get_item("media_id")?;
        if !saving.contains(&id)? {
            out.append((id, row.get_item("rel_path")?))?;
        }
    }
    Ok(out)
}

#[pyfunction]
pub fn media_purged<'py>(
    rows: &Value<'py>,
    failed: &Value<'py>,
) -> PyResult<(List<'py>, List<'py>)> {
    let py = rows.py();
    let missed = PySet::empty(py)?;
    for item in failed.try_iter()? {
        missed.add(item?.get_item(0)?)?;
    }
    let done = PyList::empty(py);
    for item in rows.try_iter()? {
        let id = item?.get_item(0)?;
        if !missed.contains(&id)? {
            done.append((id,))?;
        }
    }
    Ok((done, PyList::new(py, missed.iter().map(|id| (id,)))?))
}

#[pyfunction]
pub fn media_archive_rows<'py>(rows: &Value<'py>, ids: &Value<'py>) -> PyResult<List<'py>> {
    let py = rows.py();
    let index = PyDict::new(py);
    for row in rows.try_iter()? {
        let row = row?;
        index.set_item(row.get_item("id")?, row)?;
    }
    let ordered = PyList::empty(py);
    for key in ids.try_iter()? {
        if let Some(row) = index.get_item(key?)? {
            ordered.append(row)?;
        }
    }
    Ok(ordered)
}

#[pyfunction]
pub fn media_headers<'py>(
    row: &Value<'py>,
    filename: Option<&str>,
    download: bool,
    cache: &str,
) -> PyResult<Dict<'py>> {
    let headers = obj!(row.py(),"Accept-Ranges"=>"bytes","Cache-Control"=>cache,"X-Content-Type-Options"=>"nosniff");
    if download || filename.is_some() {
        let name = match filename {
            Some(s) if !s.is_empty() => media_disposition(s),
            _ => media_disposition(row.get_item("download_name")?.extract()?),
        };
        headers.set_item("Content-Disposition", name)?;
    }
    Ok(headers)
}

#[pyfunction]
pub fn media_range<'py>(
    py: Python<'py>,
    spec: Option<&str>,
    size: u64,
) -> PyResult<(u16, u64, u64, Dict<'py>)> {
    let span = spec.map(|s| byte_range(py, s, size)).transpose()?.flatten();
    let Some(span) = span else {
        return Ok((200, 0, size, obj!(py,"Content-Length"=>size.to_string())));
    };
    if span.eq("unsatisfiable")? {
        return Ok((
            416,
            0,
            0,
            obj!(py,"Content-Range"=>format!("bytes */{size}")),
        ));
    }
    let (start, end): (u64, u64) = span.extract()?;
    let length = end - start + 1;
    Ok((
        206,
        start,
        length,
        obj!(py,"Content-Range"=>format!("bytes {start}-{end}/{size}"),"Content-Length"=>length.to_string()),
    ))
}

#[pyfunction]
pub fn media_result_name<'py>(name: &Value<'py>) -> PyResult<Value<'py>> {
    let invalid = || PyValueError::new_err("invalid result name");
    if !name.is_instance_of::<PyString>()
        || !name.is_truthy()?
        || name.contains("\\")?
        || name
            .py()
            .import("pathlib")?
            .call_method1("PureWindowsPath", (name,))?
            .getattr("drive")?
            .is_truthy()?
        || name.contains("\0")?
    {
        return Err(invalid());
    }
    for part in name.call_method1("split", ("/",))?.try_iter()? {
        let part = part?;
        if !part.is_truthy()? || part.eq(".")? || part.eq("..")? {
            return Err(invalid());
        }
    }
    Ok(name.clone())
}

#[pyfunction]
pub fn library_unclaimed<'py>(entries: &Dict<'py>, names: &Value<'py>) -> PyResult<List<'py>> {
    let result = PyList::empty(entries.py());
    for name in names.try_iter()? {
        let name = name?;
        if name.extract::<&str>().is_ok_and(|s| {
            s.len() == 32
                && s.bytes()
                    .all(|b| b.is_ascii_digit() || matches!(b, b'a'..=b'f'))
        }) && !entries.contains(&name)?
        {
            result.append(name)?;
        }
    }
    Ok(result)
}

#[pyfunction]
pub fn library_previous<'py>(entries: &Dict<'py>) -> PyResult<Bound<'py, PySet>> {
    let previous = PySet::empty(entries.py())?;
    for (key, row) in entries {
        if !row.get_item("size")?.is_none() {
            previous.add(key)?;
        }
    }
    Ok(previous)
}

#[pyfunction]
pub fn library_legacy<'py>(entries: &Dict<'py>, prefix: &str) -> PyResult<List<'py>> {
    let result = PyList::empty(entries.py());
    for (key, item) in entries {
        if !item.get_item("size")?.is_none()
            && !item.contains("modified")?
            && item
                .get_item("path")?
                .call_method1("startswith", (prefix,))?
                .is_truthy()?
        {
            result.append((key, item))?;
        }
    }
    Ok(result)
}

#[pyfunction]
pub fn library_plan<'py>(
    names: &List<'py>,
    prepared: &Dict<'py>,
    destination: &str,
    changes: &List<'py>,
    previous: &Dict<'py>,
) -> PyResult<List<'py>> {
    let py = names.py();
    let path = py.import("pathlib")?.getattr("PurePosixPath")?;
    let files = PyList::empty(py);
    for (i, name) in names.iter().enumerate() {
        let Some(info) = prepared.get_item(i)? else {
            files.append(py.None())?;
            continue;
        };
        let old = if i < changes.len() && changes.get_item(i)?.eq("inherited")? {
            previous.get_item(&name)?
        } else {
            None
        };
        files.append((
            path.call1((destination, name))?,
            info.get_item(0)?,
            info.get_item(1)?,
            old,
        ))?;
    }
    Ok(files)
}

#[pyfunction]
pub fn library_downloaded<'py>(
    names: &List<'py>,
    ids: &List<'py>,
    downloads: &Dict<'py>,
) -> PyResult<List<'py>> {
    let py = names.py();
    let rows = PyList::empty(py);
    for (name, key) in names.iter().zip(ids.iter()) {
        if let Some(record) = downloads.get_item(name)? {
            let history = PyList::empty(py);
            for item in record.try_iter()? {
                history.append(item?)?;
            }
            history.append(key)?;
            rows.append(history)?;
        }
    }
    Ok(rows)
}
