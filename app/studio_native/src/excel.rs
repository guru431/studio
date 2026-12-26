//! Потоковые строки XLSX. openpyxl читает ячейки, ядро проверяет бюджет и кэш формул.
use crate::sheets::column;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyFloat, PyInt, PyString};
use regex::Regex;
use std::sync::LazyLock;
type Value<'py> = Bound<'py, PyAny>;

// Строковые ячейки из загруженных документов должны оставаться текстом,
// даже когда openpyxl распознал формулу или специальное значение ошибки.
#[pyfunction]
pub fn write_sheet(
    tab: &Value<'_>,
    rows: &Value<'_>,
    widths: Vec<usize>,
    chart: &Value<'_>,
    first_value: usize,
) -> PyResult<Option<(usize, usize, String)>> {
    let cell = tab.getattr("cell")?;
    for (i, row) in rows.try_iter()?.enumerate() {
        for (j, value) in row?.try_iter()?.enumerate() {
            let value = value?;
            let target = cell.call1((i + 1, j + 1, &value))?;
            if value.is_instance_of::<PyString>() {
                target.setattr("data_type", "s")?;
            }
        }
    }
    let dims = tab.getattr("column_dimensions")?;
    for (j, width) in widths.into_iter().enumerate() {
        dims.get_item(column(j))?.setattr("width", width)?;
    }
    tab.setattr("freeze_panes", "A2")?;
    tab.getattr("auto_filter")?
        .setattr("ref", tab.getattr("dimensions")?)?;
    if !chart.is_truthy()? {
        return Ok(None);
    }
    let height = tab.getattr("max_row")?.extract::<usize>()?;
    let width = tab.getattr("max_column")?.extract::<usize>()?;
    if height <= 1 || width < first_value {
        return Ok(None);
    }
    let last = if chart.eq("pie")? {
        first_value
    } else {
        width.min(first_value.saturating_add(19))
    };
    Ok(Some((
        last,
        height.min(501),
        format!("{}2", column(16383.min(width.saturating_add(1)))),
    )))
}

fn display(cell: &Value<'_>, value: &Value<'_>, date: &Value<'_>) -> PyResult<String> {
    static SPEC: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"^(?:#,##)?0(?:\.(0{1,15}))?(%?)$").unwrap());
    let fmt = cell
        .getattr("number_format")?
        .extract::<Option<String>>()?
        .unwrap_or_default();
    let fmt = fmt.split(';').next().unwrap_or("").to_ascii_lowercase();
    if value.is_instance(date)? {
        let pattern = match fmt.as_str() {
            "yyyy-mm-dd" => "%Y-%m-%d",
            "yyyy/mm/dd" => "%Y/%m/%d",
            _ if fmt.contains('h') => "%d.%m.%Y %H:%M",
            _ => "%d.%m.%Y",
        };
        return value.call_method1("strftime", (pattern,))?.extract();
    }
    if value.is_exact_instance_of::<PyFloat>() || value.is_exact_instance_of::<PyInt>() {
        if (2..=64).contains(&fmt.len()) && fmt.bytes().all(|v| v == b'0') {
            let rounded = if value.is_exact_instance_of::<PyFloat>() {
                let n = value.extract::<f64>()?.round();
                value.py().get_type::<PyInt>().call1((n,))?
            } else {
                value.clone()
            };
            return rounded
                .str()?
                .call_method1("zfill", (fmt.len() + usize::from(rounded.lt(0)?),))?
                .extract();
        }
        if let Some(spec) = SPEC.captures(&fmt) {
            let digits = spec.get(1).map_or(0, |m| m.len());
            let suffix = &spec[2];
            let number = if suffix.is_empty() {
                value.clone()
            } else {
                value.mul(100)?
            };
            // Совпадение с Python при округлении половин и форматировании больших целых.
            let rendered = number
                .call_method1("__format__", (format!(",.{digits}f"),))?
                .extract::<String>()?;
            return Ok(rendered
                .replace(',', if fmt.contains(',') { " " } else { "" })
                .replace('.', ",")
                + suffix);
        }
    }
    value.str()?.extract()
}

#[pyfunction]
pub fn excel_row(
    cells: &Value<'_>,
    formulas: &Value<'_>,
    title: &str,
    budget: usize,
    formatted: bool,
) -> PyResult<(usize, Option<Vec<String>>)> {
    let py = cells.py();
    let budget = budget
        .checked_sub(cells.len()?.max(1))
        .ok_or_else(|| PyValueError::new_err("больше 250 000 ячеек"))?;
    let values = cells
        .try_iter()?
        .map(|c| {
            let c = c?;
            let v = c.getattr("value")?;
            Ok((c, v))
        })
        .collect::<PyResult<Vec<_>>>()?;
    if !formulas.is_none() {
        let raw = formulas.call_method0("__next__")?;
        let mut missing = Vec::new();
        for (c, (_, value)) in raw.try_iter()?.zip(&values) {
            let c = c?;
            if value.is_none() && c.getattr("data_type")?.eq("f")? {
                missing.push(c.getattr("coordinate")?.extract::<String>()?);
                if missing.len() == 10 {
                    break;
                }
            }
        }
        if !missing.is_empty() {
            return Err(PyValueError::new_err(format!(
                "{title} · {}: пересчитайте формулы и сохраните книгу",
                missing.join(", ")
            )));
        }
    }
    if values.iter().all(|(_, v)| v.is_none()) {
        return Ok((budget, None));
    }
    let date = if formatted {
        Some(py.import("datetime")?.getattr("date")?)
    } else {
        None
    };
    let mut row = Vec::with_capacity(values.len());
    for (cell, value) in values {
        row.push(if value.is_none() {
            String::new()
        } else if let Some(date) = &date {
            display(&cell, &value, date)?
        } else {
            value.str()?.extract()?
        });
    }
    Ok((budget, Some(row)))
}

#[pyfunction]
pub fn sheet_text(rows: &Value<'_>, limit: Option<usize>) -> PyResult<String> {
    static BREAK: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"[\r\n\t]+").unwrap());
    let mut text = String::new();
    for row in rows.try_iter()? {
        let row = row?;
        let (sheet, index, cells) = row.extract::<(&str, usize, Bound<'_, PyAny>)>()?;
        if limit.is_some_and(|n| index > n) {
            continue;
        }
        if !text.is_empty() {
            text.push('\n');
        }
        text.push_str(&BREAK.replace_all(sheet, " "));
        text.push_str(&format!(" [{index}] "));
        for (i, value) in cells.try_iter()?.enumerate() {
            if i > 0 {
                text.push('\t');
            }
            let cell = value?.cast_into::<PyString>()?;
            text.push_str(&BREAK.replace_all(cell.to_str()?, " "));
        }
    }
    Ok(text)
}
