//! Имена файлов, конфликты импорта и представление доступной части дерева проекта.
use crate::text::trim;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};
use regex::Regex;
use std::collections::{HashMap, HashSet};
use std::sync::LazyLock;

type Value<'py> = Bound<'py, PyAny>;

fn unsafe_char(c: char) -> bool {
    c.is_control() || "<>:\"/\\|?*".contains(c)
}

fn reserved(name: &str) -> bool {
    static DEVICE: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r"(?i)^(?:con|prn|aux|nul|com[1-9¹²³]|lpt[1-9¹²³])(?:\.|$)").unwrap()
    });
    DEVICE.is_match(name)
}

// На входе NFC. Имена, указанные пользователем, проверяем без подмены символов.
fn valid(name: &str, limit: usize) -> bool {
    !name.is_empty()
        && !name.ends_with('.')
        && name.chars().count() <= limit
        && !name.chars().any(unsafe_char)
        && !reserved(name)
}

#[pyfunction]
pub fn project_name(raw: &str, limit: usize, source: bool) -> Option<String> {
    if !source {
        let name = trim(raw);
        return valid(name, limit).then(|| name.to_owned());
    }
    let safe = raw.replace(unsafe_char, "_");
    let name = safe
        .trim_matches([' ', '.'])
        .chars()
        .take(limit)
        .collect::<String>();
    let name = name.trim_end_matches([' ', '.']);
    Some(if name.is_empty() {
        "file".to_owned()
    } else if reserved(name) {
        std::iter::once('_')
            .chain(name.chars())
            .take(limit)
            .collect()
    } else {
        name.to_owned()
    })
}

fn key(py: Python<'_>, name: &str) -> PyResult<String> {
    PyString::new(py, name).call_method0("casefold")?.extract()
}

#[pyfunction]
pub fn available_project_name(
    name: &str,
    names: &Value<'_>,
    limit: usize,
) -> PyResult<Option<String>> {
    let (stem, extension) = name
        .rfind('.')
        .filter(|&i| i > 0 && name[i + 1..].chars().count() <= 24)
        .map_or((name, ""), |i| name.split_at(i));
    for n in 2..=names.len()? + 1 {
        let suffix = format!(" ({n}){extension}");
        let mut candidate = stem
            .chars()
            .take(limit.saturating_sub(suffix.chars().count()))
            .collect::<String>();
        candidate.push_str(&suffix);
        if !names.contains(key(names.py(), &candidate)?)? {
            return Ok(Some(candidate));
        }
    }
    Ok(None)
}

// Не запрашиваем всё дерево. Читаем каждую встреченную существующую папку один раз.
#[pyfunction]
pub fn project_import<'py>(
    files: &Value<'py>,
    root: Option<String>,
    children: &Value<'py>,
    depth: i32,
    limit: usize,
    maximum: u64,
) -> PyResult<Vec<Option<&'static str>>> {
    let py = files.py();
    let rows = files.try_iter()?.map(|file| {
        let file = file?;
        Ok((file.get_item(0)?.extract::<String>()?, file.get_item(1)?))
    });
    project_import_by(
        py,
        rows,
        root,
        |parent| children.call1((parent,)),
        depth,
        limit,
        maximum,
    )
}

pub(super) fn project_import_by<'py>(
    py: Python<'py>,
    files: impl Iterator<Item = PyResult<(String, Value<'py>)>>,
    root: Option<String>,
    children: impl Fn(Option<String>) -> PyResult<Value<'py>>,
    depth: i32,
    limit: usize,
    maximum: u64,
) -> PyResult<Vec<Option<&'static str>>> {
    let mut existing = HashMap::new();
    let mut planned = HashMap::new();
    let mut issues = Vec::new();
    'file: for file in files {
        let (path, size) = file?;
        let mut parts = Vec::new();
        for part in path.split('/').map(trim) {
            if parts.len() as i32 > depth || !valid(part, limit) {
                issues.push(Some("invalid"));
                continue 'file;
            }
            parts.push(key(py, part)?);
        }
        if size.gt(maximum)? {
            issues.push(Some("too_large"));
            continue;
        }
        let mut folder = Some(root.clone());
        let mut prefix = String::new();
        let mut paths = Vec::with_capacity(parts.len());
        for (i, part) in parts.iter().enumerate() {
            let last = i + 1 == parts.len();
            prefix.push('/');
            prefix.push_str(part);
            if let Some(parent) = folder.take() {
                if !existing.contains_key(&parent) {
                    let mut entries = HashMap::new();
                    for row in children(parent.clone())?.try_iter()? {
                        let row = row?;
                        entries.insert(
                            row.get_item("name_key")?.extract::<String>()?,
                            (
                                row.get_item("id")?.extract::<String>()?,
                                !row.get_item("media_id")?.is_none(),
                            ),
                        );
                    }
                    existing.insert(parent.clone(), entries);
                }
                if let Some((id, is_file)) = existing[&parent].get(part) {
                    if last || *is_file {
                        issues.push(Some("exists"));
                        continue 'file;
                    }
                    folder = Some(Some(id.clone()));
                }
            }
            if planned.get(&prefix).is_some_and(|&file| last || file) {
                issues.push(Some("exists"));
                continue 'file;
            }
            paths.push((prefix.clone(), last));
        }
        planned.extend(paths);
        issues.push(None);
    }
    Ok(issues)
}

