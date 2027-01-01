//! Настройки и проекции диалога, выдача запроса браузеру и продолжение хода.
use crate::conversation::conversation_title;
use crate::dialogs::skill_mark;
use crate::digests::sha256_hex;
use pyo3::exceptions::{PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyInt, PySlice, PyString};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;

fn settings<'py>(raw: &Value<'py>) -> PyResult<Dict<'py>> {
    if !raw.is_truthy()? {
        return Ok(PyDict::new(raw.py()));
    }
    Ok(crate::agent_json::json_decode(raw)?.cast_into::<PyDict>()?)
}

#[pyfunction]
pub(crate) fn turn_parameters<'py>(
    profile: &Dict<'py>,
    raw: &Value<'py>,
    reasoning: &Dict<'py>,
    keep_none: bool,
) -> PyResult<(Dict<'py>, Dict<'py>)> {
    let sampling = settings(raw)?;
    let params = profile.copy()?;
    for (key, value) in &sampling {
        if !key.eq("reasoning_effort")? {
            params.set_item(key, value)?;
        }
    }
    for (key, value) in reasoning {
        if keep_none || !value.is_none() {
            params.set_item(key, value)?;
        }
    }
    Ok((sampling, params))
}

#[pyfunction]
pub(super) fn browser_turn<'py>(
    ids: (Value<'py>, Value<'py>),
    url: &Value<'py>,
    model: &Value<'py>,
    messages: &Value<'py>,
    params: &Dict<'py>,
    sampling: &Dict<'py>,
    thinking: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let out = obj!(url.py(),"user_message_id"=>ids.0,"assistant_message_id"=>ids.1,"url"=>url,"model"=>model,
                 "messages"=>messages,"params"=>params,"sampling"=>sampling.keys());
    if !thinking.is_none() {
        out.set_item("thinking", thinking)?;
    }
    Ok(out)
}

#[pyfunction]
pub(crate) fn browser_answer(row: &Value<'_>, body: &Value<'_>) -> PyResult<&'static str> {
    if !row.get_item("role")?.eq("assistant")? || !row.get_item("via")?.eq("browser")? {
        return Ok("conflict");
    }
    let status = row.get_item("status")?;
    if status.eq(body.getattr("status")?)?
        && row.get_item("content")?.eq(body.getattr("content")?)?
    {
        return Ok("saved");
    }
    Ok(if status.eq("streaming")? {
        "new"
    } else {
        "conflict"
    })
}

fn stripped<'py>(value: &Value<'py>) -> PyResult<Option<Value<'py>>> {
    if value.is_none() {
        return Ok(None);
    }
    let s = value.call_method0("strip")?;
    Ok(s.is_truthy()?.then_some(s))
}

#[pyfunction]
pub(super) fn browser_answer_fields<'py>(body: &Value<'py>) -> PyResult<Dict<'py>> {
    let py = body.py();
    let error = if body.getattr("status")?.eq("error")? {
        stripped(&body.getattr("error")?)?
    } else {
        None
    };
    let out = obj!(py,"error"=>error,"gen_ms"=>body.getattr("gen_ms")?,"total_ms"=>body.getattr("total_ms")?);
    for key in ["usage", "applied_parameters"] {
        let model = body.getattr(key)?;
        let value = if model.is_truthy()? {
            let kwargs = obj!(py,"exclude_none"=>true);
            if key == "usage" {
                kwargs.set_item("by_alias", true)?;
            }
            Some(model.call_method("model_dump", (), Some(&kwargs))?)
        } else {
            None
        };
        out.set_item(key, value)?;
    }
    Ok(out)
}

#[pyfunction]
pub(crate) fn dialog_title<'py>(
    previous: &Value<'py>,
    body: &Value<'py>,
    raw: &Value<'py>,
    maximum: usize,
) -> PyResult<Option<Value<'py>>> {
    if previous.is_truthy()? {
        return Ok(Some(previous.clone()));
    }
    if body.getattr("regenerate")?.is_truthy()? {
        return Ok(None);
    }
    if let Some(title) = conversation_title(body.getattr("text")?.extract()?, maximum) {
        return Ok(Some(PyString::new(body.py(), &title).into_any()));
    }
    skill_mark(raw)?
        .map(|v| v.as_any().get_item("name"))
        .transpose()
}

#[pyfunction]
pub(super) fn dialog_model_changed(
    current: &Value<'_>,
    previous: &Value<'_>,
    protection: bool,
) -> PyResult<bool> {
    for key in ["connection_id", "model", "mcp_model_sid", "protected_used"] {
        if (key != "protected_used" || protection)
            && !current.get_item(key)?.eq(previous.get_item(key)?)?
        {
            return Ok(true);
        }
    }
    Ok(false)
}

