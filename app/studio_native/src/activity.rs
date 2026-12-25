//! Публичные поля истории. Связанные файлы и разрешённые источники добавляет сервер.
use crate::gallery::fields;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet, PyTuple};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;

#[pyfunction]
pub fn scan_view<'py>(row: &Value<'py>, detail: &Value<'py>) -> PyResult<Dict<'py>> {
    let out = fields(
        row,
        &[
            "id",
            "name",
            "state",
            "connection_id",
            "model",
            "pages",
            "done_pages",
            "failed_pages",
            "origin",
            "created",
            "finished",
        ],
    )?;
    out.set_item("detail", detail)?;
    Ok(out)
}

#[pyfunction]
pub fn can_continue(row: &Value<'_>) -> PyResult<bool> {
    Ok(matches!(
        row.get_item("state")?.extract::<&str>()?,
        "error" | "cancelled"
    ) && row.get_item("has_source")?.is_truthy()?
        && row.get_item("done_parts")?.lt(row.get_item("parts")?)?)
}

#[pyfunction]
pub fn translation_view<'py>(
    row: &Value<'py>,
    detail: &Value<'py>,
    heads: &Value<'py>,
    done: &str,
) -> PyResult<Dict<'py>> {
    let out = fields(
        row,
        &[
            "id",
            "kind",
            "name",
            "state",
            "model",
            "source_lang",
            "target_lang",
            "detected_lang",
            "result_lang",
            "parts",
            "done_parts",
            "created",
            "finished",
            "scan_id",
        ],
    )?;
    out.set_item("detail", detail)?;
    out.set_item("source_head", heads.get_item(0)?)?;
    out.set_item("text_head", heads.get_item(1)?)?;
    out.set_item("can_continue", can_continue(row)?)?;
    out.set_item("scan_shared", row.get_item("scan_shared")?.is_truthy()?)?;
    out.set_item(
        "scan_owned",
        !row.get_item("scan_id")?.is_none() && !row.get_item("source_media_id")?.is_none(),
    )?;
    for (flag, name) in [
        ("has_layout", "layout"),
        ("mcp_share_blocked", "mcp_share_blocked"),
    ] {
        if row.get_item(flag)?.is_truthy()? {
            out.set_item(name, true)?;
        }
    }
    let note = row.get_item("detail")?;
    out.set_item(
        "notice",
        (row.get_item("state")?.eq("done")? && !note.eq(done)?).then_some(note),
    )?;
    Ok(out)
}

#[pyfunction]
pub fn transcript_view<'py>(
    row: &Value<'py>,
    detail: &Value<'py>,
    edits: &Value<'py>,
    label: &str,
) -> PyResult<Dict<'py>> {
    let out = fields(
        row,
        &[
            "id",
            "name",
            "state",
            "model",
            "connection_id",
            "duration",
            "source_media_id",
            "created",
            "finished",
            "listen_media_id",
            "language",
        ],
    )?;
    let names = edits.get_item("names")?.cast_into::<PyDict>()?;
    let count = edits.get_item("speaker_count")?;
    if count.is_none() {
        let n = row.get_item("speakers")?;
        if n.is_truthy()? && !names.is_empty() {
            let distinct = PySet::empty(row.py())?;
            for i in 1..=n.extract::<i64>()? {
                let key = label.replace("{}", &i.to_string());
                match names.get_item(&key)? {
                    Some(v) => distinct.add(v)?,
                    None => distinct.add(key)?,
                }
            }
            out.set_item("speakers", distinct.len())?;
        } else {
            out.set_item("speakers", n)?;
        }
    } else {
        out.set_item("speakers", count)?;
    }
    out.set_item("names", &names)?;
    out.set_item("detail", detail)?;
    out.set_item(
        "edited",
        !names.is_empty()
            || edits.get_item("texts")?.is_truthy()?
            || edits.get_item("speakers")?.is_truthy()?,
    )?;
    Ok(out)
}

#[pyfunction]
pub fn speech_view<'py>(
    row: &Value<'py>,
    detail: &Value<'py>,
    ready: usize,
) -> PyResult<Dict<'py>> {
    let out = fields(
        row,
        &[
            "id",
            "chat_id",
            "voice_name",
            "connection_id",
            "language",
            "text",
            "voice",
            "model",
            "state",
            "media_id",
            "duration",
            "created",
            "finished",
        ],
    )?;
    out.set_item("detail", detail)?;
    out.set_item("parts", ready)?;
    Ok(out)
}

#[pyfunction]
pub fn speech_summary<'py>(
    row: &Value<'py>,
    items: &Bound<'py, PyList>,
    terminal: &Value<'py>,
    full: bool,
) -> PyResult<Dict<'py>> {
    let first = items.get_item(0)?;
    let py = row.py();
    let mut current = None;
    let revision = PyList::empty(py);
    for item in items {
        let values = ["id", "state", "detail", "media_id", "parts", "finished"]
            .map(|key| item.get_item(key))
            .into_iter()
            .collect::<PyResult<Vec<_>>>()?;
        if current.is_none() && !terminal.contains(&values[1])? {
            current = Some(item);
        }
        revision.append(PyTuple::new(py, values)?)?;
    }
    let active = current.unwrap_or(items.get_item(items.len() - 1)?);
    let voice = first.get_item("voice_name")?;
    let out = obj!(py, "id" => row.get_item("chat_id")?, "created" => row.get_item("chat_created")?,
        "text" => first.get_item("text")?,
        "voice_name" => if voice.is_truthy()? {voice} else {first.get_item("voice")? },
        "media_id" => first.get_item("media_id")?, "state" => active.get_item("state")?,
        "detail" => active.get_item("detail")?, "revision" => revision);
    if full {
        out.set_item("items", items)?;
    }
    Ok(out)
}
