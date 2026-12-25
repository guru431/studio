//! Встроенный инструмент видит только таблицу, переданную целиком и без неоднозначности имени.
use crate::{context::attribute, schema::is, text::trim};
use pyo3::exceptions::{PySyntaxError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};
type Value<'py> = Bound<'py, PyAny>;
type List<'py> = Bound<'py, PyList>;

#[pyfunction]
pub fn table_documents<'py>(messages: &Value<'py>) -> PyResult<List<'py>> {
    let out = PyList::empty(messages.py());
    let push = |value: Value<'py>| -> PyResult<()> {
        if value.extract::<&str>()?.contains("<document ") {
            out.append(value)?;
        }
        Ok(())
    };
    for row in messages.try_iter()? {
        let row = row?;
        if !is(&row, &["role"], "user") {
            continue;
        }
        let content = row.get_item("content")?;
        if content.is_instance_of::<PyString>() {
            push(content)?;
        } else {
            for part in content.try_iter()? {
                let part = part?;
                if is(&part, &["type"], "text") {
                    push(part.get_item("text")?)?;
                }
            }
        }
    }
    Ok(out)
}

#[pyfunction]
pub fn visible_tables<'py>(visible: &List<'py>, rows: &Value<'py>) -> PyResult<Bound<'py, PyDict>> {
    let out = PyDict::new(rows.py());
    let parts = visible
        .iter()
        .map(|v| v.cast_into::<PyString>().map_err(PyErr::from))
        .collect::<PyResult<Vec<_>>>()?;
    let texts = parts
        .iter()
        .map(|v| v.to_str())
        .collect::<PyResult<Vec<_>>>()?;
    let mut duplicates = std::collections::HashSet::new();
    for row in rows.try_iter()? {
        let row = row?;
        let name = row.get_item("name")?;
        let name = name.extract::<&str>()?;
        if duplicates.contains(name) {
            continue;
        }
        let text = row.get_item("text")?;
        let mut block = String::from("<document name=\"");
        attribute(&mut block, name);
        block.push_str("\">\n");
        block.push_str(text.extract::<&str>()?);
        block.push_str("\n</document>");
        if texts.iter().any(|part| part.contains(&block)) {
            if let Some(prior) = out.get_item(name)? {
                if !prior.eq(&text)? {
                    duplicates.insert(name.to_owned());
                    out.del_item(name)?;
                }
            } else {
                out.set_item(name, text)?;
            }
        }
    }
    Ok(out)
}

#[pyfunction]
pub fn group_columns<'py>(groups: &Value<'py>) -> PyResult<Value<'py>> {
    let Ok(s) = groups.extract::<&str>() else {
        return Ok(groups.clone());
    };
    if groups.len()? <= 512 && trim(s).starts_with('[') {
        let py = groups.py();
        match py.import("ast")?.call_method1("literal_eval", (trim(s),)) {
            Err(e)
                if e.is_instance_of::<PySyntaxError>(py)
                    || e.is_instance_of::<PyValueError>(py) =>
            {
                Ok(groups.clone())
            }
            other => other,
        }
    } else {
        Ok(PyList::new(groups.py(), [groups])?.into_any())
    }
}
