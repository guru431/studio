//! Фрагменты правок из ответов CLI. Содержимое локальных файлов не запрашиваем.
use super::*;

const CHARS: isize = 12000;
const FILES: usize = 8;

#[pyfunction(signature=(path, *, before=None, after=None, patch=None))]
fn diff_change<'py>(
    path: &Bound<'py, PyAny>,
    before: Option<&Bound<'py, PyAny>>,
    after: Option<&Bound<'py, PyAny>>,
    patch: Option<&Bound<'py, PyAny>>,
) -> PyResult<Option<Bound<'py, PyDict>>> {
    if !path.is_instance_of::<PyString>() || !path.is_truthy()? {
        return Ok(None);
    }
    let row = row!(path.py(), "path"=>slice(path,0,1024)?);
    for (key, value) in [("before", before), ("after", after), ("patch", patch)] {
        if let Some(value) = value.filter(|v| v.is_instance_of::<PyString>()) {
            row.set_item(key, slice(value, 0, CHARS)?)?;
            if value.len()? > CHARS as usize {
                row.set_item("truncated", true)?;
            }
        }
    }
    Ok((row.len() > 1).then_some(row))
}

#[pyfunction]
pub(super) fn tool_changes<'py>(
    tool: &Bound<'py, PyAny>,
    data: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyList>> {
    let rows = PyList::empty(data.py());
    let Ok(data) = data.cast::<PyDict>() else {
        return Ok(rows);
    };
    let mut path = field(data, "file_path")?;
    if !path.is_truthy()? {
        path = field(data, "path")?;
    }
    let row = match tool.extract::<&str>() {
        Ok("Edit" | "edit") => diff_change(
            &path,
            data.get_item("old_string")?
                .or(data.get_item("oldText")?)
                .as_ref(),
            data.get_item("new_string")?
                .or(data.get_item("newText")?)
                .as_ref(),
            None,
        )?,
        Ok("Write" | "write") => {
            diff_change(&path, None, data.get_item("content")?.as_ref(), None)?
        }
        _ => None,
    };
    if let Some(row) = row {
        rows.append(row)?;
    }
    Ok(rows)
}

#[pyfunction]
fn codex_changes<'py>(items: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyList>> {
    let rows = PyList::empty(items.py());
    if let Ok(items) = items.cast::<PyList>() {
        for item in items.iter().take(FILES) {
            let Ok(item) = item.cast::<PyDict>() else {
                continue;
            };
            if let Some(row) = diff_change(
                &field(item, "path")?,
                None,
                None,
                item.get_item("diff")?.as_ref(),
            )? {
                rows.append(row)?;
            }
        }
        if !rows.is_empty() && items.len() > FILES {
            rows.get_item(rows.len() - 1)?.set_item("truncated", true)?;
        }
    }
    Ok(rows)
}

#[pyfunction]
fn acp_changes<'py>(content: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyList>> {
    let rows = PyList::empty(content.py());
    if let Ok(items) = content.cast::<PyList>() {
        for item in items.iter() {
            let Ok(item) = item.cast::<PyDict>() else {
                continue;
            };
            if field(item, "type")?.eq("diff")?
                && let Some(row) = diff_change(
                    &field(item, "path")?,
                    item.get_item("oldText")?.as_ref(),
                    item.get_item("newText")?.as_ref(),
                    None,
                )?
            {
                rows.append(row)?;
                if rows.len() == FILES {
                    break;
                }
            }
        }
    }
    Ok(rows)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("DIFF_MAX_CHARS", CHARS)?;
    m.add("DIFF_MAX_FILES", FILES)?;
    m.add_function(wrap_pyfunction!(diff_change, m)?)?;
    m.add_function(wrap_pyfunction!(tool_changes, m)?)?;
    m.add_function(wrap_pyfunction!(codex_changes, m)?)?;
    m.add_function(wrap_pyfunction!(acp_changes, m)?)
}
