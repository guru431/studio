//! Поток ответа, учёт токенов, шаги инструментов и карточки пауз.
use crate::schema::{at, is};
use crate::turn::json;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet, PyString};
use std::fmt::Write;

type Value<'py> = Bound<'py, PyAny>;
type List<'py> = Bound<'py, PyList>;
type Dict<'py> = Bound<'py, PyDict>;

// На каждом фрагменте ответа одиночное строковое поле не требует построения словаря.
fn string_field(key: &str, text: &str) -> String {
    let mut out = String::with_capacity(text.len() + 16);
    out.push_str("{\"");
    out.push_str(key);
    out.push_str("\": \"");
    for c in text.chars() {
        match c {
            '"' | '\\' => {
                out.push('\\');
                out.push(c);
            }
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            '\x08' => out.push_str("\\b"),
            '\x0c' => out.push_str("\\f"),
            '\x00'..='\x1f' => write!(out, "\\u{:04x}", c as u32).unwrap(),
            _ => out.push(c),
        }
    }
    out.push_str("\"}");
    out
}

#[pyfunction]
pub fn chat_event(kind: &str, data: &Value<'_>) -> PyResult<(String, bool)> {
    let py = data.py();
    let (kind, key) = match kind {
        "ping" => return Ok((": ping\n\n".into(), false)),
        "think" | "wait" if data.is_none() => {
            return Ok((format!("event: {kind}\ndata: {{}}\n\n"), false));
        }
        "delta" | "think" => (kind, Some("text")),
        "tool" | "ocr" | "wait" | "replace" | "cleaner" | "pending" | "todo" | "recovery"
        | "usage" | "source" | "part" | "done" => (kind, None),
        _ => ("error", Some("message")),
    };
    let encoded = match key {
        Some(key) => {
            if let Ok(text) = data.extract::<&str>() {
                string_field(key, text)
            } else {
                let item = PyDict::new(py);
                item.set_item(key, data)?;
                json(&item)?.extract()?
            }
        }
        None => json(data)?.extract()?,
    };
    Ok((
        format!("event: {kind}\ndata: {encoded}\n\n"),
        matches!(kind, "done" | "error"),
    ))
}

fn encoded_step<'py>(step: &Dict<'py>) -> PyResult<Value<'py>> {
    // Отказ до вызова MCP записывает явный null. У старых шагов без sid источник неизвестен.
    if is(step, &["kind"], "mcp") && step.contains("tool")? && !step.contains("sid")? {
        let copy = step.copy()?;
        copy.set_item("sid", step.py().None())?;
        return json(&copy);
    }
    json(step)
}

#[pyfunction]
pub fn chat_step<'py>(
    steps: &List<'py>,
    encoded: &List<'py>,
    step: &Dict<'py>,
    part: &Value<'py>,
) -> PyResult<(String, Option<Dict<'py>>)> {
    let py = steps.py();
    let step = if part.is_none() {
        step.clone()
    } else {
        let copy = step.copy()?;
        copy.set_item("text", "")?;
        copy.set_item("part", part)?;
        copy
    };
    let new = !steps.iter().any(|s| s.is(&step));
    if new {
        steps.append(&step)?;
    }
    if new && encoded.len() + 1 == steps.len() {
        encoded.append(encoded_step(&step)?)?;
    } else {
        // После продолжения из паузы и при завершении части нужен актуальный вид всех шагов.
        let refreshed = PyList::empty(py);
        for row in steps {
            refreshed.append(encoded_step(row.cast::<PyDict>()?)?)?;
        }
        encoded.set_slice(0, encoded.len(), &refreshed)?;
    }
    let body = PyString::new(py, ", ").call_method1("join", (encoded,))?;
    let source = if new
        && matches!(
            step.as_any().get_item("kind")?.extract::<&str>()?,
            "search" | "page" | "youtube" | "mcp" | "knowledge"
        )
        && !step.contains("error")?
        && !step.contains("refused")?
        && !step.contains("waiting")?
    {
        let item = PyDict::new(py);
        for field in ["kind", "query", "url", "title", "server", "tool", "sources"] {
            if let Some(value) = step.get_item(field)? {
                item.set_item(field, value)?;
            }
        }
        Some(item)
    } else {
        None
    };
    Ok((format!("[{}]", body.extract::<&str>()?), source))
}

#[pyfunction]
pub fn chat_end(
    ending: &Value<'_>,
    calls: bool,
    text: &str,
    content: &Value<'_>,
    mcp: bool,
    continuing: bool,
) -> PyResult<Option<&'static str>> {
    let empty = crate::text::trim(text).is_empty();
    let length = ending.eq("length")?;
    let blank = || -> PyResult<bool> { Ok(!content.call_method0("strip")?.is_truthy()?) };
    if mcp && empty && !length && blank()? {
        return Ok(Some("empty"));
    }
    if ending.is_none() {
        return Ok(Some("lost"));
    }
    if empty && !length && (calls || ending.eq("tool_calls")?) {
        return Ok(Some("empty"));
    }
    if empty && continuing && ending.eq("stop")? {
        return Ok(Some(if blank()? { "empty" } else { "length" }));
    }
    Ok(length.then_some("length"))
}

#[pyfunction]
pub fn chat_metrics<'py>(
    params: &Dict<'py>,
    usage: &Dict<'py>,
    generated: Option<f64>,
    spent: i64,
    elapsed: f64,
) -> PyResult<Dict<'py>> {
    let ms = |seconds: f64| (seconds * 1000.).round_ties_even() as i64;
    let out = PyDict::new(params.py());
    if !params.is_empty() {
        out.set_item("applied_parameters", params)?;
    }
    out.set_item("usage", (!usage.is_empty()).then_some(usage))?;
    out.set_item("gen_ms", generated.map(ms))?;
    out.set_item("total_ms", spent.saturating_add(ms(elapsed)))?;
    Ok(out)
}

