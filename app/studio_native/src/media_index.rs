//! Изменения индекса медиатеки. Файлы, UUID и атомарная запись индекса остаются у сервера.
use crate::downloads::library_move;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};
use std::collections::HashMap;
use std::fmt::Write;

type Dict<'py> = Bound<'py, PyDict>;
type Value<'py> = Bound<'py, PyAny>;

#[pyfunction]
pub fn library_publish<'py>(
    entries: &Dict<'py>,
    files: &Bound<'py, PyList>,
    created: &Value<'py>,
    mut free: Option<u64>,
    create: &Value<'py>,
) -> PyResult<(Bound<'py, PyList>, Vec<usize>)> {
    let py = entries.py();
    let mut paths = HashMap::new();
    for (_, item) in entries {
        paths.insert(
            item.get_item("path")?.extract::<String>()?,
            item.get_item("size")?.is_none(),
        );
    }
    let ids = PyList::empty(py);
    let mut copies = Vec::new();
    // У повторяющихся имён занятые номера не освобождаются до конца публикации.
    let mut counters = HashMap::new();
    for (index, file) in files.iter().enumerate() {
        if file.is_none() {
            ids.append(py.None())?;
            continue;
        }
        let (relative, size, modified, previous): (Value, u64, Value, Value) = file.extract()?;
        let parts = relative.getattr("parts")?.extract::<Vec<String>>()?;
        let mut prefix = String::new();
        for part in parts.iter().take(parts.len().saturating_sub(1)) {
            prefix.push_str(part);
            match paths.get(&prefix) {
                Some(false) => return Err(PyValueError::new_err("conflict")),
                Some(true) => (),
                None => {
                    create.call1((entries, &prefix, py.None(), created))?;
                    paths.insert(prefix.clone(), true);
                }
            }
            prefix.push('/');
        }
        if entries.contains(&previous)? {
            ids.append(previous)?;
            continue;
        }
        if let Some(remaining) = &mut free {
            *remaining = remaining
                .checked_sub(size)
                .ok_or_else(|| PyValueError::new_err("quota"))?;
        }
        let mut target = format!("{prefix}{}", relative.getattr("name")?.extract::<&str>()?);
        if paths.contains_key(&target) {
            let n = counters.entry(target).or_insert(1usize);
            let stem = relative.getattr("stem")?.extract::<String>()?;
            let suffix = relative.getattr("suffix")?.extract::<String>()?;
            loop {
                *n += 1;
                target = format!("{prefix}{stem} ({n}){suffix}");
                if !paths.contains_key(&target) {
                    break;
                }
            }
        }
        let id = create.call1((entries, &target, size, created))?;
        entries
            .as_any()
            .get_item(&id)?
            .set_item("modified", modified)?;
        paths.insert(target, false);
        ids.append(id)?;
        copies.push(index);
    }
    Ok((ids, copies))
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub fn library_change<'py>(
    entries: &Dict<'py>,
    batch: Option<&Dict<'py>>,
    action: &str,
    parent: &str,
    prefix: &str,
    old: &str,
    name: &str,
    now: &Value<'py>,
    create: &Value<'py>,
) -> PyResult<Option<Value<'py>>> {
    if !parent.is_empty() && action != "delete" {
        entries
            .as_any()
            .get_item(parent)?
            .set_item("modified", now)?;
    }
    if action == "mkdir" {
        let path = format!("{prefix}{name}");
        for (_, row) in entries {
            if row.get_item("path")?.eq(&path)? {
                return Err(PyValueError::new_err("conflict"));
            }
        }
        return create
            .call1((entries, path, entries.py().None(), now))
            .map(Some);
    }
    let batch = batch.ok_or_else(|| PyValueError::new_err("selection"))?;
    if !old.is_empty() {
        for (_, row) in entries {
            if row.get_item("path")?.eq(old)? {
                row.set_item("modified", now)?;
                break;
            }
        }
    }
    match action {
        "move" => {
            for (key, path) in library_move(entries, batch, parent, prefix, old)? {
                batch.as_any().get_item(key)?.set_item("path", path)?;
            }
        }
        "delete" => {
            for (key, _) in batch {
                entries.del_item(key)?;
            }
        }
        _ => return Err(PyValueError::new_err(action.to_owned())),
    }
    Ok(None)
}

#[pyfunction]
pub fn library_archive<'py>(batch: &Dict<'py>, parent: &str) -> PyResult<Bound<'py, PyList>> {
    let mut prefix = parent.to_owned();
    if !prefix.is_empty() {
        prefix.push('/');
    }
    let out = PyList::empty(batch.py());
    for (key, row) in batch {
        let path = row.get_item("path")?;
        let path = path.extract::<&str>()?;
        let mut name = path.strip_prefix(&prefix).unwrap_or(path).to_owned();
        let folder = row.get_item("size")?.is_none();
        if folder {
            name.push('/');
        }
        out.append((name, (!folder).then_some(key), row.get_item("created")?))?;
    }
    Ok(out)
}

#[pyfunction]
pub fn completed_downloads<'py>(
    previous: &Bound<'py, PyList>,
    current: &Bound<'py, PyList>,
    entries: &Dict<'py>,
) -> PyResult<Bound<'py, PyList>> {
    let py = entries.py();
    let completed = PyDict::new(py);
    for row in previous.iter().chain(current.iter()) {
        let [index, video, asset]: [Value; 3] = row.extract()?;
        if entries.contains(&asset)? {
            completed.set_item((index, video), asset)?;
        }
    }
    let out = PyList::empty(py);
    for (pair, asset) in completed {
        out.append(PyList::new(
            py,
            [pair.get_item(0)?, pair.get_item(1)?, asset],
        )?)?;
    }
    Ok(out)
}

/// ASCII-замена в `filename` (без кавычек, `\` и управляющих), полное имя — в `filename*` (RFC 5987).
#[pyfunction]
pub fn media_disposition(name: &str) -> String {
    let mut plain: String = name
        .chars()
        .map(|ch| match ch {
            '"' | '\\' => '_',
            ' '..='~' => ch,
            _ => '_',
        })
        .collect();
    if plain.is_empty() {
        plain.push_str("file");
    }
    let mut result = format!("attachment; filename=\"{plain}\"");
    if name != plain {
        result.push_str("; filename*=UTF-8''");
        for byte in name.bytes() {
            if byte.is_ascii_alphanumeric() || b"-_.~".contains(&byte) {
                result.push(char::from(byte));
            } else {
                write!(result, "%{byte:02X}").unwrap();
            }
        }
    }
    result
}
