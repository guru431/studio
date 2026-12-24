//! Отчёты по таблицам и страницы проиндексированных листов.
use crate::records::table_day;
use crate::tables::groups;
use crate::text::trim;
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

type Value<'py> = Bound<'py, PyAny>;
type List<'py> = Bound<'py, PyList>;

// Операции над Decimal сохраняют точность и правила округления контекста сервера.
// В общих отчётах допустимы показатели степени до 300.
fn reduce<'py>(values: &List<'py>, op: &str) -> PyResult<Value<'py>> {
    let n = values.len();
    let py = values.py();
    if n == 0 && op != "sum" {
        return Ok(py.None().into_bound(py));
    }
    match op {
        "sum" | "mean" => {
            let mut total = 0i32.into_bound_py_any(py)?;
            for value in values.iter() {
                total = total.add(value)?;
            }
            if op == "mean" {
                total = total.div(n)?;
            }
            Ok(total)
        }
        "max" | "min" => {
            let mut best = values.get_item(0)?;
            for v in values.iter().skip(1) {
                if if op == "min" {
                    v.lt(&best)?
                } else {
                    v.gt(&best)?
                } {
                    best = v;
                }
            }
            Ok(best)
        }
        "median" => {
            values.sort()?;
            let mid = values.get_item(n / 2)?;
            if n % 2 == 1 {
                Ok(mid)
            } else {
                values.get_item(n / 2 - 1)?.add(mid)?.div(2)
            }
        }
        _ => Err(PyValueError::new_err("operation")),
    }
}

fn blank(v: &Value<'_>) -> PyResult<bool> {
    Ok(v.is_none() || trim(v.str()?.to_str()?).is_empty())
}

#[pyfunction]
pub fn column_stats<'py>(
    py: Python<'py>,
    values: &List<'py>,
    number: &Value<'py>,
) -> PyResult<Bound<'py, PyDict>> {
    let mut present = 0;
    let nums = PyList::empty(py);
    let mut dates = true;
    for v in values.iter() {
        if blank(&v)? {
            continue;
        }
        present += 1;
        let numeric = number.call1((&v,))?;
        if !numeric.is_none() {
            nums.append(numeric)?;
            dates = false;
        } else if dates {
            dates = v
                .extract::<&str>()
                .ok()
                .is_some_and(|s| table_day(s).is_some());
        }
    }
    let out = PyDict::new(py);
    out.set_item("missing", values.len() - present)?;
    if present > 0 && nums.len() == present {
        out.set_item("type", "number")?;
        let sum = reduce(&nums, "sum")?;
        out.set_item("min", reduce(&nums, "min")?.str()?)?;
        out.set_item("max", reduce(&nums, "max")?.str()?)?;
        out.set_item("mean", sum.div(present)?.str()?)?;
        out.set_item("median", reduce(&nums, "median")?.str()?)?;
        out.set_item("sum", sum.str()?)?;
    } else {
        out.set_item("type", if present > 0 && dates { "date" } else { "text" })?;
    }
    Ok(out)
}

#[pyfunction]
pub fn aggregate<'py>(
    py: Python<'py>,
    values: &List<'py>,
    op: &str,
    number: &Value<'py>,
) -> PyResult<Value<'py>> {
    if op == "count" {
        return values.len().into_bound_py_any(py);
    }
    let nums = PyList::empty(py);
    for v in values.iter() {
        if blank(&v)? {
            continue;
        }
        let numeric = number.call1((v,))?;
        if numeric.is_none() {
            return Err(PyValueError::new_err(
                "в выбранном столбце есть нечисловое значение",
            ));
        }
        nums.append(numeric)?;
    }
    reduce(&nums, op)
}

#[pyfunction]
pub fn report_groups<'py>(
    py: Python<'py>,
    rows: &List<'py>,
    by: Vec<usize>,
    measures: Vec<usize>,
    op: &str,
    number: &Value<'py>,
) -> PyResult<(List<'py>, usize, Vec<String>)> {
    let out = PyList::empty(py);
    let mut skipped = 0;
    let mut examples = vec![];
    for (key, indices) in groups(rows, by)? {
        let record = PyList::new(py, key)?;
        if measures.is_empty() {
            record.append(indices.len())?;
        }
        for &column in &measures {
            if op == "count" {
                record.append(indices.len())?;
                continue;
            }
            let nums = PyList::empty(py);
            for &idx in &indices {
                let value = rows.get_item(idx)?.get_item(column)?;
                if blank(&value)? {
                    continue;
                }
                let n = number.call1((&value,))?;
                if n.is_none() {
                    skipped += 1;
                    if examples.len() < 5 {
                        examples.push(value.str()?.to_str()?.chars().take(80).collect());
                    }
                } else {
                    nums.append(n)?;
                }
            }
            record.append(reduce(&nums, op)?)?;
        }
        out.append(record)?;
    }
    Ok((out, skipped, examples))
}

#[pyfunction]
pub fn sheet_page<'py>(
    py: Python<'py>,
    selected: &List<'py>,
    indices: &Value<'py>,
    page: usize,
    checks: Option<(usize, usize)>,
    assignee: Option<usize>,
) -> PyResult<Bound<'py, PyDict>> {
    let result = PyDict::new(py);
    let totals = PyDict::new(py);
    let rows = PyList::empty(py);
    let start = page.saturating_sub(1).saturating_mul(50);
    let total = indices.len()?;
    let page = start..start.saturating_add(50).min(total);
    // Только итоги по исполнителям требуют обхода всех отобранных строк.
    let positions = if assignee.is_some() {
        0..total
    } else {
        page.clone()
    };
    for j in positions {
        let visible = page.contains(&j);
        let item = selected.get_item(indices.get_item(j)?.extract()?)?;
        let n = item.get_item(0)?;
        let cells = item.get_item(1)?.cast_into::<PyList>()?;
        let mut count = 0usize;
        if let Some((left, right)) = checks {
            for i in left..right.min(cells.len()) {
                let label = cells.get_item(i)?.call_method0("casefold")?;
                if matches!(
                    trim(label.extract()?),
                    "+" | "1" | "✓" | "✔" | "да" | "yes" | "x" | "х" | "true"
                ) {
                    count += 1;
                }
            }
        }
        if let Some(col) = assignee.filter(|_| count > 0) {
            let mut name = if col < cells.len() {
                trim(cells.get_item(col)?.extract()?).to_owned()
            } else {
                String::new()
            };
            if name.is_empty() {
                name.push('—');
            }
            let info = if let Some(row) = totals.get_item(&name)? {
                row.cast_into::<PyDict>()?
            } else {
                let row = PyDict::new(py);
                row.set_item("checks", 0)?;
                row.set_item("rows", PyList::empty(py))?;
                totals.set_item(name, &row)?;
                row
            };
            info.set_item("checks", info.as_any().get_item("checks")?.add(count)?)?;
            info.as_any()
                .get_item("rows")?
                .cast::<PyList>()?
                .append(&n)?;
        }
        if visible {
            let row = PyDict::new(py);
            row.set_item("number", n)?;
            row.set_item("cells", cells)?;
            if checks.is_some() {
                row.set_item("checks", count)?;
            }
            rows.append(row)?;
        }
    }
    if assignee.is_some() {
        result.set_item("assignees", totals)?;
    }
    result.set_item("rows", rows)?;
    result.set_item("total", total)?;
    Ok(result)
}