#[pyfunction]
pub(super) fn dialog_patch_fields<'py>(body: &Value<'py>) -> PyResult<Dict<'py>> {
    let out = PyDict::new(body.py());
    if body.getattr("model_fields_set")?.contains("title")? {
        out.set_item("title", stripped(&body.getattr("title")?)?)?;
    }
    let pinned = body.getattr("pinned")?;
    if !pinned.is_none() {
        out.set_item("pinned", u8::from(pinned.is_truthy()?))?;
    }
    Ok(out)
}

#[pyfunction]
pub(super) fn dialog_profile_fields<'py>(body: &Value<'py>) -> PyResult<Dict<'py>> {
    let sent = body.getattr("model_fields_set")?;
    let out = PyDict::new(body.py());
    for key in ["web", "thinking"] {
        let value = body.getattr(key)?;
        if !value.is_none() {
            out.set_item(key, u8::from(value.is_truthy()?))?;
        }
    }
    if sent.contains("effort")? {
        out.set_item("effort", body.getattr("effort")?)?;
    }
    if sent.contains("sampling")? {
        let model = body.getattr("sampling")?;
        let value = if model.is_truthy()? {
            let kwargs = obj!(body.py(),"exclude_none"=>true);
            Some(model.call_method("model_dump_json", (), Some(&kwargs))?)
        } else {
            None
        };
        out.set_item("sampling", value)?;
    }
    if sent.contains("role_id")? {
        out.set_item("role_id", body.getattr("role_id")?)?;
    }
    Ok(out)
}

#[pyfunction]
pub(super) fn dialog_page_view<'py>(
    page: &Dict<'py>,
    row: &Value<'py>,
    view: &Value<'py>,
    media: &Value<'py>,
    count: usize,
    knowledge: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let out = page.copy()?;
    out.set_item("chat", view)?;
    out.set_item("media", media)?;
    out.set_item("file_count", count)?;
    out.set_item("knowledge", knowledge)?;
    let summary = if row.get_item("summary")?.is_none() {
        None
    } else {
        Some(obj!(row.py(),"upto"=>row.get_item("summary_upto")?,"at"=>row.get_item("summary_at")?))
    };
    out.set_item("summary", summary)?;
    Ok(out)
}

#[pyfunction]
pub(super) fn dialog_source_flags<'py>(
    out: &Dict<'py>,
    row: &Value<'py>,
    conn: &Value<'py>,
    local: bool,
    dropped: bool,
    consent_free: bool,
) -> PyResult<Dict<'py>> {
    let result = out.copy()?;
    if conn.is_none() {
        result.set_item("closed_connection_id", row.get_item("connection_id")?)?;
        result.set_item("connection_id", row.py().None())?;
    } else {
        result.set_item("closed_connection_id", row.py().None())?;
    }
    result.set_item("local", local)?;
    result.set_item("dropped", dropped)?;
    for key in ["cleaner", "routed", "proxied"] {
        result.set_item(key, !conn.is_none() && conn.getattr(key)?.is_truthy()?)?;
    }
    result.set_item("transcript_consent_free", consent_free)?;
    result.set_item("web", row.get_item("web")?.is_truthy()?)?;
    Ok(result)
}

#[pyfunction]
pub(super) fn turn_history_policy(
    history: &Dict<'_>,
    accepts: bool,
) -> PyResult<Option<&'static str>> {
    let mut cleaner = false;
    for (_, group) in history {
        for item in group.try_iter()? {
            let item = item?;
            if !accepts && item.get_item("message_role")?.eq("user")? {
                return Ok(Some("attachments"));
            }
            cleaner = cleaner || item.get_item("cleaner_used")?.is_truthy()?;
        }
    }
    Ok(cleaner.then_some("cleaner"))
}

#[pyfunction]
pub(super) fn pending_answer<'py>(
    view: &Value<'py>,
    raw: &Value<'py>,
) -> PyResult<Option<Value<'py>>> {
    let Some(answer) = stripped(raw)? else {
        return Ok(None);
    };
    let valid =
        view.get_item("allow_text")?.is_truthy()? || view.get_item("options")?.contains(&answer)?;
    Ok(valid.then_some(answer))
}

#[pyfunction]
pub(crate) fn pending_signature(pending_id: &Value<'_>, body: &Value<'_>) -> PyResult<String> {
    let py = body.py();
    let fields = (
        "pending",
        pending_id,
        body.getattr("action")?,
        body.getattr("answer")?,
    );
    let raw = crate::agent_json::compact_json(fields.into_pyobject(py)?.as_any(), false)?;
    sha256_hex(&raw.call_method0("encode")?)
}