#[pyfunction]
pub fn project_preview<'py>(rows: &Value<'py>, names: &Value<'py>) -> PyResult<Bound<'py, PyList>> {
    let py = rows.py();
    let mut children = HashMap::<Option<String>, Vec<_>>::new();
    for row in rows.try_iter()? {
        let row = row?;
        children
            .entry(row.get_item("parent_id")?.extract()?)
            .or_default()
            .push(row);
    }
    let result = PyList::empty(py);
    let mut stack = vec![(
        String::new(),
        children.remove(&None).unwrap_or_default().into_iter(),
    )];
    while let Some((prefix, items)) = stack.last_mut() {
        let Some(row) = items.next() else {
            stack.pop();
            continue;
        };
        let mut path = prefix.clone();
        path.push_str(row.get_item("name")?.extract::<&str>()?);
        let folder = row.get_item("media_id")?.is_none();
        if folder {
            path.push('/');
        }
        result.append(obj!(py, "path" => &path, "dir" => folder))?;
        if folder {
            let id = row.get_item("id")?.extract::<String>()?;
            if let Some(branch) = children.remove(&Some(id)) {
                stack.push((path, branch.into_iter()));
            }
        }
    }
    for name in names.try_iter()? {
        result.append(obj!(py, "path" => name?, "dir" => false, "from_chat" => true))?;
    }
    Ok(result)
}

#[pyfunction]
pub fn project_totals<'py>(
    folders: Vec<String>,
    rows: &Value<'py>,
    hidden: &Value<'py>,
) -> PyResult<Bound<'py, PyDict>> {
    let py = rows.py();
    let mut totals: HashMap<_, _> = folders
        .iter()
        .map(|id| (id.as_str(), (0u128, 0usize, 0usize)))
        .collect();
    let filtered = hidden.is_truthy()?;
    let folder_key = pyo3::intern!(py, "folder");
    let media_key = pyo3::intern!(py, "media_id");
    let size_key = pyo3::intern!(py, "size");
    for row in rows.try_iter()? {
        let row = row?;
        let folder = row.get_item(folder_key)?;
        let Some((size, files, dirs)) = totals.get_mut(folder.extract::<&str>()?) else {
            continue;
        };
        let mid = row.get_item(media_key)?;
        if mid.is_none() {
            *dirs += 1;
        } else if let Some(n) = row.get_item(size_key)?.extract::<Option<u64>>()? {
            if !filtered || !hidden.contains((row.get_item("user_id")?, mid))? {
                *size += u128::from(n);
                *files += 1;
            }
        }
    }
    let result = PyDict::new(py);
    for id in &folders {
        let (size, files, dirs) = totals[id.as_str()];
        result.set_item(
            id,
            obj!(py, "size" => size, "files" => files, "folders" => dirs),
        )?;
    }
    Ok(result)
}

#[pyfunction]
pub fn project_index<'py>(
    rows: &Value<'py>,
    maximum: u64,
    extensions: HashSet<String>,
) -> PyResult<Bound<'py, PyDict>> {
    count_index(rows, maximum, extensions, |_| Ok(true))
}

pub(super) fn count_index<'py>(
    rows: &Value<'py>,
    maximum: u64,
    extensions: HashSet<String>,
    include: impl Fn(&Value<'py>) -> PyResult<bool>,
) -> PyResult<Bound<'py, PyDict>> {
    let py = rows.py();
    let (mut pending, mut failed, mut unsupported, mut empty) = (0usize, 0usize, 0usize, 0usize);
    for row in rows.try_iter()? {
        let row = row?;
        if !include(&row)? {
            continue;
        }
        let size = row.get_item(3)?.extract::<u64>()?;
        let name = row.get_item(1)?.extract::<String>()?.to_lowercase();
        let suffix = name.rfind('.').filter(|&i| i > 0).map(|i| &name[i..]);
        if size > maximum || !suffix.is_some_and(|s| extensions.contains(s)) {
            unsupported += 1;
        } else if row.get_item(4)?.is_none() && size != 0 {
            if row.get_item(6)?.is_truthy()? {
                failed += 1;
            } else {
                pending += 1;
            }
        } else if size == 0 || row.get_item(5)?.is_truthy()? {
            empty += 1;
        }
    }
    Ok(
        obj!(py, "pending" => pending, "failed" => failed, "unsupported" => unsupported, "empty" => empty),
    )
}

#[pyfunction]
pub fn project_reparent<'py>(rows: &Value<'py>, owner: i64) -> PyResult<Bound<'py, PyList>> {
    let mut parents = HashMap::new();
    for row in rows.try_iter()? {
        let row = row?;
        parents.insert(
            row.get_item("id")?.extract::<String>()?,
            (
                row.get_item("user_id")?.eq(owner)?,
                row.get_item("parent_id")?.extract::<Option<String>>()?,
            ),
        );
    }
    let result = PyList::empty(rows.py());
    for row in rows.try_iter()? {
        let row = row?;
        if row.get_item("user_id")?.eq(owner)? {
            continue;
        }
        let parent = row.get_item("parent_id")?.extract::<Option<String>>()?;
        let Some((true, mut target)) = parent.as_ref().and_then(|id| parents.get(id)).cloned()
        else {
            continue;
        };
        while let Some(id) = target.as_ref() {
            match parents.get(id) {
                Some((true, next)) => target = next.clone(),
                Some((false, _)) => break,
                None => target = None,
            }
        }
        result.append((row, target))?;
    }
    Ok(result)
}
