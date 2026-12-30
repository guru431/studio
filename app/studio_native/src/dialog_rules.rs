//! Порядок проверок профиля, продолжения хода, приёма MCP и проекции разделов по ссылке.
use crate::agent_json::json_bytes;
use crate::context::model_usage;
use crate::digests::sha256_hex;
use crate::generation::reported_params;
use crate::requests::sane_text;
use crate::share_views::{shared_item, shared_speech};
use crate::snapshots::{shared_pages, shared_segments, shared_translation};
use crate::streaming::accumulate_usage;
use crate::text::trim;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyBytes, PySlice, PyString};
use pyo3::types::{PyDict, PyList};
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;

#[pyfunction]
pub(super) fn dialog_profile_target<'py>(
    body: &Value<'py>,
) -> PyResult<Option<(Value<'py>, Option<Value<'py>>)>> {
    let sent = body.getattr("model_fields_set")?;
    let conn = body.getattr("connection_id")?;
    let raw = body.getattr("model")?;
    let model = if raw.is_truthy()? && raw.call_method0("strip")?.is_truthy()? {
        Some(raw)
    } else {
        None
    };
    let switch = (sent.contains("connection_id")? && !conn.is_none())
        || (sent.contains("model")? && model.is_some());
    Ok(switch.then_some((conn, model)))
}

type Checks<'py> = (Value<'py>, Value<'py>, Value<'py>);
#[pyfunction]
pub(super) fn dialog_profile_issue(
    body: &Value<'_>,
    row: &Value<'_>,
    destination: &Value<'_>,
    conn: &Value<'_>,
    item: &Value<'_>,
    controls: &Value<'_>,
    checks: Checks<'_>,
) -> PyResult<Option<&'static str>> {
    let (web, thinking, effort) = checks;
    if body.getattr("web")?.is_truthy()? {
        if !conn.is_none() && conn.getattr("cleaner")?.is_truthy()? {
            return Ok(Some("cleaner"));
        }
        if row.get_item("protected_used")?.is_truthy()?
            || (!item.is_none() && item.get_item("protected")?.is_truthy()?)
        {
            return Ok(Some("protected"));
        }
        if !web.call1((conn,))?.is_truthy()? {
            return Ok(Some("cleaner_web"));
        }
        if !destination.get_item("mcp_model_sid")?.is_none()
            && !controls.get_item("mcp_ok")?.is_truthy()?
        {
            return Ok(Some("tools"));
        }
    }
    if !body.getattr("thinking")?.is_none() {
        let mode = if conn.is_none() {
            controls.get_item("thinking_ok")?
        } else {
            thinking.call1((conn, destination.get_item("model")?))?
        };
        if !mode.is_truthy()? {
            return Ok(Some("thinking"));
        }
    }
    if body.getattr("model_fields_set")?.contains("effort")? {
        let value = body.getattr("effort")?;
        let supported = if conn.is_none() {
            controls.get_item("effort_levels")?.contains(&value)?
        } else {
            effort.call1((conn,))?.is_truthy()?
        };
        if !value.is_none() && !supported {
            return Ok(Some("effort"));
        }
    }
    Ok(None)
}

#[pyfunction]
pub(super) fn dialog_tool_support(
    ids: &Value<'_>,
    changes: &Dict<'_>,
    row: &Value<'_>,
    conn: &Value<'_>,
) -> PyResult<bool> {
    if !ids.is_truthy()? {
        return Ok(true);
    }
    let sid = changes.call_method1("get", ("mcp_model_sid", row.get_item("mcp_model_sid")?))?;
    Ok(sid.is_truthy()?
        || (!conn.is_none()
            && conn.getattr("proxied")?.is_truthy()?
            && !conn.getattr("cleaner")?.is_truthy()?))
}

#[pyfunction]
fn dialog_skill_valid(body: &Value<'_>) -> PyResult<bool> {
    let keep = body.getattr("skill_keep")?.is_truthy()?;
    Ok((body.getattr("skill_id")?.is_none()
        || (!keep && !body.getattr("regenerate")?.is_truthy()?))
        && (!keep || !body.getattr("edit")?.is_none()))
}

