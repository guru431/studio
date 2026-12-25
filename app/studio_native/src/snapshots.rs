//! Публичные поля снимка чата. Сервер проверяет владельца, защиту и наличие каждого файла.
use crate::{
    computers::flag,
    dialogs::human_text,
    gallery::fields,
    remote::timeline_parts,
    schema::{at, is, items},
};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyInt, PyList, PyString};
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;

fn text<'py>(row: &Value<'py>, k: &str) -> Option<Bound<'py, PyString>> {
    at(row, &[k])?.cast_into::<PyString>().ok()
}

#[pyfunction]
pub fn shared_changes<'py>(raw: &Value<'py>) -> PyResult<List<'py>> {
    let out = PyList::empty(raw.py());
    for change in items(Some(raw.clone())) {
        let Some(path) = text(&change, "path") else {
            continue;
        };
        let shown = obj!(raw.py(), "path" => path);
        for k in ["patch", "before", "after"] {
            if let Some(value) = text(&change, k) {
                shown.set_item(k, value)?;
            }
        }
        if flag(&change, "truncated") {
            shown.set_item("truncated", true)?;
        }
        out.append(shown)?;
    }
    Ok(out)
}

fn allowed<'py>(row: &Value<'py>, keys: &[&str]) -> PyResult<Dict<'py>> {
    let out = PyDict::new(row.py());
    for &k in keys {
        if let Some(value) = at(row, &[k]) {
            out.set_item(k, value)?;
        }
    }
    Ok(out)
}

#[pyfunction]
pub fn agent_messages<'py>(pages: &List<'py>) -> PyResult<(List<'py>, List<'py>)> {
    let py = pages.py();
    let messages = PyList::empty(py);
    let wanted = PyList::empty(py);
    for index in (0..pages.len()).rev() {
        for row in items(Some(pages.get_item(index)?)) {
            if !is(&row, &["role"], "user") && !is(&row, &["role"], "assistant") {
                continue;
            }
            let body = text(&row, "text").unwrap_or_else(|| PyString::new(py, ""));
            let raw = PyList::empty(py);
            let steps = PyList::empty(py);
            for step in items(at(&row, &["steps"])).filter(|v| v.is_instance_of::<PyDict>()) {
                let visible = allowed(&step, &["name", "tool", "input", "text", "error"])?;
                if !at(&step, &["error"]).is_some_and(|v| v.is_truthy().unwrap_or(false)) {
                    if let Some(changes) = at(&step, &["changes"]) {
                        let changes = shared_changes(&changes)?;
                        if !changes.is_empty() {
                            visible.set_item("changes", changes)?;
                        }
                    }
                }
                raw.append(step)?;
                steps.append(visible)?;
            }
            let images = PyList::empty(py);
            for image in items(at(&row, &["images"])).filter(|v| v.is_instance_of::<PyDict>()) {
                if image.contains("data")? {
                    images.append(allowed(&image, &["mime", "name", "data"])?)?;
                } else {
                    let kept = PyDict::new(py);
                    if let Some(name) = text(&image, "name") {
                        kept.set_item("name", name)?;
                    }
                    kept.set_item("missing", true)?;
                    if let (Some(id), Some(n)) = (text(&row, "id"), at(&image, &["index"])) {
                        if n.is_exact_instance_of::<PyInt>() && n.ge(0)? {
                            wanted.append((&kept, id, n))?;
                        }
                    }
                    // Загрузчик обновляет именно словарь снимка.
                    images.append(kept)?;
                }
            }
            let message = obj!(py, "role" => row.get_item("role")?, "text" => &body, "steps" => steps,
                "images" => images);
            if let Some(parts) = timeline_parts(row.cast::<PyDict>()?, &body, &raw)? {
                message.set_item("parts", parts)?;
            }
            messages.append(message)?;
        }
    }
    Ok((messages, wanted))
}

#[pyfunction]
pub fn shared_message<'py>(
    message: &Value<'py>,
    shown: &Value<'py>,
    attachments: &List<'py>,
    reasoning: bool,
) -> PyResult<Dict<'py>> {
    let py = message.py();
    let tools = PyList::empty(py);
    for step in shown.get_item("tools")?.try_iter()? {
        let step = step?;
        if is(&step, &["kind"], "knowledge")
            && at(&step, &["hits"]).is_some_and(|v| v.is_instance_of::<PyList>())
        {
            let hits = PyList::empty(py);
            for hit in items(at(&step, &["hits"])) {
                if let (Some(doc), Some(n)) = (
                    text(&hit, "doc"),
                    at(&hit, &["n"]).filter(|n| n.is_exact_instance_of::<PyInt>()),
                ) {
                    hits.append(obj!(py, "doc" => doc, "n" => n))?;
                }
            }
            let copy = step.cast::<PyDict>()?.copy()?;
            copy.set_item("hits", hits)?;
            tools.append(copy)?;
        } else {
            tools.append(step)?;
        }
    }
    let files = PyList::empty(py);
    for a in attachments {
        files.append(
            obj!(py, "file" => a.get_item("media_id")?, "name" => a.get_item("name")?,
            "kind" => a.get_item("kind")?),
        )?;
    }
    let skill = shown.get_item("skill")?;
    let (name, body) = if skill.is_truthy()? {
        (Some(skill.get_item("name")?), human_text(message)?)
    } else {
        (None, shown.get_item("content")?)
    };
    Ok(
        obj!(py, "role" => message.get_item("role")?, "text" => body, "attachments" => files,
        "reasoning" => if reasoning{Some(shown.get_item("reasoning")?) } else { None },
        "status" => message.get_item("status")?,
        "tools" => tools, "error" => shown.get_item("error")?, "todo" => shown.get_item("todo")?,
        "skill" => name),
    )
}

#[pyfunction]
pub fn shared_segments<'py>(segments: &Value<'py>) -> PyResult<List<'py>> {
    let out = PyList::empty(segments.py());
    for row in segments.try_iter()? {
        let row = row?;
        let item = fields(&row, &["start", "end", "speaker", "text"])?;
        if at(&row, &["system"]).is_some_and(|v| v.is_truthy().unwrap_or(false)) {
            item.set_item("system", true)?;
        }
        out.append(item)?;
    }
    Ok(out)
}

#[pyfunction]
pub fn shared_pages<'py>(pages: &Value<'py>) -> PyResult<List<'py>> {
    let out = PyList::empty(pages.py());
    for row in pages.try_iter()? {
        out.append(fields(&row?, &["n", "state", "text"])?)?;
    }
    Ok(out)
}

#[pyfunction]
pub fn shared_translation<'py>(
    row: &Value<'py>,
    original: &Value<'py>,
    text: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let out = obj!(row.py(), "source" => original, "text" => text,
        "markdown" => !row.get_item("scan_id")?.is_none());
    for (from, to) in [
        ("detected_lang", "source_lang"),
        ("result_lang", "target_lang"),
    ] {
        let value = row.get_item(from)?;
        out.set_item(
            to,
            if value.is_truthy()? {
                value
            } else {
                row.get_item(to)?
            },
        )?;
    }
    Ok(out)
}

#[pyfunction]
pub fn original_translation(rows: &Value<'_>) -> PyResult<String> {
    let mut text = String::new();
    let mut sep: Option<Value<'_>> = None;
    for row in rows.try_iter()? {
        let row = row?;
        if let Some(s) = sep {
            text.push_str(s.extract::<&str>()?);
        }
        if let Some(source) = row.get_item("source")?.extract::<Option<&str>>()? {
            text.push_str(source);
        }
        sep = Some(row.get_item("sep")?);
    }
    Ok(text)
}
