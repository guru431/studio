//! Чтение записей JSONL, не возвращаемых SDK: время сообщений и расход детей.
use super::{get, iso, metrics::task_timestamp, slice};
use pyo3::exceptions::{PyOverflowError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList, PyString};

fn decode<'py>(
    loads: &Bound<'py, PyAny>,
    line: &Bound<'py, PyAny>,
) -> PyResult<Option<Bound<'py, PyDict>>> {
    let py = loads.py();
    match loads.call1((line,)) {
        Ok(value) => Ok(value.cast_into::<PyDict>().ok()),
        Err(err)
            if err.is_instance_of::<PyValueError>(py)
                || err.is_instance_of::<PyOverflowError>(py) =>
        {
            Ok(None)
        }
        Err(err) => Err(err),
    }
}

#[pyfunction]
fn claude_fill_times(
    source: &Bound<'_, PyAny>,
    chat: &Bound<'_, PyAny>,
    items: &Bound<'_, PyList>,
) -> PyResult<()> {
    let py = source.py();
    let pending = PyDict::new(py);
    let loads = py.import("json")?.getattr("loads")?;
    for item in items {
        pending.set_item(item.get_item("id")?, item)?;
    }
    for line in source.try_iter()? {
        let Some(row) = decode(&loads, &line?)? else {
            continue;
        };
        if !get(&row, "sessionId")?.eq(chat)? {
            continue;
        }
        let id = get(&row, "uuid")?;
        if id.is_instance_of::<PyString>()
            && let Some(message) = pending.get_item(&id)?
            && let Some(time) = iso(&get(&row, "timestamp")?)
        {
            message.set_item("time", time)?;
            pending.del_item(&id)?;
            if pending.is_empty() {
                break;
            }
        }
    }
    Ok(())
}

#[pyfunction]
fn claude_tail(lines: &Bound<'_, PyList>, skip_first: bool) -> PyResult<&'static str> {
    let loads = lines.py().import("json")?.getattr("loads")?;
    for index in (usize::from(skip_first)..lines.len()).rev() {
        let line = lines.get_item(index)?;
        if line.cast::<PyBytes>()?.as_bytes().trim_ascii().is_empty() {
            continue;
        }
        let Some(row) = decode(&loads, &line)? else {
            return Ok("unknown");
        };
        let kind = get(&row, "type")?;
        if kind.eq("user")? {
            return Ok("unknown");
        }
        if kind.eq("assistant")? {
            let message = get(&row, "message")?;
            return Ok(if get(&message, "stop_reason")?.eq("end_turn")? {
                "completed"
            } else {
                "unknown"
            });
        }
    }
    Ok("unknown")
}

#[pyfunction]
fn claude_child_metrics<'py>(
    lines: &Bound<'py, PyList>,
    complete: bool,
) -> PyResult<Bound<'py, PyDict>> {
    let py = lines.py();
    let loads = py.import("json")?.getattr("loads")?;
    let token_usage = crate::values::agent_module(py, "permissions")?.getattr("token_usage")?;
    let counts = PyDict::new(py);
    let (mut first, mut last): (Option<Bound<'py, PyAny>>, Option<Bound<'py, PyAny>>) =
        (None, None);
    for line in lines {
        let Some(row) = decode(&loads, &line)? else {
            continue;
        };
        let kind = get(&row, "type")?;
        if !kind.eq("user")? && !kind.eq("assistant")? {
            continue;
        }
        if let Some(time) = task_timestamp(get(&row, "timestamp")?)? {
            if first
                .as_ref()
                .map(|old| time.lt(old))
                .transpose()?
                .unwrap_or(true)
            {
                first = Some(time.clone());
            }
            if last
                .as_ref()
                .map(|old| time.gt(old))
                .transpose()?
                .unwrap_or(true)
            {
                last = Some(time);
            }
        }
        // Неполные данные не позволяют посчитать итог за всю подзадачу.
        if !complete || !kind.eq("assistant")? {
            continue;
        }
        let message = get(&row, "message")?;
        let mut key = get(&message, "id")?;
        if !key.is_truthy()? {
            key = get(&row, "uuid")?;
        }
        if !key.is_instance_of::<PyString>() {
            continue;
        }
        let usage = token_usage.call1((get(&message, "usage")?,))?;
        let total = get(&usage, "total")?;
        if !total.is_none()
            && counts
                .get_item(&key)?
                .map(|old| total.gt(old))
                .transpose()?
                .unwrap_or(true)
        {
            counts.set_item(key, total)?;
        }
    }
    let result = PyDict::new(py);
    if let Some(start) = first {
        result.set_item("started_at", &start)?;
        if complete && let Some(end) = last {
            result.set_item("ended_at", &end)?;
            result.set_item("duration_ms", end.sub(start)?.mul(1000)?)?;
        }
    }
    if !counts.is_empty() {
        result.set_item(
            "total_tokens",
            py.import("builtins")?
                .call_method1("sum", (counts.values(),))?,
        )?;
    }
    Ok(result)
}

