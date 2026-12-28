//! Состояние рассуждений, счётчики потока, лимиты окна и сборка запроса круга.
use crate::context::{estimate_tokens, model_usage};
use crate::generation::{ToolCalls, reported_params};
use crate::requests::sane_strings;
use crate::schema::{at, is, items};
use crate::turn::spec_tokens;
use crate::turn_text::TurnText;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyList, PySet, PySlice};
use regex::Regex;
use std::sync::LazyLock;

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;

#[pyfunction]
pub fn thought_fragment<'py>(
    task: &Value<'py>,
    piece: &Value<'py>,
    now: f64,
    limits: &Value<'py>,
    is_local: &Value<'py>,
) -> PyResult<(&'static str, Option<Value<'py>>)> {
    let py = task.py();
    if task.getattr("thinking")?.is(PyBool::new(py, false)) {
        let stray = task.getattr("stray")?.add(piece.len()?)?;
        task.setattr("stray", &stray)?;
        if stray.gt(limits.getattr("STRAY_MAX")?)? {
            return Ok(("loop", None));
        }
        let elapsed = now - task.getattr("thought")?.extract::<f64>()?;
        if limits.getattr("THINK_EVERY_SEC")?.le(elapsed)? {
            task.setattr("thought", now)?;
            return Ok(("pulse", None));
        }
        return Ok(("skip", None));
    }
    let fresh = task.getattr("think_from")?.is_none();
    if fresh {
        task.setattr("think_from", now)?;
    }
    if task.getattr("reasoning_cut")?.is_truthy()? {
        return Ok(("skip", None));
    }
    let prior = task.getattr("reasoning")?;
    let piece = if fresh && prior.is_truthy()? {
        pyo3::types::PyString::new(py, "\n\n").add(piece)?
    } else {
        piece.clone()
    };
    let remaining = limits.getattr("REASONING_MAX")?.extract::<isize>()? - prior.len()? as isize;
    let (action, shown) = if remaining >= piece.len()? as isize {
        ("save", piece)
    } else {
        let shown = piece.get_item(PySlice::new(py, 0, remaining, 1))?;
        let conn = task.getattr("conn")?;
        if !conn.is_none()
            && is_local
                .call1((conn, task.getattr("model")?))?
                .is_truthy()?
        {
            ("stop", shown)
        } else {
            task.setattr("reasoning_cut", true)?;
            ("cut", shown.add(limits.getattr("REASONING_CUT")?)?)
        }
    };
    if shown.is_truthy()? {
        if let Ok(buffer) = prior.cast::<TurnText>() {
            buffer.try_borrow_mut()?.append(shown.extract()?);
        } else {
            task.setattr("reasoning", prior.add(&shown)?)?;
        }
    }
    Ok((action, Some(shown)))
}

#[pyfunction]
pub fn stream_usage<'py>(
    chunk: &Dict<'py>,
    params: Option<&Dict<'py>>,
    usage: &Dict<'py>,
) -> PyResult<bool> {
    if let Some(params) = params {
        if let Some(raw) = chunk.get_item("applied_parameters")? {
            params.update(reported_params(&raw)?.as_mapping())?;
        }
    }
    if let Some(raw) = chunk
        .get_item("usage")?
        .and_then(|v| v.cast_into::<PyDict>().ok())
    {
        usage.update(model_usage(chunk.py(), &raw)?.as_mapping())?;
        return Ok(true);
    }
    Ok(false)
}

#[pyfunction]
pub fn accumulate_usage(prior: &Dict<'_>, usage: &Dict<'_>) -> PyResult<()> {
    for (key, value) in usage {
        let sum = match prior.get_item(&key)? {
            Some(prev) => prev.add(value)?,
            None => value,
        };
        prior.set_item(key, sum)?;
    }
    Ok(())
}