#[pyfunction]
pub fn token_report<'py>(
    previous: &Dict<'py>,
    usage: &Dict<'py>,
    reported: &Value<'py>,
) -> PyResult<Option<Value<'py>>> {
    let (Some(input), Some(output)) = (usage.get_item("in")?, usage.get_item("out")?) else {
        return Ok(None);
    };
    let mut total = input.add(output)?;
    for key in ["in", "out"] {
        if let Some(value) = previous.get_item(key)? {
            total = total.add(value)?;
        }
    }
    Ok((reported.is_none() || total.gt(reported)?).then_some(total))
}

#[pyfunction]
pub fn usage_detail(detail: &List<'_>, marks: Vec<String>) -> PyResult<bool> {
    for row in detail {
        if !(is(&row, &["type"], "extra_forbidden") || is(&row, &["type"], "value_error.extra")) {
            return Ok(false);
        }
        let Some(loc) = at(&row, &["loc"]).and_then(|v| v.cast_into::<PyList>().ok()) else {
            return Ok(false);
        };
        if !marks.iter().any(|mark| loc.contains(mark).unwrap_or(false)) {
            return Ok(false);
        }
    }
    Ok(!detail.is_empty())
}

#[pyfunction]
pub fn dialog_marks<'py>(row: &Value<'py>, alive: &Value<'py>) -> PyResult<Dict<'py>> {
    let streaming = row.get_item("status")?.eq("streaming")?;
    let busy =
        streaming && (row.get_item("via")?.eq("server")? || alive.call1((row,))?.is_truthy()?);
    let asking = row.get_item("asking")?.is_truthy()?;
    let seen = row.get_item("seen")?;
    let unread = !asking
        && !seen.is_none()
        && row.get_item("role")?.eq("assistant")?
        && !streaming
        && row.get_item("updated")?.gt(seen)?;
    Ok(obj!(row.py(), "busy" => busy, "asking" => asking, "unread" => unread))
}

#[pyfunction]
pub fn reminder_plan<'py>(
    intervals: &Dict<'py>,
    muted: &Value<'py>,
    screen: &Value<'py>,
    sent: &Dict<'py>,
    times: (f64, f64, f64),
    maximum: usize,
) -> PyResult<(Bound<'py, PySet>, Dict<'py>)> {
    let (now, created, seen) = times;
    let due = PySet::empty(intervals.py())?;
    let updates = PyDict::new(intervals.py());
    for (digest, interval) in intervals {
        let (count, last) = match sent.get_item(&digest)? {
            Some(info) => info.extract::<(usize, f64)>()?,
            None => (0, created),
        };
        if screen.contains(&digest)? {
            updates.set_item(digest, (count, now))?;
        } else if interval.is_truthy()?
            && count < maximum
            && !muted.contains(&digest)?
            && interval.le(now - last.max(seen))?
        {
            due.add(&digest)?;
            updates.set_item(digest, (count + 1, now))?;
        }
    }
    Ok((due, updates))
}

#[pyfunction]
pub fn paused_turn<'py>(
    task: &Value<'py>,
    call: &Value<'py>,
    view: &Value<'py>,
    messages: &Value<'py>,
    target: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let py = task.py();
    let targets = PyDict::new(py);
    let serialize = |c: &Value<'py>| -> PyResult<Dict<'py>> {
        let name = c.getattr("name")?;
        let location = target.call1((task, &name))?;
        if !location.is_none() {
            targets.set_item(&name, location)?;
        }
        Ok(
            obj!(py, "id" => c.getattr("id")?, "name" => name, "arguments" => c.getattr("arguments")?),
        )
    };
    let first = serialize(call)?;
    let rest = PyList::empty(py);
    for c in task.getattr("rest")?.try_iter()? {
        rest.append(serialize(&c?)?)?;
    }
    let conn = task.getattr("conn")?;
    let conn_id = if conn.is_truthy()? {
        Some(conn.getattr("id")?)
    } else {
        None
    };
    let mut seen = task
        .getattr("seen")?
        .try_iter()?
        .map(|s| s?.extract::<String>())
        .collect::<PyResult<Vec<_>>>()?;
    seen.sort();
    let out = obj!(py, "messages" => messages, "call" => first, "rounds" => task.getattr("rounds")?,
        "seen" => seen, "steps" => task.getattr("steps")?, "rest" => rest, "index" => task.getattr("index")?,
        "targets" => targets, "view" => view, "conn_id" => conn_id, "model" => task.getattr("model")?);
    let sid = task.getattr("mcp_model_sid")?;
    if !sid.is_none() {
        out.set_item("mcp_model_sid", sid)?;
        out.set_item("mcp_model_target", task.getattr("mcp_model_target")?)?;
    }
    for field in ["parts", "part_round", "history_end", "compacted", "forced"] {
        out.set_item(field, task.getattr(field)?)?;
    }
    out.set_item("images", task.getattr("round_images")?)?;
    Ok(out)
}

#[pyfunction]
pub fn paused_view<'py>(
    row: &Value<'py>,
    view: &Dict<'py>,
    fields: Vec<String>,
) -> PyResult<Dict<'py>> {
    let out = obj!(row.py(), "id" => row.get_item("id")?, "kind" => row.get_item("kind")?);
    if let Some(text) = view.get_item("memory_text")? {
        out.set_item("memory_text", text)?;
    } else {
        for name in fields {
            out.set_item(&name, view.get_item(&name)?)?;
        }
    }
    Ok(out)
}