#[pyfunction]
fn claude_children<'py>(
    members: &Bound<'py, PyAny>,
    details: &Bound<'py, PyAny>,
    live: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyDict>> {
    let py = members.py();
    let rows = PyDict::new(py);
    let statuses = get(details, "subagent_statuses")?;
    let metrics = get(details, "subagent_metrics")?;
    let numeric = crate::values::agent_module(py, "task_metrics")?.getattr("numeric")?;
    for member in members.try_iter()? {
        let member = member?;
        let status = if let Ok(saved) = statuses.cast::<PyDict>() {
            saved.get_item(&member)?
        } else {
            None
        };
        let row = row!(py, "id" => &member, "title" => PyString::new(py, "Агент ").add(&member)?,
            "status" => status.unwrap_or_else(||PyString::new(py, "unknown").into_any()));
        if let Ok(saved) = metrics.cast::<PyDict>()
            && let Some(data) = saved.get_item(&member)?
            && data.is_instance_of::<PyDict>()
        {
            row.call_method1("update", (numeric.call1((data,))?,))?;
        }
        rows.set_item(member, row)?;
    }
    for item in live.try_iter()? {
        let item = item?;
        rows.set_item(item.get_item("id")?, item.cast::<PyDict>()?.copy()?)?;
    }
    Ok(rows)
}

#[pyfunction]
fn claude_fork_point<'py>(
    messages: &Bound<'py, PyAny>,
    before: &Bound<'py, PyAny>,
) -> PyResult<Option<Bound<'py, PyDict>>> {
    let py = messages.py();
    let text_of = crate::values::agent_module(py, "events")?.getattr("text_of")?;
    let mut previous = None;
    for message in messages.try_iter()? {
        let message = message?;
        if !message.getattr("parent_tool_use_id")?.is_none() {
            continue;
        }
        if before.is_none() {
            return Ok(Some(row!(py, "cutoff" => py.None(), "draft" => "")));
        }
        let id = message.getattr("uuid")?;
        if id.eq(before)? && message.getattr("type")?.eq("user")? {
            let text = text_of.call1((get(&message.getattr("message")?, "content")?,))?;
            if text.is_truthy()? {
                return Ok(Some(
                    row!(py, "cutoff" => previous, "draft" => slice(&text, 0, 100_000)?),
                ));
            }
        }
        previous = Some(id);
    }
    Ok(previous.map(|_| PyDict::new(py)))
}

type Replacement<'py> = (usize, usize, Bound<'py, PyBytes>);

// VS Code сначала ищет компактный ключ во всём начале файла. Меняем только
// первую подходящую запись, сохраняя разделитель строк и позицию следующей.
#[pyfunction]
fn claude_entrypoint<'py>(head: &Bound<'py, PyBytes>) -> PyResult<Option<Replacement<'py>>> {
    let py = head.py();
    let json = py.import("json")?;
    let loads = json.getattr("loads")?;
    let mut offset = 0;
    for line in head.call_method1("splitlines", (true,))?.cast::<PyList>()? {
        let line = line.cast::<PyBytes>()?;
        let bytes = line.as_bytes();
        if let Some(record) = decode(&loads, line)?
            && let Some(entry) = record.get_item("entrypoint")?
        {
            if !entry.eq("sdk-py")? && !entry.eq("local-agent")? {
                return Ok(None);
            }
            record.set_item("entrypoint", "local-agent")?;
            let options = row!(py,"ensure_ascii" => true,"separators" => (",",":"));
            let mut changed = json
                .call_method("dumps", (record,), Some(&options))?
                .extract::<String>()?;
            changed.push_str(if bytes.ends_with(b"\r\n") {
                "\r\n"
            } else {
                "\n"
            });
            if changed.as_bytes() == bytes {
                return Ok(None);
            }
            return Ok(Some((
                offset,
                bytes.len(),
                PyBytes::new(py, changed.as_bytes()),
            )));
        }
        offset += bytes.len();
    }
    Ok(None)
}

#[pyfunction]
fn claude_image_content<'py>(
    messages: &Bound<'py, PyAny>,
    message_id: &Bound<'py, PyAny>,
    tool: bool,
) -> PyResult<Bound<'py, PyAny>> {
    let py = messages.py();
    let images = crate::values::agent_module(py, "history_images")?;
    for message in messages.try_iter()? {
        let message = message?;
        if !message.getattr("uuid")?.eq(message_id)?
            || !message.getattr("type")?.eq("user")?
            || !message.getattr("parent_tool_use_id")?.is_none()
        {
            continue;
        }
        let content = get(&message.getattr("message")?, "content")?;
        if !tool {
            return Ok(content);
        }
        let result = PyList::empty(py);
        if let Ok(blocks) = content.cast::<PyList>() {
            for block in blocks {
                if get(&block, "type")?.eq("tool_result")?
                    && !get(&block, "is_error")?.is_truthy()?
                {
                    let found =
                        images.call_method1("claude_result_blocks", (get(&block, "content")?,))?;
                    result.call_method1("extend", (found,))?;
                }
            }
        }
        return Ok(result.into_any());
    }
    Err(crate::values::refused(
        py,
        "not_found",
        "Сообщение отсутствует в этом чате",
    ))
}

pub(super) fn register(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(claude_entrypoint, module)?)?;
    module.add_function(wrap_pyfunction!(claude_image_content, module)?)?;
    module.add_function(wrap_pyfunction!(claude_fill_times, module)?)?;
    module.add_function(wrap_pyfunction!(claude_tail, module)?)?;
    module.add_function(wrap_pyfunction!(claude_child_metrics, module)?)?;
    module.add_function(wrap_pyfunction!(claude_children, module)?)?;
    module.add_function(wrap_pyfunction!(claude_fork_point, module)?)
}