#[pyfunction]
pub(crate) fn pending_resume_fields<'py>(
    message: &Value<'py>,
    payload: &Dict<'py>,
    kind: &Value<'py>,
    action: &Value<'py>,
    answer: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let py = message.py();
    let resume = obj!(py,"kind"=>kind,"action"=>action,"answer"=>answer);
    resume.update(payload.as_mapping())?;
    let millis = message.get_item("gen_ms")?.extract::<Option<f64>>()?;
    let out = obj!(py,"messages"=>payload.as_any().get_item("messages")?, "content"=>message.get_item("content")?,
                 "steps"=>payload.as_any().get_item("steps")?, "usage"=>settings(&message.get_item("usage")?)?,
                 "gen_sec"=>millis.map(|v|v/1000.), "resume"=>resume);
    for (key, field, default) in [
        ("reasoning", "reasoning", PyString::new(py, "").into_any()),
        (
            "reasoning_sec",
            "reasoning_sec",
            0.0f64.into_pyobject(py)?.into_any(),
        ),
        ("spent_ms", "total_ms", 0i64.into_pyobject(py)?.into_any()),
    ] {
        let value = message.get_item(field)?;
        out.set_item(key, if value.is_truthy()? { value } else { default })?;
    }
    Ok(out)
}

#[pyfunction]
pub(super) fn chat_prompt_date(
    d: &Value<'_>,
    zone: &str,
    weekdays: &Value<'_>,
    months: &Value<'_>,
) -> PyResult<String> {
    let label = if zone == "Europe/Moscow" {
        "Москва"
    } else {
        zone
    };
    let day = weekdays.get_item(d.call_method0("weekday")?)?;
    let month = months.get_item(d.getattr("month")?.extract::<usize>()?.saturating_sub(1))?;
    Ok(format!(
        "Сегодня {day}, {} {month} {} года ({label}).",
        d.getattr("day")?,
        d.getattr("year")?
    ))
}

#[pyfunction]
pub(crate) fn chat_tool_rounds(
    row: &Value<'_>,
    default: i64,
    minimum: i64,
    maximum: i64,
) -> PyResult<i64> {
    let py = row.py();
    let value = if row.is_none() {
        default.into_pyobject(py)?.into_any()
    } else {
        match py.get_type::<PyInt>().call1((row.get_item(0)?,)) {
            Ok(v) => v,
            Err(e)
                if e.is_instance_of::<PyTypeError>(py) || e.is_instance_of::<PyValueError>(py) =>
            {
                return Ok(default);
            }
            Err(e) => return Err(e),
        }
    };
    if value.lt(minimum)? {
        return Ok(minimum.min(maximum));
    }
    if value.gt(maximum)? {
        return Ok(maximum);
    }
    value.extract()
}

#[pyfunction]
pub(super) fn chat_history_excerpt<'py>(
    text: &Value<'py>,
    maximum: usize,
    cut: &Value<'py>,
) -> PyResult<Value<'py>> {
    if text.len()? <= maximum {
        return Ok(text.clone());
    }
    text.get_item(PySlice::new(text.py(), 0, maximum as isize, 1))?
        .add(cut)
}

#[pyfunction]
pub(crate) fn chat_summary_head<'py>(
    summary: &Value<'py>,
    skill: &Value<'py>,
    template: &Value<'py>,
) -> PyResult<Value<'py>> {
    let head = template.call_method1("format", (summary,))?;
    if skill.is_truthy()? {
        skill.add(PyString::new(summary.py(), "\n\n"))?.add(head)
    } else {
        Ok(head)
    }
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(turn_parameters, m)?)?;
    m.add_function(wrap_pyfunction!(browser_turn, m)?)?;
    m.add_function(wrap_pyfunction!(browser_answer, m)?)?;
    m.add_function(wrap_pyfunction!(browser_answer_fields, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_title, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_model_changed, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_patch_fields, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_profile_fields, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_page_view, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_source_flags, m)?)?;
    m.add_function(wrap_pyfunction!(turn_history_policy, m)?)?;
    m.add_function(wrap_pyfunction!(pending_answer, m)?)?;
    m.add_function(wrap_pyfunction!(pending_signature, m)?)?;
    m.add_function(wrap_pyfunction!(pending_resume_fields, m)?)?;
    m.add_function(wrap_pyfunction!(chat_prompt_date, m)?)?;
    m.add_function(wrap_pyfunction!(chat_tool_rounds, m)?)?;
    m.add_function(wrap_pyfunction!(chat_history_excerpt, m)?)?;
    m.add_function(wrap_pyfunction!(chat_summary_head, m)?)?;
    Ok(())
}
