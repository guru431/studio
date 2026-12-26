//! Отбор, сводки и страницы индексированных таблиц. Расчёты выполняются на Decimal сервера.
use crate::records::table_day;
use crate::reports::{column_stats, report_groups, sheet_page};
use crate::tables::{filter_rows, sheet_rows};
use crate::text::trim;
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::sync::PyOnceLock;
use pyo3::types::{PyDict, PyInt, PyList, PyString, PyType};
use std::collections::HashSet;

type Value<'py> = Bound<'py, PyAny>;
type List<'py> = Bound<'py, PyList>;
type Dict<'py> = Bound<'py, PyDict>;
type Tests = Vec<(usize, String, Py<PyAny>)>;
type Report<'py> = (Dict<'py>, Option<List<'py>>, String, usize);

fn invalid(s: &str) -> PyErr {
    PyValueError::new_err(s.to_owned())
}

// Не теряем точность, знак нуля, контекст Decimal и поддержку десятичных цифр Unicode.
#[pyfunction]
pub fn table_number<'py>(value: &Value<'py>) -> PyResult<Option<Value<'py>>> {
    static DECIMAL: PyOnceLock<Py<PyType>> = PyOnceLock::new();
    static INVALID: PyOnceLock<Py<PyType>> = PyOnceLock::new();
    let py = value.py();
    let text = value.str()?;
    let text = text.to_str()?;
    let cleaned;
    let text = if text.contains([' ', '\u{a0}', ',']) {
        cleaned = text.replace([' ', '\u{a0}'], "").replace(',', ".");
        &cleaned
    } else {
        text
    };
    match DECIMAL.import(py, "decimal", "Decimal")?.call1((text,)) {
        Ok(n) => {
            if n.call_method0("is_finite")?.is_truthy()?
                && (-300..=300).contains(&n.call_method0("adjusted")?.extract::<i64>()?)
            {
                return Ok(Some(n));
            }
        }
        Err(e) if e.is_instance(py, INVALID.import(py, "decimal", "InvalidOperation")?) => {}
        Err(e) => return Err(e),
    }
    Ok(None)
}

#[pyfunction]
pub fn table_conditions(filters: &Value<'_>, width: usize, number: &Value<'_>) -> PyResult<Tests> {
    let py = filters.py();
    let mut tests = vec![];
    if !filters.is_instance_of::<PyList>() || filters.len()? > 20 {
        return Err(invalid("укажите до 20 условий отбора"));
    }
    for item in filters.cast::<PyList>()?.iter() {
        let bad = || invalid("проверьте столбец и значение фильтра");
        if !item.is_instance_of::<PyDict>()
            || !item.contains("column")?
            || !item.contains("op")?
            || !item.contains("value")?
        {
            return Err(bad());
        }
        let column = py
            .get_type::<PyInt>()
            .call1((item.get_item("column")?,))
            .map_err(|_| bad())?
            .extract::<usize>()
            .unwrap_or_default();
        let op = item.get_item("op")?.extract::<String>().unwrap_or_default();
        let text = item.get_item("value")?.str()?;
        let text = trim(text.to_str()?);
        if column == 0 || column > width || text.chars().count() > 500 {
            return Err(invalid("проверьте столбец и значение фильтра"));
        }
        let value = match op.as_str() {
            "eq" | "ne" | "contains" | "not_contains" => {
                PyString::new(py, text).call_method0("casefold")?
            }
            "date_from" | "date_to" => table_day(text).into_bound_py_any(py)?,
            "number_gt" | "number_gte" | "number_lt" | "number_lte" => number.call1((text,))?,
            _ => return Err(invalid("неизвестная операция фильтра")),
        };
        if value.is_none() {
            return Err(invalid("проверьте число или дату фильтра"));
        }
        tests.push((column - 1, op, value.unbind()));
    }
    Ok(tests)
}

fn check_size(width: usize, count: usize, limit: usize) -> PyResult<()> {
    if width > limit / (count + 1) {
        return Err(invalid("слишком большая таблица"));
    }
    Ok(())
}

fn headers(data: &List<'_>, strip: bool) -> PyResult<Vec<String>> {
    if data.is_empty() {
        return Err(invalid("пустой лист"));
    }
    let mut columns = vec![];
    let mut names = HashSet::new();
    for cell in data.get_item(0)?.try_iter()? {
        let value = cell?;
        let name: &str = value.extract()?;
        let name = if strip { trim(name) } else { name };
        if name.is_empty() || !names.insert(name.to_owned()) {
            return Err(invalid("в первой строке нужны уникальные имена столбцов"));
        }
        columns.push(name.to_owned());
    }
    Ok(columns)
}

