//! Представление участников и ссылок. Состав доступного дерева определяет сервер.
use crate::gallery::fields;
use pyo3::exceptions::PyRecursionError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;

#[pyfunction]
pub fn project_link_entries<'py>(roots: &Value<'py>, children: &Value<'py>) -> PyResult<Dict<'py>> {
    walk_entries(roots, |key| children.call1((key,)))
}

pub(super) fn walk_entries<'py>(
    roots: &Value<'py>,
    children: impl Fn(Value<'py>) -> PyResult<Value<'py>>,
) -> PyResult<Dict<'py>> {
    let result = PyDict::new(roots.py());
    let folders = PySet::empty(roots.py())?;
    let mut path = String::new();
    let mut stack = vec![(roots.try_iter()?, 0)];
    while let Some((items, offset)) = stack.last_mut() {
        let Some(item) = items.next() else {
            stack.pop();
            continue;
        };
        path.truncate(*offset);
        let item = item?;
        let key = item.get_item(0)?;
        let mid = item.get_item(2)?;
        let file = mid.is_truthy()?;
        // В имени файла оставляем только папки ниже корня ссылки.
        if file || stack.len() > 1 {
            path.push_str(item.get_item(1)?.extract::<&str>()?);
        }
        if file {
            result.set_item(key, (&path, mid))?;
        } else {
            // Повреждённое дерево с циклом не должно заполнять стек обхода без ограничения.
            if folders.contains(&key)? {
                return Err(PyRecursionError::new_err("cyclic project folder"));
            }
            folders.add(&key)?;
            if stack.len() > 1 {
                path.push('/');
            }
            stack.push((children(key)?.try_iter()?, path.len()));
        }
    }
    Ok(result)
}

#[pyfunction]
pub fn project_link_logins<'py>(logins: &Value<'py>) -> PyResult<Bound<'py, PySet>> {
    let names = PySet::empty(logins.py())?;
    for login in logins.try_iter()? {
        let name = login?.call_method0("strip")?;
        if name.is_truthy()? {
            names.add(name.call_method0("casefold")?)?;
        }
    }
    Ok(names)
}

#[pyfunction]
pub fn project_link_card<'py>(
    key: &Value<'py>,
    name: &Value<'py>,
    expires: &Value<'py>,
    remaining: &Value<'py>,
    audience: &Value<'py>,
    created: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let py = key.py();
    Ok(
        obj!(py, "id" => key, "name" => name, "server" => "Studio", "url" => py.None(),
        "expires" => expires, "remaining" => remaining, "audience" => audience, "created" => created),
    )
}

#[pyfunction]
pub fn project_link_listing<'py>(
    name: &Value<'py>,
    expires: &Value<'py>,
    remaining: &Value<'py>,
    entries: &Dict<'py>,
) -> PyResult<Dict<'py>> {
    let py = entries.py();
    let items = PyList::empty(py);
    for (key, value) in entries {
        items.append(obj!(py, "id" => key, "name" => value.get_item(0)?))?;
    }
    Ok(obj!(py, "name" => name, "expires" => expires, "remaining" => remaining, "items" => items))
}

#[pyfunction]
pub fn project_members<'py>(rows: &Value<'py>) -> PyResult<Dict<'py>> {
    let items = PyList::empty(rows.py());
    for row in rows.try_iter()? {
        items.append(fields(
            &row?,
            &["id", "login", "disabled", "role", "expires"],
        )?)?;
    }
    Ok(obj!(rows.py(), "items" => items))
}
