//! Веб-инструменты, отбор текста в дереве lxml и план чтения субтитров.
use crate::phrases::compact;
use crate::sources::{web_page_text, web_table};
use crate::text::trim;
use crate::web::subtitle_track;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyInt, PyList, PyTuple};
use std::fmt::Write;

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;

#[pyfunction]
pub fn web_specs<'py>(
    kinds: Vec<String>,
    specs: &Value<'py>,
    page_max: usize,
) -> PyResult<Vec<Dict<'py>>> {
    let py = specs.py();
    let mut out = Vec::new();
    let read = kinds.iter().any(|k| k == "page");
    for kind in kinds {
        let [name, about, param, hint]: [Value; 4] = specs.get_item(&kind)?.extract()?;
        let props = PyDict::new(py);
        props.set_item(&param, obj!(py, "type" => "string", "description" => hint))?;
        if kind == "search" && read {
            props.set_item(
                "read_top",
                obj!(py, "type" => "integer", "minimum" => 1, "maximum" => 5,
                "description" => "Сразу прочитать первые N источников и отметить недоступные."),
            )?;
        }
        if kind == "page" {
            props.set_item(
                "max_chars",
                obj!(py, "type" => "integer", "minimum" => 1, "maximum" => page_max),
            )?;
        }
        let args = obj!(py, "type" => "object", "properties" => props, "required" => PyList::new(py, [param])?);
        let func = obj!(py, "name" => name, "description" => about, "parameters" => args);
        out.push(obj!(py, "type" => "function", "function" => func));
    }
    Ok(out)
}

#[pyfunction]
pub fn web_request<'py>(
    py: Python<'py>,
    name: &str,
    kind: &str,
    param: &str,
    args: Option<&Dict<'py>>,
    limit: usize,
) -> PyResult<Dict<'py>> {
    let raw = args.map(|d| d.get_item(param)).transpose()?.flatten();
    let value = raw
        .as_ref()
        .and_then(|v| v.extract::<&str>().ok())
        .map(trim)
        .unwrap_or_default();
    if value.is_empty() {
        return Ok(
            obj!(py, "kind" => "unknown", "error" => format!("модель вызвала {name} с неверными аргументами")),
        );
    }
    let out = obj!(py, "kind" => kind);
    if let Some((end, _)) = value.char_indices().nth(limit) {
        out.set_item(param, &value[..end])?;
        out.set_item(
            "error",
            if kind == "search" {
                "запрос слишком длинный"
            } else {
                "адрес слишком длинный"
            },
        )?;
    } else {
        out.set_item(param, value)?;
    }
    Ok(out)
}

#[pyfunction]
pub fn read_limit(
    args: &Dict<'_>,
    search: bool,
    page: bool,
    maximum: usize,
) -> PyResult<Option<usize>> {
    let (key, min, max, default) = if search {
        ("read_top", 0, if page { 5 } else { 0 }, 0)
    } else {
        ("max_chars", 1, maximum, maximum)
    };
    let Some(value) = args.get_item(key)? else {
        return Ok(Some(default));
    };
    if !value.is_exact_instance_of::<PyInt>() {
        return Ok(None);
    }
    Ok(value
        .extract::<usize>()
        .ok()
        .filter(|n| (min..=max).contains(n)))
}

#[pyfunction]
pub fn ddgs_results<'py>(rows: &Value<'py>) -> PyResult<Dict<'py>> {
    let py = rows.py();
    let results = PyList::empty(py);
    for row in rows.try_iter()? {
        if let Ok(row) = row?.cast::<PyDict>() {
            results.append(
                obj!(py, "url" => row.get_item("href")?, "title" => row.get_item("title")?,
                                "snippet" => row.get_item("body")?),
            )?;
        }
    }
    Ok(obj!(py, "provider" => "ddgs", "results" => results))
}

#[pyfunction]
pub fn research_text(text: &str, pages: Vec<Option<String>>, limit: usize) -> String {
    let mut out = format!("{text}\n\n");
    for (i, page) in pages.into_iter().enumerate() {
        if i != 0 {
            out.push_str("\n\n");
        }
        write!(out, "[{}] ", i + 1).unwrap();
        if let Some(value) = page {
            out.extend(value.chars().take(limit));
        } else {
            out.push_str("Только описание из поиска.");
        }
    }
    out
}

#[pyfunction]
pub fn subtitle_request(
    info: &Dict<'_>,
    language: &str,
    fallback: bool,
    timed: bool,
    mut base: Vec<String>,
    path: &str,
    canon: &str,
) -> PyResult<Option<(String, bool, Vec<String>)>> {
    let mut track = subtitle_track(info, language)?;
    if track.is_none() && fallback {
        track = subtitle_track(info, "")?;
    }
    let Some((key, auto)) = track else {
        if fallback && timed {
            return Ok(None);
        }
        return Err(PyValueError::new_err(if language.is_empty() {
            "у ролика нет субтитров"
        } else {
            "Нет дорожки на выбранном языке"
        }));
    };
    if key.len() > 41
        || !key
            .as_bytes()
            .first()
            .is_some_and(u8::is_ascii_alphanumeric)
        || !key
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-'))
    {
        return Err(PyValueError::new_err("субтитры не получены"));
    }
    base.extend(
        [
            "--skip-download",
            if auto {
                "--write-auto-subs"
            } else {
                "--write-subs"
            },
            "--sub-langs",
            &key,
            "--sub-format",
            "vtt",
            "-o",
        ]
        .map(str::to_owned),
    );
    base.push(format!("{path}.%(ext)s"));
    base.push(canon.to_owned());
    Ok(Some((key, auto, base)))
}

fn xpath<'py>(doc: &Value<'py>, query: &str) -> PyResult<Bound<'py, PyList>> {
    Ok(doc.call_method1("xpath", (query,))?.cast_into::<PyList>()?)
}

#[pyfunction]
pub fn html_source(tree: &Value<'_>, ignored: &Bound<'_, PyTuple>) -> PyResult<(String, String)> {
    let title = tree.call_method1("xpath", ("string(//title)",))?;
    let title = compact(title.extract()?).chars().take(300).collect();
    for node in tree.call_method1("iter", ignored)?.try_iter()? {
        node?.call_method0("drop_tree")?;
    }
    let body = match xpath(tree, "//main | //article | //*[@role='main']")?
        .iter()
        .next()
    {
        Some(body) => body,
        None => xpath(tree, "//body")?
            .iter()
            .next()
            .unwrap_or_else(|| tree.clone()),
    };
    let options = obj!(tree.py(), "keep_tail" => true);
    for table in xpath(&body, ".//table")?.iter().rev() {
        let mut rows = Vec::new();
        for row in xpath(&table, "./tr|./thead/tr|./tbody/tr|./tfoot/tr")? {
            let mut cells = Vec::new();
            for cell in xpath(&row, "./th|./td")? {
                cells.push(cell.call_method0("text_content")?.extract()?);
            }
            rows.push(cells);
        }
        if let Some(markdown) = web_table(rows)?.filter(|s| !s.is_empty()) {
            table.call_method("clear", (), Some(&options))?;
            table.setattr("text", markdown)?;
        }
    }
    for node in body
        .call_method1("iter", ("p", "div", "li", "tr", "h1", "h2", "h3", "br"))?
        .try_iter()?
    {
        let node = node?;
        let tail = node
            .getattr("tail")?
            .extract::<Option<String>>()?
            .unwrap_or_default();
        node.setattr("tail", format!("\n{tail}"))?;
    }
    Ok((
        title,
        web_page_text(body.call_method0("text_content")?.extract()?),
    ))
}