#[pyfunction]
pub fn table_entries<'py>(data: &List<'py>, limit: usize) -> PyResult<(Vec<String>, List<'py>)> {
    let py = data.py();
    let columns = headers(data, true)?;
    check_size(columns.len(), data.len() - 1, limit)?;
    let records = PyList::empty(py);
    for row in data.iter().skip(1) {
        let item = PyDict::new(py);
        let width = row.len()?;
        for (i, key) in columns.iter().enumerate() {
            if i < width {
                item.set_item(key, row.get_item(i)?)?;
            } else {
                item.set_item(key, "")?;
            }
        }
        records.append(item)?;
    }
    Ok((columns, records))
}

// Для анализа XLSX собираем прямоугольные строки сразу, без словаря на каждую строку.
#[pyfunction]
pub fn report_rows<'py>(
    data: &List<'py>,
    workbook: bool,
    limit: usize,
) -> PyResult<(Vec<String>, List<'py>)> {
    let columns = headers(data, workbook)?;
    if !workbook {
        return Ok((columns, data.get_slice(1, data.len())));
    }
    let width = columns.len();
    check_size(width, data.len() - 1, limit)?;
    let records = PyList::empty(data.py());
    for row in data.iter().skip(1) {
        let cells = row.cast::<PyList>()?;
        if cells.len() == width {
            records.append(cells)?;
        } else {
            let values = cells.get_slice(0, width);
            for _ in values.len()..width {
                values.append("")?;
            }
            records.append(values)?;
        }
    }
    Ok((columns, records))
}

#[pyfunction]
pub fn report_settings<'py>(
    opts: &Dict<'py>,
    summary: &Dict<'py>,
) -> PyResult<Vec<(&'static str, Value<'py>)>> {
    let py = opts.py();
    let dumps = py.import("json")?.getattr("dumps")?;
    let args = obj!(py, "ensure_ascii"=>false);
    let mut result = Vec::new();
    for key in [
        "sheet", "filters", "group", "metric", "agg", "sort", "order", "top", "chart",
    ] {
        if let Some(value) = opts.get_item(key)? {
            result.push((key, dumps.call((value,), Some(&args))?));
        }
    }
    for key in ["before", "rows", "skipped", "examples"] {
        result.push((
            key,
            dumps.call((summary.as_any().get_item(key)?,), Some(&args))?,
        ));
    }
    Ok(result)
}

#[pyfunction]
pub fn describe_table<'py>(
    columns: Vec<String>,
    rows: &List<'py>,
    number: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let py = rows.py();
    let preview = PyList::empty(py);
    for row in rows.iter().take(10) {
        let d = PyDict::new(py);
        for (k, v) in columns.iter().zip(row.try_iter()?) {
            d.set_item(k, v?)?;
        }
        preview.append(d)?;
    }
    let stats = PyList::empty(py);
    for i in 0..columns.len() {
        let cells = PyList::empty(py);
        for row in rows.iter() {
            if row.len()? > i {
                cells.append(row.get_item(i)?)?;
            } else {
                cells.append("")?;
            }
        }
        stats.append(column_stats(py, &cells, number)?)?;
    }
    Ok(obj!(py,"columns"=>columns,"rows"=>rows.len(),"preview"=>preview,"stats"=>stats))
}

fn selection(opts: &Dict<'_>, key: &str, columns: &[String]) -> PyResult<Vec<usize>> {
    let Some(value) = opts
        .get_item(key)?
        .filter(|v| v.is_truthy().unwrap_or_default())
    else {
        return Ok(vec![]);
    };
    let fields = if let Ok(list) = value.cast::<PyList>() {
        list.iter().collect()
    } else {
        vec![value]
    };
    let mut used = HashSet::new();
    fields
        .iter()
        .map(|field| {
            let name = field.extract::<&str>().ok();
            columns
                .iter()
                .position(|k| Some(k.as_str()) == name)
                .filter(|i| used.insert(*i))
                .ok_or_else(|| invalid("проверьте заголовки столбцов"))
        })
        .collect()
}

