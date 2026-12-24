//! Справочные инструменты. Запросы к поставщикам остаются у сервера.
use crate::text::{trim, word};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyInt, PyList, PySet, PyString};
use regex::Regex;
use std::collections::HashMap;
use std::sync::LazyLock;

type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Value<'py> = Bound<'py, PyAny>;

#[pyfunction]
pub fn rate_codes(
    items: &Dict<'_>,
    query: &Bound<'_, PyString>,
    period: bool,
) -> PyResult<Vec<String>> {
    let folded = query.call_method0("casefold")?;
    let q = trim(folded.extract()?);
    if matches!(q, "*" | "все" | "all") || (q.is_empty() && !period) {
        return items.keys().extract();
    }
    if q.is_empty() {
        let mut out = Vec::new();
        for code in ["USD", "EUR", "CNY"] {
            if items.contains(code)? {
                out.push(code.to_owned());
            }
        }
        return Ok(out);
    }
    let mut aliases = HashMap::<String, String>::new();
    for (code, v) in items {
        if v.is_truthy()? {
            aliases.insert(v.call_method0("casefold")?.extract()?, code.extract()?);
        }
    }
    let mut codes = Vec::new();
    for value in q.split([',', ';']).map(trim) {
        let fallback;
        let key = match value {
            "доллар" | "доллары" => "USD",
            "евро" => "EUR",
            "юань" | "юани" => "CNY",
            "фунт" => "GBP",
            "иена" | "иены" | "йена" => "JPY",
            "тенге" => "KZT",
            "лира" => "TRY",
            "франк" => "CHF",
            "дирхам" => "AED",
            "рупия" => "INR",
            "белорусский рубль" => "BYN",
            _ => {
                fallback = aliases
                    .get(value)
                    .map_or_else(|| value.to_uppercase(), Clone::clone);
                &fallback
            }
        }
        .to_owned();
        if !items.contains(&key)? {
            return Ok(vec![]);
        }
        if !codes.contains(&key) {
            codes.push(key);
        }
    }
    Ok(codes)
}

#[pyfunction]
pub fn rate_series<'py>(rows: &List<'py>) -> PyResult<Dict<'py>> {
    let py = rows.py();
    let result = obj!(py, "rows" => rows);
    if rows.is_empty() {
        return Ok(result);
    }
    // Сохраняем масштаб и контекст Decimal, включая нецелый курс единицы.
    let decimal = py.import("decimal")?.getattr("Decimal")?;
    let price = |r: Value<'py>| {
        let value = r.get_item("rub")?.extract::<&str>()?.replace(',', ".");
        decimal.call1((value,))?.div(r.get_item("nominal")?)
    };
    let first = price(rows.get_item(0)?)?;
    let (mut low, mut high, mut last) = (first.clone(), first.clone(), first.clone());
    for r in rows.iter().skip(1) {
        last = price(r)?;
        if last.lt(&low)? {
            low = last.clone();
        }
        if last.gt(&high)? {
            high = last.clone();
        }
    }
    result.set_item("min", low.str()?)?;
    result.set_item("max", high.str()?)?;
    result.set_item("change", last.sub(first)?.str()?)?;
    Ok(result)
}

#[pyfunction]
pub fn statement_rows<'py>(data: &Value<'py>) -> PyResult<List<'py>> {
    let py = data.py();
    let mut stack = vec![data.clone()];
    let mut rows = Vec::new();
    let columns = PyList::empty(py);
    let known = PySet::empty(py)?;
    while let Some(node) = stack.pop() {
        if let Ok(list) = node.cast::<PyList>() {
            stack.extend(list.iter().rev());
        } else if let Ok(d) = node.cast::<PyDict>() {
            if d.contains("amount")? || d.contains("type")? && d.contains("date")? {
                for (key, _) in d {
                    if !known.contains(&key)? {
                        known.add(&key)?;
                        columns.append(key)?;
                    }
                }
                rows.push(d.clone());
            } else {
                stack.extend(d.values().iter().rev());
            }
        }
    }
    let out = PyList::empty(py);
    if rows.is_empty() {
        return Ok(out);
    }
    out.append(&columns)?;
    let dumps = py.import("json")?.getattr("dumps")?;
    let opts = obj!(py, "ensure_ascii" => false);
    for row in rows {
        let values = PyList::empty(py);
        for key in &columns {
            let value = row
                .get_item(key)?
                .unwrap_or_else(|| py.None().into_bound(py));
            if value.is_instance_of::<PyDict>() || value.is_instance_of::<PyList>() {
                values.append(dumps.call((value,), Some(&opts))?)?;
            } else {
                values.append(value)?;
            }
        }
        out.append(values)?;
    }
    Ok(out)
}