#[pyfunction]
pub fn reply_calls(mut calls: PyRefMut<'_, ToolCalls>, reply: &Dict<'_>) -> PyResult<bool> {
    for (index, call) in items(reply.get_item("tool_calls")?).enumerate() {
        let Ok(call) = call.cast::<PyDict>() else {
            continue;
        };
        let row = sane_strings(call)?;
        if let Some(function) = row
            .get_item("function")?
            .and_then(|v| v.cast_into::<PyDict>().ok())
        {
            row.set_item("function", sane_strings(&function)?)?;
        }
        row.set_item("index", index)?;
        if !calls.extend(PyList::new(reply.py(), [row])?.as_any())? {
            return Ok(false);
        }
    }
    Ok(true)
}

#[pyfunction]
pub fn tool_refusal(text: &str, builtin_only: bool, rejected: Vec<String>) -> Option<&'static str> {
    static REFUSAL: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(concat!(
            r"(?:tools?|tool[_ ]choice).{0,40}(?:not supported|unsupported|not enabled|requires)",
            r"|(?:does not|doesn't|cannot) support (?:tools?|function calling)",
            r"|(?:not supported|unsupported).{0,20}(?:tools?|tool[_ ]choice)"
        ))
        .unwrap()
    });
    let lower = text.to_lowercase();
    if builtin_only && (lower.contains("tool") || rejected.iter().any(|m| lower.contains(m))) {
        Some("builtin")
    } else {
        REFUSAL.is_match(&lower).then_some("unsupported")
    }
}

#[pyfunction]
pub fn round_payload<'py>(
    params: &Dict<'py>,
    model: &Value<'py>,
    messages: &Value<'py>,
    specs: &Value<'py>,
    thinking: Option<bool>,
    mcp: Option<(i64, i64, f64, i64)>,
) -> PyResult<Option<Dict<'py>>> {
    let py = params.py();
    let payload = params.copy()?;
    payload.set_item("model", model)?;
    payload.set_item("messages", messages)?;
    payload.set_item("stream", true)?;
    if specs.is_truthy()? {
        payload.set_item("tools", specs)?;
        payload.set_item("tool_choice", "auto")?;
    }
    if let Some((limit, size, ratio, output)) = mcp {
        let available = limit - size - estimate_tokens(py, messages, ratio)? as i64;
        if available < 1 {
            return Ok(None);
        }
        payload.set_item("max_tokens", available.min(output))?;
    }
    if let Some(enabled) = thinking {
        payload.set_item(
            "chat_template_kwargs",
            obj!(py, "enable_thinking" => enabled),
        )?;
    }
    Ok(Some(payload))
}

#[pyfunction]
pub fn compact_budget(
    request: &List<'_>,
    specs: &Value<'_>,
    params: &Dict<'_>,
    ratio: f64,
    limit: i64,
    reserve: i64,
    threshold: f64,
) -> PyResult<(i64, i64, usize, usize)> {
    let mut output = reserve;
    for key in ["max_tokens", "max_completion_tokens"] {
        if let Some(value) = params.get_item(key)? {
            output = output.max(value.extract()?);
        }
    }
    let budget = limit - output;
    let py = request.py();
    let overhead =
        estimate_tokens(py, &request.get_slice(0, 1), ratio)? + spec_tokens(specs, ratio)?;
    let used = estimate_tokens(py, &request.get_slice(1, request.len()), ratio)? + overhead;
    Ok((budget, (budget as f64 * threshold) as i64, overhead, used))
}

fn spec_name<'py>(spec: &Value<'py>) -> PyResult<Value<'py>> {
    spec.get_item("function")?.get_item("name")
}

#[pyfunction]
pub fn offered_calls<'py>(specs: &List<'py>, parsed: &List<'py>) -> PyResult<List<'py>> {
    let offered = PySet::empty(specs.py())?;
    for spec in specs {
        offered.add(spec_name(&spec)?)?;
    }
    let out = PyList::empty(specs.py());
    for call in parsed {
        if offered.contains(call.getattr("name")?)? {
            out.append(call)?;
        }
    }
    Ok(out)
}

