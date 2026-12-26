//! Таблицы чата. Формат JSON сохраняет запись дробей и отмечает повтор ключа в конкретной строке.
use crate::delimited::chat_rows;
use crate::subtotals::{audit_rows, group_difference, strict_records, subtotal_report};
use crate::text::{lines, trim};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};
use std::collections::HashSet;
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;

#[pyfunction]
pub fn chat_subtotal<'py>(
    text: &str,
    delimiter: char,
    column: &Value<'py>,
    groups: &Value<'py>,
    where_: &Value<'py>,
    subtract: &Value<'py>,
    limit: usize,
) -> PyResult<Dict<'py>> {
    let py = column.py();
    let (rows, error) = chat_rows(py, text, delimiter, limit)?;
    let mut rows = rows.into_iter();
    let header = rows
        .next()
        .unwrap_or_default()
        .into_iter()
        .map(|s| s.into_owned())
        .collect();
    let rows = PyList::new(py, rows)?;
    let result = subtotal_report(&rows, header, column, groups, where_, subtract)?;
    error.map_or(Ok(result), Err)
}

#[pyfunction]
pub fn unique_pairs<'py>(
    pairs: &Value<'py>,
    field: &str,
    line: usize,
    duplicate: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let out = PyDict::new(pairs.py());
    for pair in pairs.try_iter()? {
        let pair = pair?;
        let key = pair.get_item(0)?;
        if out.contains(&key)? {
            let message = format!("{field}, строка {line}: повторяется поле {}.", key.repr()?);
            return Err(PyErr::from_value(duplicate.call1((message,))?));
        }
        out.set_item(key, pair.get_item(1)?)?;
    }
    Ok(out)
}

#[pyfunction]
pub fn review_records<'py>(
    text: &str,
    field: &str,
    parser: &Value<'py>,
    limit: usize,
) -> PyResult<List<'py>> {
    let py = parser.py();
    let out = PyList::empty(py);
    let trimmed = trim(text);
    if trimmed.is_empty() {
        return Ok(out);
    }
    if trimmed.starts_with('{') {
        for (i, line) in lines(text).enumerate() {
            if !trim(line).is_empty() {
                out.append(parser.call1((line, field, i + 1))?)?;
            }
        }
        return strict_records(&out);
    }
    let delimiter = if lines(text).next().is_some_and(|s| s.contains('\t')) {
        '\t'
    } else {
        ','
    };
    let (rows, error) = chat_rows(py, text, delimiter, limit)?;
    let mut rows = rows.into_iter();
    let header = rows.next().unwrap_or_default();
    if header.iter().collect::<HashSet<_>>().len() != header.len() {
        return Err(PyValueError::new_err(()));
    }
    if let Some(error) = error {
        return Err(error);
    }
    let names = header
        .iter()
        .map(|s| PyString::new(py, s))
        .collect::<Vec<_>>();
    for row in rows {
        if row.len() != names.len() {
            return Err(PyValueError::new_err(()));
        }
        let record = PyDict::new(py);
        for (name, cell) in names.iter().zip(row) {
            record.set_item(name, cell)?;
        }
        out.append(record)?;
    }
    Ok(out)
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub fn review_table<'py>(
    rows: &List<'py>,
    updates: &List<'py>,
    key: &str,
    column: &str,
    group: &str,
    where_: &Dict<'py>,
    model: &Value<'py>,
    parser: &Value<'py>,
) -> PyResult<Option<Dict<'py>>> {
    let py = rows.py();
    if rows.is_empty() {
        return Err(PyValueError::new_err(()));
    }
    let header = rows.get_item(0)?.cast_into::<PyDict>()?;
    if key.is_empty() {
        return Ok(Some(obj!(py,"columns"=>header.keys(),"rows"=>rows)));
    }
    if key == column
        || key == group
        || column == group
        || !header.contains(key)?
        || !header.contains(column)?
        || !header.contains(group)?
        || where_
            .iter()
            .any(|(k, _)| !header.contains(k).unwrap_or(false))
    {
        return Err(PyValueError::new_err(()));
    }
    let result = audit_rows(
        py,
        rows.extract()?,
        updates.extract()?,
        key,
        column,
        group,
        where_.extract()?,
    )?;
    if model.is_truthy()?
        && !result.as_any().get_item("duplicates")?.is_truthy()?
        && !result.as_any().get_item("unmatched")?.is_truthy()?
    {
        let expected = parser.call1((model, "Ответ модели"))?;
        let sums = result.as_any().get_item("after")?.get_item("groups")?;
        let Some(diff) = group_difference(sums.cast::<PyDict>()?, &expected)? else {
            return Ok(None);
        };
        result.set_item("difference", diff)?;
    }
    Ok(Some(result))
}
