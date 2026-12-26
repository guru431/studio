//! Представление библиотек и добавление недостающих навыков и ролей.
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};
use std::collections::HashSet;

type Value<'py> = Bound<'py, PyAny>;
type List<'py> = Bound<'py, PyList>;
type Batches = (Vec<String>, Vec<String>, Vec<String>);

fn library<'py>(rows: &Value<'py>, defaults: bool, skill: bool, text: bool) -> PyResult<List<'py>> {
    let py = rows.py();
    let mut fields = vec!["id", "name"];
    if skill {
        fields.extend(["description", "scope"]);
    } else {
        fields.extend(["created", "updated"]);
    }
    if !skill || text || defaults {
        fields.push("text");
    }
    if !skill || defaults {
        fields.push("position");
    }
    if defaults {
        fields.extend(["lang", "builtin"]);
    } else {
        fields.push("origin");
    }
    let out = PyList::empty(py);
    for row in rows.try_iter()? {
        let row = row?;
        let item = PyDict::new(py);
        for &field in &fields {
            item.set_item(field, row.get_item(field)?)?;
        }
        if skill {
            for field in ["quick", "parts"] {
                item.set_item(field, row.get_item(field)?.is_truthy()?)?;
            }
        }
        out.append(item)?;
    }
    Ok(out)
}

#[pyfunction]
pub fn skill_rows<'py>(rows: &Value<'py>, defaults: bool, text: bool) -> PyResult<List<'py>> {
    library(rows, defaults, true, text)
}

#[pyfunction]
pub fn role_rows<'py>(rows: &Value<'py>, defaults: bool) -> PyResult<List<'py>> {
    library(rows, defaults, false, true)
}

#[pyfunction]
pub fn role_copies<'py>(rows: &Value<'py>, skip: &Value<'py>, room: isize) -> PyResult<List<'py>> {
    let out = PyList::empty(rows.py());
    for row in rows.try_iter()? {
        let row = row?;
        if out.len() as isize >= room {
            break;
        }
        if !skip.contains(row.get_item("id")?)? {
            out.append(row)?;
        }
    }
    Ok(out)
}

#[pyfunction]
pub fn skill_defaults<'py>(
    rows: &Value<'py>,
    skip: &Value<'py>,
    quick: bool,
    names: &Value<'py>,
    only: &Value<'py>,
) -> PyResult<List<'py>> {
    let out = PyList::empty(rows.py());
    for row in rows.try_iter()? {
        let row = row?;
        let origin = row.get_item("builtin")?;
        let key = if origin.is_truthy()? {
            origin.extract::<String>()?
        } else {
            format!("default-{}", row.get_item("id")?)
        };
        let button = row.get_item("quick")?;
        if skip.contains(&key)? || (!quick && button.is_truthy()?) {
            continue;
        }
        let name = row.get_item("name")?;
        let scope = row.get_item("scope")?;
        if !only.is_none()
            && (!only.contains(&key)?
                || !button.is_truthy()?
                || scope.eq("chat")?
                || names.contains(&name)?)
        {
            continue;
        }
        out.append((
            key,
            name,
            row.get_item("description")?,
            row.get_item("text")?,
            scope,
            button,
            row.get_item("parts")?,
        ))?;
    }
    Ok(out)
}

#[pyfunction]
pub fn skill_extension(
    rows: &List<'_>,
    version: &str,
    legacy: bool,
    original: &Value<'_>,
    titles: &Bound<'_, PyDict>,
    batches: Batches,
) -> PyResult<Option<(String, Vec<String>)>> {
    let (first, second, fourth) = batches;
    let mut buttons = Vec::new();
    let mut keys = HashSet::new();
    let mut names = HashSet::new();
    for row in rows {
        names.insert(row.getattr("name")?.extract::<String>()?);
        if row.getattr("quick")?.is_truthy()? && !row.getattr("scope")?.eq("chat")? {
            if let Some(key) = row.getattr("key")?.extract::<Option<String>>()? {
                keys.insert(key);
            }
            buttons.push(row);
        }
    }
    let added = if buttons.len() == first.len() + second.len()
        || first.iter().chain(&second).all(|key| keys.contains(key))
    {
        fourth
    } else if matches!(version, "1" | "2") && buttons.len() == first.len() {
        // Версия 2 уже добавляла кнопки. После ручного удаления не возвращаем.
        if (version == "2" && !legacy && original.contains(PyTuple::new(rows.py(), buttons)?)?)
            || second.iter().chain(&fourth).any(|key| keys.contains(key))
        {
            return Ok(None);
        }
        second.into_iter().chain(fourth).collect()
    } else {
        return Ok(None);
    };
    let mut best = None;
    for (lang, words) in titles {
        let words = words.extract::<HashSet<String>>()?;
        let count = words.intersection(&names).count();
        if best.as_ref().is_none_or(|(n, _)| count > *n) {
            best = Some((count, lang.extract::<String>()?));
        }
    }
    Ok(best.map(|(_, lang)| (lang, added)))
}

#[pyfunction]
pub fn skill_legacy<'py>(
    actions: &List<'py>,
    defaults: &List<'py>,
    batches: Batches,
) -> PyResult<(List<'py>, Vec<String>)> {
    let (first, second, fourth) = batches;
    let rows = PyList::empty(actions.py());
    let mut keys = HashSet::new();
    for action in actions {
        let text = action.get_item("text")?;
        let mut origin = None;
        for (key, known) in first
            .iter()
            .chain(&second)
            .chain(&fourth)
            .zip(defaults.iter())
        {
            if known.get_item("text")?.eq(&text)? {
                origin = Some(key);
                keys.insert(key);
                break;
            }
        }
        rows.append((origin, action.get_item("title")?, "", text, "agents", 1, 0))?;
    }
    let added = if first.iter().all(|key| keys.contains(key)) || rows.len() == first.len() {
        second.into_iter().chain(fourth).collect()
    } else if rows.len() == first.len() + second.len() {
        fourth
    } else {
        Vec::new()
    };
    Ok((rows, added))
}