#[pyfunction]
pub(super) fn dialog_pending_model(
    payload: &Value<'_>,
    model: &Value<'_>,
    sid: &Value<'_>,
    conn: &Value<'_>,
) -> PyResult<bool> {
    if !model.eq(payload.get_item("model")?)?
        || !sid.eq(payload.call_method1("get", ("mcp_model_sid",))?)?
    {
        return Ok(false);
    }
    Ok(!sid.is_none()
        || (!conn.is_none()
            && conn.getattr("id")?.eq(payload.get_item("conn_id")?)?
            && conn.getattr("proxied")?.is_truthy()?
            && !conn.getattr("cleaner")?.is_truthy()?))
}

#[pyfunction]
pub(crate) fn dialog_mcp_usage<'py>(
    task: &Value<'py>,
    text: &Bound<'py, PyString>,
    usage: &Dict<'py>,
    reply: &Dict<'py>,
    silent: bool,
    started: f64,
    now: &Value<'py>,
) -> PyResult<Value<'py>> {
    let text = sane_text(text)?;
    if !silent {
        let duration = task
            .getattr("gen_sec")?
            .extract::<Option<f64>>()?
            .unwrap_or_default();
        let elapsed = (now.call0()?.extract::<f64>()? - started).max(0.);
        task.setattr("gen_sec", duration + elapsed)?;
        let params = reported_params(&reply.call_method1("get", ("applied_parameters",))?)?;
        task.getattr("applied_parameters")?
            .cast::<PyDict>()?
            .update(params.as_mapping())?;
        let spent = model_usage(task.py(), usage)?;
        task.call_method1("_report_tokens", (&spent,))?;
        accumulate_usage(task.getattr("usage")?.cast()?, &spent)?;
    }
    Ok(text)
}

#[pyfunction]
pub(crate) fn dialog_end_round<'py>(
    ending: &Value<'py>,
    calls: &Value<'py>,
    text: &Value<'py>,
    continuing: &Value<'py>,
    constructor: &Value<'py>,
) -> PyResult<Value<'py>> {
    let py = calls.py();
    let mut reason = ending.clone();
    if let Some(recovery) = continuing.extract::<Option<bool>>()? {
        if !ending.is_truthy()? {
            reason = if !trim(text.extract()?).is_empty() || recovery {
                PyString::new(py, "stop").into_any()
            } else {
                py.None().into_bound(py)
            };
        }
    }
    let out = PyList::empty(py);
    for call in calls.try_iter()? {
        let call = call?;
        out.append(constructor.call1((
            call.get_item(0)?,
            call.get_item(1)?,
            call.get_item(2)?,
        ))?)?;
    }
    Ok((py.None(), reason, out, text).into_pyobject(py)?.into_any())
}

#[pyfunction]
fn dialog_tool_batch<'py>(calls: &Value<'py>, constructor: &Value<'py>) -> PyResult<List<'py>> {
    let out = PyList::empty(calls.py());
    for call in calls.try_iter()? {
        let call = call?;
        out.append(constructor.call1(("", call.get_item(0)?, call.get_item(1)?))?)?;
    }
    Ok(out)
}

type Record<'py> = (Option<&'static str>, Option<(Dict<'py>, List<'py>)>);

#[pyfunction]
pub(super) fn dialog_shared_record<'py>(
    kind: &str,
    row: &Value<'py>,
    content: &Value<'py>,
    uid: &Value<'py>,
    source: bool,
    media: &Value<'py>,
    display: (Value<'py>, Value<'py>),
) -> PyResult<Record<'py>> {
    let py = row.py();
    let (terminal, placeholder) = display;
    let item = obj!(py,"kind"=>kind);
    let mut title = PyString::new(py, "").into_any();
    let mut attach = py.None().into_bound(py);
    match kind {
        "transcripts" => {
            item.set_item("duration", row.get_item("duration")?)?;
            item.set_item("segments", shared_segments(content)?)?;
            title = row.get_item("name")?;
            attach = row.get_item("listen_media_id")?;
            if !attach.is_truthy()? {
                attach = row.get_item("source_media_id")?;
            }
        }
        "translations" => {
            item.update(
                shared_translation(row, &content.get_item(0)?, &content.get_item(1)?)?.as_mapping(),
            )?;
            title = row.get_item("name")?;
            attach = row.get_item("source_media_id")?;
        }
        "scans" => {
            item.set_item("pages", shared_pages(content)?)?;
            title = row.get_item("name")?;
            attach = row.get_item("source_media_id")?;
        }
        "speeches" | "speech_chats" => {
            let rows = if kind == "speeches" {
                PyList::new(py, [row])?
            } else {
                row.cast::<PyList>()?.clone()
            };
            let Some(records) = shared_speech(&rows, &terminal, uid, media)? else {
                return Ok((Some("running"), None));
            };
            if records.is_empty() {
                return Ok((Some("empty"), None));
            }
            title = records
                .get_item(0)?
                .get_item("text")?
                .get_item(PySlice::new(py, 0, 80, 1))?;
            item.set_item("records", records)?;
        }
        _ => {
            if !row.get_item("state")?.eq("done")? || !row.get_item("media_id")?.is_truthy()? {
                return Ok((Some("waiting"), None));
            }
            let shown = media.call1((uid, row.get_item("media_id")?))?;
            if shown.is_none() {
                return Ok((Some("gone"), None));
            }
            item.set_item("prompt", row.get_item("prompt")?)?;
            item.set_item("model", row.get_item("model")?)?;
            item.set_item("file", shown)?;
            let key = if kind == "images" { "size" } else { "seconds" };
            item.set_item(key, row.get_item(key)?)?;
        }
    }
    let extra = if source {
        media.call1((uid, attach))?
    } else {
        py.None().into_bound(py)
    };
    Ok((
        None,
        Some(shared_item(&item, &title, &placeholder, &extra)?),
    ))
}