fn sorted_rows<'py>(
    rows: &List<'py>,
    pos: usize,
    desc: bool,
    number: &Value<'py>,
) -> PyResult<List<'py>> {
    // Сравниваем сначала признак числа, затем Decimal или строку casefold. Внутри равных ключей
    // порядок исходных строк сохраняется в обоих направлениях сортировки.
    let keys = PyList::empty(rows.py());
    for (i, row) in rows.iter().enumerate() {
        let v = row.get_item(pos)?;
        let n = number.call1((&v,))?;
        let numeric = !n.is_none();
        let sort = if numeric {
            n
        } else {
            v.str()?.call_method0("casefold")?
        };
        keys.append((numeric, sort, if desc { rows.len() - 1 - i } else { i }))?;
    }
    keys.sort()?;
    if desc {
        keys.reverse()?;
    }
    let result = PyList::empty(rows.py());
    for key in keys.iter() {
        let i = key.get_item(2)?.extract::<usize>()?;
        result.append(rows.get_item(if desc { rows.len() - 1 - i } else { i })?)?;
    }
    Ok(result)
}

#[pyfunction]
pub fn table_report<'py>(
    mut columns: Vec<String>,
    data: &List<'py>,
    opts: &Dict<'py>,
    inspect: bool,
    limit: usize,
    number: &Value<'py>,
) -> PyResult<Report<'py>> {
    let py = data.py();
    let before = data.len();
    check_size(columns.len(), before, limit)?;
    let mut rows = data.clone();
    if let Some(filters) = opts.get_item("filters")? {
        let tests = table_conditions(&filters, columns.len(), number)?;
        if !tests.is_empty() {
            rows = PyList::empty(py);
            for i in filter_rows(py, data, tests, number)? {
                rows.append(data.get_item(i)?)?;
            }
        }
    }
    if inspect {
        return Ok((
            describe_table(columns, &rows, number)?,
            None,
            String::new(),
            0,
        ));
    }
    let total = rows.len();
    let by = selection(opts, "group", &columns)?;
    let measures = selection(opts, "metric", &columns)?;
    let groups = by.len();
    let agg = match opts
        .get_item("agg")?
        .filter(|v| v.is_truthy().unwrap_or_default())
    {
        Some(value) => value.extract::<String>().unwrap_or_default(),
        None => {
            if measures.is_empty() {
                "count".into()
            } else {
                "sum".into()
            }
        }
    };
    if !matches!(
        agg.as_str(),
        "sum" | "count" | "min" | "max" | "mean" | "median"
    ) || (measures.is_empty() && agg != "count")
    {
        return Err(invalid("выберите числовой столбец"));
    }
    let (mut skipped, mut examples) = (0, vec![]);
    if groups > 0 || !measures.is_empty() {
        let mut labels: Vec<_> = by
            .iter()
            .chain(&measures)
            .map(|&i| columns[i].clone())
            .collect();
        if measures.is_empty() {
            labels.push("Количество".into());
        }
        (rows, skipped, examples) = report_groups(py, &rows, by, measures, &agg, number)?;
        columns = labels;
    }
    let sort = opts
        .get_item("sort")?
        .filter(|v| v.is_truthy().unwrap_or_default());
    if sort.is_some() || groups > 0 {
        let pos = if let Some(field) = sort {
            let key = field.extract::<&str>().ok();
            columns
                .iter()
                .position(|s| Some(s.as_str()) == key)
                .ok_or_else(|| invalid("проверьте столбец сортировки в итоговой таблице"))?
        } else {
            groups
        };
        let desc = opts
            .get_item("order")?
            .map(|v| v.eq("desc"))
            .transpose()?
            .unwrap_or(true);
        rows = sorted_rows(&rows, pos, desc, number)?;
    }
    let top = match opts.get_item("top")? {
        Some(value) => {
            let n = py.get_type::<PyInt>().call1((value,))?;
            if n.lt(0)? {
                return Err(invalid("укажите число строк от нуля"));
            }
            n.extract::<usize>().unwrap_or(usize::MAX)
        }
        None => 10,
    };
    if top > 0 && top < rows.len() {
        rows = rows.get_slice(0, top);
    }
    let preview = PyList::empty(py);
    for row in rows.iter().take(10) {
        let values = PyList::empty(py);
        for v in row.try_iter()? {
            let v = v?;
            if v.is_none() {
                values.append("")?;
            } else {
                values.append(v.str()?)?;
            }
        }
        preview.append(values)?;
    }
    let summary = obj!(py,"columns"=>columns,"before"=>before,"rows"=>total,"skipped"=>skipped,"examples"=>examples,"preview"=>preview);
    if opts
        .get_item("preview")?
        .is_some_and(|v| v.is_truthy().unwrap_or_default())
    {
        return Ok((summary, None, String::new(), 0));
    }
    let chart = match opts.get_item("chart")? {
        Some(v) => v
            .extract::<String>()
            .map_err(|_| invalid("неизвестный вид диаграммы"))?,
        None => {
            if groups > 0 {
                "bar".into()
            } else {
                String::new()
            }
        }
    };
    if !matches!(chart.as_str(), "bar" | "pie" | "line" | "") {
        return Err(invalid("неизвестный вид диаграммы"));
    }
    Ok((summary, Some(rows), chart, 2.max(groups + 1)))
}

