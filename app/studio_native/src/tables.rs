//! Чтение листа из маскированного индекса и обработка выбранных строк CSV/XLSX.
use crate::records::{Day, sheet_row, table_day};
use crate::text::{decimal, lines, trim};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyList;
use std::collections::{HashMap, HashSet};

type Sheet<'a> = (Vec<&'a str>, Vec<(u64, Vec<&'a str>)>);

#[pyfunction]
pub fn sheet_rows<'a>(py: Python<'_>, text: &'a str, sheet: usize) -> PyResult<Sheet<'a>> {
    py.detach(|| {
        let mut names = Vec::new();
        let mut seen = HashSet::new();
        let mut rows = Vec::new();
        for (name, n, body) in lines(text).filter_map(sheet_row) {
            if seen.insert(name) {
                names.push(name);
            }
            if sheet > 0 && names.get(sheet - 1) == Some(&name) {
                let index = decimal(n).ok_or_else(|| PyValueError::new_err("row"))?;
                rows.push((index, body.split('\t').collect()));
            }
        }
        Ok((names, rows))
    })
}

// Числа могут выходить за диапазон i128. Используем тот же Decimal, что и при расчёте отчёта.
#[pyfunction]
pub fn filter_rows(
    py: Python<'_>,
    rows: &Bound<'_, PyList>,
    tests: Vec<(usize, String, Py<PyAny>)>,
    number: &Bound<'_, PyAny>,
) -> PyResult<Vec<usize>> {
    let mut keep = Vec::new();
    'row: for (i, row) in rows.iter().enumerate() {
        let row = row.cast::<PyList>()?;
        for (col, op, target) in &tests {
            let item = if *col < row.len() {
                Some(row.get_item(*col)?)
            } else {
                None
            };
            let text = item
                .as_ref()
                .map(|s| s.extract::<&str>())
                .transpose()?
                .unwrap_or("");
            let target = target.bind(py);
            let accepted = match op.as_str() {
                "date_from" | "date_to" => {
                    let Some(day) = table_day(text) else {
                        continue 'row;
                    };
                    let bound = target.extract::<Day>()?;
                    if op == "date_from" {
                        day >= bound
                    } else {
                        day <= bound
                    }
                }
                "eq" | "ne" | "contains" | "not_contains" => {
                    let key = target.extract::<&str>()?;
                    let folded =
                        pyo3::types::PyString::new(py, trim(text)).call_method0("casefold")?;
                    let value = folded.extract::<&str>()?;
                    match op.as_str() {
                        "eq" => value == key,
                        "ne" => value != key,
                        "contains" => value.contains(key),
                        _ => !value.contains(key),
                    }
                }
                _ => {
                    let v = number.call1((text,))?;
                    if v.is_none() {
                        continue 'row;
                    }
                    match op.as_str() {
                        "number_gt" => v.gt(target)?,
                        "number_lt" => v.lt(target)?,
                        "number_gte" => v.ge(target)?,
                        "number_lte" => v.le(target)?,
                        _ => return Err(PyValueError::new_err("operation")),
                    }
                }
            };
            if !accepted {
                continue 'row;
            }
        }
        keep.push(i);
    }
    Ok(keep)
}

type Groups = Vec<(Vec<String>, Vec<usize>)>;

#[pyfunction]
pub fn groups(rows: &Bound<'_, PyList>, by: Vec<usize>) -> PyResult<Groups> {
    let mut order = HashMap::new();
    let mut groups = Vec::new();
    for (i, row) in rows.iter().enumerate() {
        let mut key = Vec::with_capacity(by.len());
        let row = row.cast::<PyList>()?;
        for &col in &by {
            let value = if col < row.len() {
                row.get_item(col)?.extract::<String>()?
            } else {
                String::new()
            };
            key.push(if value.is_empty() {
                "—".to_string()
            } else {
                value
            });
        }
        let index = *order.entry(key).or_insert_with(|| {
            groups.push(Vec::new());
            groups.len() - 1
        });
        groups[index].push(i);
    }
    let mut out: Groups = order
        .into_iter()
        .map(|(key, index)| (key, std::mem::take(&mut groups[index])))
        .collect();
    out.sort_unstable_by_key(|(_, indices)| indices[0]);
    Ok(out)
}
