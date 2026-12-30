//! Память диалога, запросы частей ответа, служебные сообщения и результаты.
use crate::context::{attribute, merge_content};
use crate::instructions::clean_instructions;
use crate::schema::{at, is};
use crate::text::trim;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};
use std::fmt::Write;

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;

/// Текст модели без одиночных суррогатов UTF-16 (`\ud800` в JSON потока): SQLite такой не кодирует, и ответ
/// навсегда остался бы `streaming`. Пара суррогатов — свой символ, одиночный — U+FFFD.
#[pyfunction]
pub fn sane_text<'py>(text: &Bound<'py, PyString>) -> PyResult<Value<'py>> {
    if text.to_str().is_ok() {
        return Ok(text.clone().into_any());
    }
    text.call_method1("encode", ("utf-16", "surrogatepass"))?
        .call_method1("decode", ("utf-16", "replace"))
}

/// `object_hook` разбора куска потока: строки объекта — `_sane`.
#[pyfunction]
pub fn sane_strings<'py>(obj: &Dict<'py>) -> PyResult<Dict<'py>> {
    let out = obj.copy()?;
    for (key, value) in obj {
        if let Ok(text) = value.cast::<PyString>() {
            if text.to_str().is_err() {
                out.set_item(key, sane_text(text)?)?;
            }
        }
    }
    Ok(out)
}

#[pyfunction]
pub fn memory_lines(
    head: &str,
    records: &Value<'_>,
    maximum: usize,
    item_max: usize,
    cut: &str,
) -> PyResult<String> {
    let normalize = records.py().import("unicodedata")?.getattr("normalize")?;
    let mut left = maximum.saturating_sub(head.chars().count());
    let mut out = head.to_owned();
    for row in records.try_iter()? {
        let row = row?;
        let id = row.get_item("id")?.extract::<String>()?;
        let normalized = normalize.call1(("NFC", row.get_item("text")?))?;
        let text = clean_instructions(normalized.extract()?, item_max, cut);
        let line = format!("\n- [{}] {text}", id.chars().take(8).collect::<String>());
        let n = line.chars().count();
        if n > left {
            break;
        }
        left -= n;
        out.push_str(&line);
    }
    if out.len() == head.len() {
        out.clear();
    }
    Ok(out)
}

#[pyfunction]
pub fn part_arguments(
    args: &Value<'_>,
    title_max: usize,
    task_max: usize,
) -> Option<(String, String)> {
    let field = |key, limit| {
        let v = at(args, &[key])?;
        let s = v.extract::<&str>().ok()?;
        (!trim(s).is_empty() && s.chars().count() <= limit).then(|| trim(s).to_owned())
    };
    Some((field("title", title_max)?, field("task", task_max)?))
}

#[pyfunction]
pub fn part_request<'py>(
    messages: &List<'py>,
    steps: &List<'py>,
    title: &str,
    job: &str,
    note: &str,
    limit: usize,
    cut: &str,
) -> PyResult<List<'py>> {
    let py = messages.py();
    let result = PyList::empty(py);
    if !messages.is_empty() && is(&messages.get_item(0)?, &["role"], "system") {
        result.append(messages.get_item(0)?)?;
    }
    let mut out = format!("{note}\n\n");
    for step in steps {
        if !is(&step, &["kind"], "part")
            || !is(&step, &["state"], "done")
            || step.contains("part")?
        {
            continue;
        }
        let Some(text) = at(&step, &["text"]).filter(|v| v.is_truthy().unwrap_or(false)) else {
            continue;
        };
        write!(out, "<done-part n=\"{}\" title=\"", step.get_item("n")?).unwrap();
        attribute(&mut out, step.get_item("title")?.extract()?);
        out.push_str("\">\n");
        let s = text.extract::<&str>()?;
        if let Some((end, _)) = s.char_indices().nth(limit) {
            out.push_str(&s[..end]);
            out.push_str(cut);
        } else {
            out.push_str(s);
        }
        out.push_str("\n</done-part>\n\n");
    }
    out.push_str("<part title=\"");
    attribute(&mut out, title);
    write!(out, "\">\n{job}\n</part>").unwrap();
    result.append(obj!(py, "role" => "user", "content" => out))?;
    Ok(result)
}

#[pyfunction]
pub fn continue_request(
    messages: &List<'_>,
    partial: &Value<'_>,
    note: &Value<'_>,
) -> PyResult<()> {
    let py = messages.py();
    if partial.is_truthy()? {
        messages.append(obj!(py, "role" => "assistant", "content" => partial))?;
    }
    let last = messages.len().saturating_sub(1);
    if !messages.is_empty() && is(&messages.get_item(last)?, &["role"], "user") {
        let item = messages.get_item(last)?;
        let updated = item.cast::<PyDict>()?.copy()?;
        updated.set_item(
            "content",
            merge_content(py, &item.get_item("content")?, note)?,
        )?;
        messages.set_item(last, updated)?;
    } else {
        messages.append(obj!(py, "role" => "user", "content" => note))?;
    }
    Ok(())
}

#[pyfunction]
pub fn fit_result<'py>(
    step: &Dict<'py>,
    budget: i64,
    used: i64,
    cost: i64,
    ratio: f64,
    cut: &str,
    error: &str,
) -> PyResult<Dict<'py>> {
    if used.saturating_add(cost) <= budget {
        return Ok(step.clone());
    }
    let room =
        ((budget.saturating_sub(used) as f64 * ratio) as usize).saturating_sub(cut.chars().count());
    let out = step.copy()?;
    if room < 500 {
        out.del_item("text")?;
        out.set_item("error", error)?;
    } else {
        let text = step.as_any().get_item("text")?;
        let mut shown = text
            .extract::<&str>()?
            .chars()
            .take(room)
            .collect::<String>();
        shown.push_str(cut);
        out.set_item("text", shown)?;
    }
    Ok(out)
}

#[pyfunction]
pub fn tool_request<'py>(
    messages: &List<'py>,
    web_note: &str,
    mcp: bool,
    unavailable: &str,
    mcp_note: &str,
    rules: &str,
) -> PyResult<List<'py>> {
    if messages.is_empty() || (web_note.is_empty() && !mcp && rules.is_empty()) {
        return Ok(messages.clone());
    }
    let item = messages.get_item(0)?;
    if !is(&item, &["role"], "system") {
        return Ok(messages.clone());
    }
    let mut content = item.get_item("content")?.extract::<String>()?;
    let mut add = |s: &str| {
        content.push_str("\n\n");
        content.push_str(s);
    };
    if !web_note.is_empty() {
        add(web_note);
    } else if mcp {
        add(unavailable);
    }
    if mcp {
        add(mcp_note);
    }
    if !rules.is_empty() {
        add(rules);
    }
    let first = item.cast::<PyDict>()?.copy()?;
    first.set_item("content", content)?;
    let result = messages.get_slice(0, messages.len());
    result.set_item(0, first)?;
    Ok(result)
}