#[pyfunction]
pub(crate) fn mcp_upload_start<'py>(
    total: &Value<'py>,
    mime: &Value<'py>,
    name: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let args = obj!(total.py(),"size"=>total,"mime_type"=>mime,"storage"=>"local");
    if name.is_truthy()? {
        args.set_item("name", name)?;
    }
    Ok(args)
}

#[pyfunction]
pub(super) fn mcp_upload_verified(
    part: &Value<'_>,
    aid: &Value<'_>,
    end: &Value<'_>,
) -> PyResult<bool> {
    if !part.is_instance_of::<PyDict>() || !part.call_method1("get", ("id",))?.eq(aid)? {
        return Ok(false);
    }
    if end.is_none() {
        return Ok(part
            .call_method1("get", ("ready",))?
            .is(PyBool::new(part.py(), true)));
    }
    part.call_method1("get", ("received",))?.eq(end)
}

#[pyfunction]
pub(super) fn mcp_upload_checksum<'py>(data: &Value<'py>) -> PyResult<Bound<'py, PyBytes>> {
    let body = obj!(data.py(),"sha256"=>sha256_hex(data)?);
    json_bytes(&body, true, false, None, true)
}

#[pyfunction]
pub(crate) fn mcp_file_delivery(
    current: bool,
    protected: bool,
    preview: bool,
    mime: &Value<'_>,
    inline: &Value<'_>,
) -> PyResult<&'static str> {
    if preview {
        return Ok(if current && !protected {
            "preview"
        } else {
            "gone"
        });
    }
    if !current {
        return Ok("remote");
    }
    Ok(if inline.contains(mime)? {
        "inline"
    } else {
        "download"
    })
}

#[pyfunction]
pub(crate) fn mcp_search_allowed(
    unified: bool,
    hint: &Value<'_>,
    protected: &Value<'_>,
) -> PyResult<bool> {
    Ok(!unified
        || (hint.get_item("open_world")?.is_truthy()?
            && hint.get_item("confirm")?.is_none()
            && !protected.is_truthy()?))
}

#[pyfunction]
pub(crate) fn mcp_section_gate<'py>(
    selected: &Value<'py>,
    uid: &Value<'py>,
    sid: &Value<'py>,
    closed: bool,
    rules: &Dict<'py>,
    allowed: &Value<'py>,
    effective: &Value<'py>,
) -> PyResult<List<'py>> {
    let result = PyList::empty(uid.py());
    for decl in selected.try_iter()? {
        let decl = decl?;
        let name = decl.get_item(0)?;
        if !sid.is_none() && !allowed.call1((uid, sid, &name))?.is_truthy()? {
            continue;
        }
        if closed
            && effective
                .call1((decl.get_item(1)?, rules.get_item(&name)?))?
                .get_item("open_world")?
                .is_truthy()?
        {
            continue;
        }
        result.append(decl)?;
    }
    Ok(result)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(dialog_profile_target, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_profile_issue, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_tool_support, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_skill_valid, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_pending_model, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_mcp_usage, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_end_round, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_tool_batch, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_shared_record, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_upload_start, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_upload_verified, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_upload_checksum, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_file_delivery, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_search_allowed, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_section_gate, m)?)?;
    Ok(())
}