#[pyfunction]
pub fn part_offers<'py>(
    web: &List<'py>,
    mcp: &List<'py>,
    confirm_hint: &Value<'py>,
    builtin: &List<'py>,
    excluded: &Value<'py>,
) -> PyResult<List<'py>> {
    let out = web.get_slice(0, web.len());
    for spec in mcp {
        let hint = confirm_hint.call1((spec_name(&spec)?,))?;
        if !hint.is_truthy()? || hint.call_method1("get", ("confirm",))?.is_none() {
            out.append(spec)?;
        }
    }
    for spec in builtin {
        if !excluded.contains(spec_name(&spec)?)? {
            out.append(spec)?;
        }
    }
    Ok(out)
}

#[pyfunction]
pub fn result_images<'py>(ids: &List<'py>, note: &str) -> PyResult<Dict<'py>> {
    let py = ids.py();
    let content = PyList::new(py, [obj!(py, "type" => "text", "text" => note)])?;
    for id in ids {
        content.append(obj!(py, "type" => "image_url", "media_id" => id))?;
    }
    Ok(obj!(py, "role" => "user", "content" => content))
}

#[pyfunction]
pub fn model_vision(passport: &Value<'_>, model: &str) -> bool {
    items(at(passport, &["models"])).any(|item| {
        is(&item, &["id"], model)
            && items(at(&item, &["caps"])).any(|cap| is(&cap, &["name"], "vision"))
    })
}

#[pyfunction]
pub fn chat_done<'py>(
    status: &str,
    reasoning_sec: &Value<'py>,
    metrics: Option<&Dict<'py>>,
) -> PyResult<Dict<'py>> {
    let py = reasoning_sec.py();
    let out = obj!(py, "status" => status);
    if !reasoning_sec.is_none() {
        out.set_item("reasoning_sec", reasoning_sec)?;
    }
    for key in ["usage", "gen_ms", "total_ms"] {
        out.set_item(key, py.None())?;
    }
    if let Some(metrics) = metrics {
        out.update(metrics.as_mapping())?;
    }
    Ok(out)
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub fn windows_cache<'py>(
    cache: &Dict<'py>,
    key: &Value<'py>,
    model: &Value<'py>,
    now: f64,
    retry: f64,
    ttl: f64,
    rotating: bool,
    sending: bool,
) -> PyResult<Option<(bool, Option<Value<'py>>)>> {
    let mut expired = Vec::new();
    for (k, entry) in cache {
        let (at, lengths) = entry.extract::<(f64, Value<'py>)>()?;
        let duration = if lengths.is_none() { retry } else { ttl };
        if !(0.0..duration).contains(&(now - at)) {
            expired.push(k);
        }
    }
    for old in expired {
        cache.del_item(old)?;
    }
    if let Some(entry) = cache.get_item(key)? {
        let (at, lengths) = entry.extract::<(f64, Value<'py>)>()?;
        if !rotating || (!sending && now - at < 5.) {
            if lengths.is_none() {
                return Ok(Some((false, None)));
            }
            return Ok(Some((true, lengths.cast::<PyDict>()?.get_item(model)?)));
        }
    }
    Ok(None)
}

#[pyfunction]
pub fn no_tools_cache(
    cache: &Dict<'_>,
    key: &Value<'_>,
    now: f64,
    ttl: f64,
    maximum: usize,
) -> PyResult<()> {
    let mut expired = Vec::new();
    for (k, at) in cache {
        if now - at.extract::<f64>()? >= ttl {
            expired.push(k);
        }
    }
    for old in expired {
        cache.del_item(old)?;
    }
    if !cache.contains(key)? && cache.len() >= maximum {
        if let Some((oldest, _)) = cache.iter().next() {
            cache.del_item(oldest)?;
        }
    }
    cache.set_item(key, now)
}