fn sensitive(key: &str) -> (bool, bool) {
    static SIM: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(
            r"(?i)^(?:s[iİı]m|[iİı]cc)[_-]?(?:card)?[_-]?(?:no|num|number|[iİı]d|ser[iİı]al)?$",
        )
        .unwrap()
    });
    static HIDDEN: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"(?i)[iİı]ms[iİı]|[iİı]cc[iİı]d").unwrap());
    let sim = SIM.is_match(key);
    (sim || HIDDEN.is_match(key), sim)
}

#[pyfunction]
pub fn masked_fields<'py>(value: &Value<'py>) -> PyResult<Value<'py>> {
    let py = value.py();
    let mut stack = Vec::new();
    let visit = |v: &Value<'py>, pending: &mut Vec<(Value<'py>, Value<'py>)>| {
        let copy = if v.is_instance_of::<PyList>() {
            PyList::empty(py).into_any()
        } else if v.is_instance_of::<PyDict>() {
            PyDict::new(py).into_any()
        } else {
            return v.clone();
        };
        pending.push((v.clone(), copy.clone()));
        copy
    };
    let root = visit(value, &mut stack);
    while let Some((source, target)) = stack.pop() {
        if let Ok(items) = source.cast::<PyList>() {
            let out = target.cast::<PyList>()?;
            for item in items {
                out.append(visit(&item, &mut stack))?;
            }
            continue;
        }
        let source = source.cast::<PyDict>()?;
        let paired = source
            .get_item("name")?
            .is_some_and(|v| sensitive(&v.to_string()).0);
        for (key, v) in source {
            let name = key.cast::<PyString>()?.to_string_lossy();
            let (hide, sim) = sensitive(&name);
            if (hide || paired && name == "value")
                && !(sim && (v.is_instance_of::<PyList>() || v.is_instance_of::<PyDict>()))
            {
                target.set_item(&key, "скрыто")?;
            } else {
                target.set_item(&key, visit(&v, &mut stack))?;
            }
        }
    }
    Ok(root)
}

#[pyfunction]
pub fn archive_results<'py>(items: &Value<'py>) -> PyResult<List<'py>> {
    let py = items.py();
    let out = PyList::empty(py);
    for item in items.try_iter()? {
        let item = item?;
        let id = item.get_item("identifier")?.extract::<String>()?;
        if id.is_empty() || !id.chars().all(|c| word(c) || matches!(c, '.' | '-')) {
            continue;
        }
        out.append(obj!(py,
            "title" => item.call_method1("get", ("title", &id))?,
            "url" => format!("https://archive.org/details/{id}"),
            "torrent" => format!("https://archive.org/download/{id}/{id}_archive.torrent"),
        ))?;
    }
    Ok(out)
}

#[pyfunction]
pub fn book_results<'py>(items: &Value<'py>, limit: usize) -> PyResult<List<'py>> {
    let py = items.py();
    let out = PyList::empty(py);
    for item in items.try_iter()? {
        let item = item?;
        if !item.get_item("formats")?.contains("application/epub+zip")? {
            continue;
        }
        let id = py.get_type::<PyInt>().call1((item.get_item("id")?,))?;
        let authors = PyList::empty(py);
        for author in item.get_item("authors")?.try_iter()? {
            authors.append(author?.get_item("name")?)?;
        }
        out.append(obj!(py,
            "title" => item.get_item("title")?,
            "authors" => authors,
            "url" => format!("https://www.gutenberg.org/ebooks/{id}"),
            "id" => id,
        ))?;
    }
    Ok(out.get_slice(0, limit))
}