fn bounds(s: &str, width: usize) -> PyResult<(usize, usize)> {
    let invalid_range = || invalid("укажите диапазон столбцов, например C:N");
    let col = |name: &str| {
        if !(1..=3).contains(&name.len()) || !name.bytes().all(|c| c.is_ascii_alphabetic()) {
            return Err(invalid_range());
        }
        Ok(name.bytes().fold(0usize, |x, c| {
            x * 26 + (c.to_ascii_uppercase() - b'A' + 1) as usize
        }))
    };
    let (a, b) = s.split_once(':').ok_or_else(invalid_range)?;
    let (left, right) = (col(a)?, col(b)?);
    if left > right || right > width {
        return Err(invalid("диапазон выходит за пределы листа"));
    }
    Ok((left - 1, right))
}

#[pyfunction]
pub fn indexed_sheet<'py>(
    py: Python<'py>,
    text: &str,
    opts: &Value<'py>,
    number: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let sheet = opts
        .getattr("sheet")?
        .extract::<usize>()
        .unwrap_or_default();
    let (sheets, records) = sheet_rows(py, text, sheet)?;
    if sheet == 0 || sheet > sheets.len() || records.is_empty() {
        return Err(invalid("выберите лист со строками"));
    }
    let name = sheets[sheet - 1];
    let mut header = opts
        .getattr("header_row")?
        .extract::<u64>()
        .unwrap_or(u64::MAX);
    if header == 0 {
        header = records[0].0;
    }
    let mut columns = records
        .iter()
        .find(|(i, _)| *i == header)
        .map(|(_, r)| r.clone())
        .ok_or_else(|| invalid("укажите номер строки заголовков"))?;
    let width = records
        .iter()
        .map(|(_, r)| r.len())
        .max()
        .unwrap_or_default();
    columns.resize(width, "");
    let result = obj!(py,"sheets"=>sheets,"sheet"=>name,"columns"=>columns,"header_row"=>header);
    if opts.getattr("schema_only")?.is_truthy()? {
        return Ok(result);
    }
    let tests = table_conditions(&opts.getattr("filters")?, width, number)?;
    let spec = opts.getattr("checks_columns")?.extract::<String>()?;
    let checks = if spec.is_empty() {
        None
    } else {
        Some(bounds(&spec, width)?)
    };
    let selected = PyList::empty(py);
    let values = PyList::empty(py);
    for (i, row) in records.into_iter().filter(|(i, _)| *i > header) {
        let cells = PyList::new(py, row)?;
        if !tests.is_empty() {
            values.append(&cells)?;
        }
        selected.append((i, cells))?;
    }
    let indices = if tests.is_empty() {
        (0..selected.len()).collect()
    } else {
        filter_rows(py, &values, tests, number)?
    };
    let col = if checks.is_some() {
        opts.getattr("assignee_column")?
            .extract::<usize>()
            .map_err(|_| invalid("столбец исполнителя вне листа"))?
            .checked_sub(1)
    } else {
        None
    };
    if col.is_some_and(|i| i >= width) {
        return Err(invalid("столбец исполнителя вне листа"));
    }
    let page = opts
        .getattr("page")?
        .extract::<usize>()
        .unwrap_or(usize::MAX)
        .min(indices.len() + 1);
    let indices = PyList::new(py, indices)?;
    let details = sheet_page(py, &selected, &indices, page, checks, col)?;
    result.update(details.as_mapping())?;
    Ok(result)
}
