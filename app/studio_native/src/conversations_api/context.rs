//! Получатель диалога, согласие на передачу, окно, ход и его результат.
use super::{Dict, List, db};
use crate::dialog_access_rules::dialog_visible_connection;
use crate::dialog_assets::dialog_transcript_consent;
use crate::dialog_event_rules::{dialog_consent_exempt, dialog_image_limit, dialog_reasoning_mode};
use crate::dialog_inputs::{dialog_known_links, dialog_model_usage};
use crate::dialog_messages::{dialog_new_transcript, dialog_route_attachments};
use crate::dialog_output::knowledge_step;
use crate::dialog_preferences::dialog_model_vision;
use crate::dialog_state::{dialog_ratio, dialog_round_limit, dialog_set_round_limit};
use crate::dialog_store::dialog_stop_unstarted;
use crate::dialog_stream_flow::dialog_usage_refused;
use crate::dialog_summary_flow::dialog_summary_history;
use crate::dialog_turns::{chat_history_excerpt, chat_prompt_date, chat_summary_head};
use crate::sqlite::Obj;
use crate::tool_context::{text_calls, tool_excerpt};
use crate::turn_material::summary_error;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};

#[pyfunction]
#[pyo3(signature=(chat_id,endpoint,model,*,confirmed=false))]
fn chat_transcript_consent<'py>(
    chat_id: &Obj<'py>,
    endpoint: &Obj<'py>,
    model: &Obj<'py>,
    confirmed: bool,
) -> PyResult<(bool, Option<String>)> {
    dialog_transcript_consent(&db(chat_id.py())?, chat_id, endpoint, model, confirmed)
}

#[pyfunction]
fn chat_model_endpoint<'py>(item: &Obj<'py>) -> PyResult<Bound<'py, PyTuple>> {
    let stamp = item
        .py()
        .import("mcp_sources")?
        .call_method1("stamp", (item.get_item("secret_enc")?,))?;
    ("mcp", item.get_item("id")?, item.get_item("url")?, stamp).into_pyobject(item.py())
}

#[pyfunction]
fn chat_needs_web_consent<'py>(chat_id: &Obj<'py>, consent: &Obj<'py>) -> PyResult<bool> {
    Ok(!dialog_new_transcript(&db(chat_id.py())?, chat_id, consent)?.is_none())
}

#[pyfunction]
fn chat_visible_connection<'py>(
    user_id: &Obj<'py>,
    conn_id: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let py = user_id.py();
    dialog_visible_connection(
        user_id,
        conn_id,
        &py.import("connections")?.getattr("get")?,
        &py.import("chat_records")?.getattr("HTTPException")?,
    )
}

#[pyfunction]
fn chat_thinking_mode<'py>(conn: &Obj<'py>, model: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = conn.py();
    dialog_reasoning_mode(
        conn,
        model,
        &py.import("profiles")?.getattr("thinking_mode")?,
        &py.import("model_options")?.getattr("api_id")?,
        &py.import("sections")?.getattr("is_local")?,
    )
}

#[pyfunction]
fn chat_model_pair<'py>(
    user_id: &Obj<'py>,
    conn_id: &Obj<'py>,
    model: Option<&str>,
) -> PyResult<Obj<'py>> {
    let model = model.map(crate::text::trim).filter(|s| !s.is_empty());
    user_id
        .py()
        .import("sections")?
        .call_method1("resolve", (user_id, "chat", conn_id, model))
}

#[pyfunction]
fn chat_consent_free(conn: &Obj<'_>, model: &Obj<'_>) -> PyResult<bool> {
    dialog_consent_exempt(
        conn,
        model,
        &conn
            .py()
            .import("sections")?
            .getattr("transcript_local_models")?,
    )
}

#[pyfunction]
fn chat_mark_routed<'py>(conn: &Obj<'py>, chat_id: &Obj<'py>) -> PyResult<()> {
    if conn.getattr("routed")?.is_truthy()? {
        dialog_route_attachments(&db(conn.py())?, chat_id)?;
    }
    Ok(())
}

#[pyfunction]
fn chat_external_error<'py>(conn: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = conn.py();
    let message = format!(
        "Расшифровка уйдёт во внешний сервис «{}» — подтвердите",
        conn.getattr("name")?
    );
    py.import("chat_records")?.call_method1(
        "HTTPException",
        (409, obj!(py,"code"=>"external","message"=>message)),
    )
}

#[pyfunction]
fn chat_context_error(py: Python<'_>, tokens: i64, limit: i64) -> PyResult<Obj<'_>> {
    let thousands = (tokens as f64 / 1000.).round_ties_even() as i64;
    let message = format!(
        "Не помещается в контекст модели: ~{thousands} тыс. токенов при пределе {} тыс. Уберите документ или начните новый диалог.",
        limit.div_euclid(1000)
    );
    py.import("chat_context")?.call_method1(
        "HTTPException",
        (413, obj!(py,"code"=>"context","message"=>message)),
    )
}

#[pyfunction]
fn chat_builtin_round_limit(py: Python<'_>) -> PyResult<i64> {
    let app = py.import("chat_context")?;
    dialog_round_limit(
        &db(py)?,
        &app.getattr("ROUNDS_KEY")?,
        app.getattr("TOOL_ROUNDS")?.extract()?,
        app.getattr("ROUNDS_MIN")?.extract()?,
        app.getattr("ROUNDS_MAX")?.extract()?,
    )
}

#[pyfunction]
fn chat_set_rounds(value: &Obj<'_>) -> PyResult<()> {
    let py = value.py();
    dialog_set_round_limit(
        &db(py)?,
        &py.import("chat_context")?.getattr("ROUNDS_KEY")?,
        value.str()?.as_any(),
    )
}

#[pyfunction]
fn chat_text_calls<'py>(py: Python<'py>, text: &str) -> PyResult<(String, List<'py>)> {
    let (rest, calls) = text_calls(py, text)?;
    let ctor = py.import("chat_context")?.getattr("ToolCall")?;
    let out = PyList::empty(py);
    for (name, args) in calls {
        out.append(ctor.call1(("", name, args))?)?;
    }
    Ok((rest, out))
}

#[pyfunction]
fn chat_answered<'py>(st: &Obj<'py>, status: &Obj<'py>) -> PyResult<()> {
    let py = st.py();
    let app = py.import("chat_context")?;
    let user = st.getattr("user_id")?;
    let chat = st.getattr("chat_id")?;
    let message = st.getattr("message_id")?;
    let now = app.getattr("clock")?.call_method0("NOW")?;
    let value = (&user, &chat, now, status).into_pyobject(py)?;
    crate::assistant_tools::answered_cache(
        app.getattr("ANSWERED")?.cast()?,
        &message,
        &value,
        app.getattr("ANSWERED_SEC")?.extract()?,
        app.getattr("ANSWERED_MAX")?.extract()?,
    )?;
    app.getattr("push")?
        .call_method1("chat_answered", (user, chat, message, status.eq("done")?))?;
    Ok(())
}

#[pyfunction]
#[pyo3(signature=(chat_ids,message_id=None))]
fn chat_stop_unstarted<'py>(chat_ids: &Obj<'py>, message_id: Option<Obj<'py>>) -> PyResult<()> {
    let py = chat_ids.py();
    let app = py.import("chat_context")?;
    dialog_stop_unstarted(
        &db(py)?,
        chat_ids,
        &message_id.unwrap_or_else(|| py.None().into_bound(py)),
        &app.getattr("STREAMS")?,
        &app.getattr("chat_records")?.getattr("_finish")?,
    )
}

#[pyfunction]
fn chat_known_links<'py>(chat_id: &Obj<'py>) -> PyResult<Dict<'py>> {
    dialog_known_links(&db(chat_id.py())?, chat_id)
}

#[pyfunction]
fn chat_knowledge_step<'py>(found: &Obj<'py>) -> PyResult<Option<Dict<'py>>> {
    knowledge_step(
        found
            .py()
            .import("knowledge")?
            .call_method1("hits_view", (found,))?
            .cast()?,
    )
}

#[pyfunction]
fn chat_usage_refused(response: &Obj<'_>) -> PyResult<bool> {
    let app = response.py().import("chat_context")?;
    dialog_usage_refused(
        response,
        &app.getattr("upstream")?,
        app.getattr("USAGE_MARKS")?.extract()?,
        app.getattr("profiles")?.getattr("REJECTED")?.extract()?,
    )
}

#[pyfunction]
fn chat_note_usage<'py>(
    conn: &Obj<'py>,
    model: &Obj<'py>,
    chars: Obj<'py>,
    usage: Dict<'py>,
) -> PyResult<()> {
    let py = conn.py();
    let app = py.import("chat_context")?;
    let params = (
        app.getattr("RATIO_MIN_TOKENS")?.extract()?,
        app.getattr("RATIO_RANGE")?.extract()?,
        app.getattr("RATIO_BLEND")?.extract()?,
    );
    dialog_model_usage(
        &db(py)?,
        conn,
        model,
        (chars, usage),
        params,
        &app.getattr("connections")?
            .getattr("current_model_endpoint")?,
        &app.getattr("clock")?.getattr("NOW")?,
    )
}

#[pyfunction]
fn chat_max_images<'py>(conn: &Obj<'py>, model: &Obj<'py>) -> PyResult<Obj<'py>> {
    let app = conn.py().import("chat_core")?;
    dialog_image_limit(
        conn,
        model,
        &app.getattr("profiles")?,
        &app.getattr("NO_IMAGES")?,
    )
}

#[pyfunction]
fn chat_sees_images(conn: &Obj<'_>, model: &Obj<'_>) -> PyResult<bool> {
    let app = conn.py().import("chat_core")?;
    dialog_model_vision(
        conn,
        model,
        &app.getattr("model_options")?.getattr("get")?,
        &app.getattr("connections")?.getattr("passport_of")?,
    )
}

#[pyfunction]
fn chat_active_role<'py>(user_id: &Obj<'py>, role_id: &Obj<'py>) -> PyResult<Option<Obj<'py>>> {
    if role_id.is_truthy()? {
        user_id
            .py()
            .import("roles")?
            .call_method1("get", (user_id, role_id))
            .map(Some)
    } else {
        Ok(None)
    }
}

#[pyfunction]
fn chat_ratio<'py>(conn: &Obj<'py>, model: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = conn.py();
    dialog_ratio(
        &db(py)?,
        conn,
        model,
        &py.import("chat_core")?.getattr("DEFAULT_RATIO")?,
    )
}

#[pyfunction]
fn chat_history_text<'py>(text: &Obj<'py>) -> PyResult<Obj<'py>> {
    let app = text.py().import("chat_core")?;
    chat_history_excerpt(
        text,
        app.getattr("HISTORY_RESULT_CHARS")?.extract()?,
        &app.getattr("HISTORY_CUT")?,
    )
}

#[pyfunction]
fn chat_tool_excerpt(py: Python<'_>, text: &str) -> PyResult<String> {
    let app = py.import("chat_core")?;
    tool_excerpt(
        py,
        text,
        app.getattr("HISTORY_RESULT_CHARS")?.extract()?,
        app.getattr("TOOL_CONTEXT_CUT")?.extract()?,
    )
}

#[pyfunction]
fn chat_step_text<'py>(step: &Dict<'py>) -> PyResult<Obj<'py>> {
    let py = step.py();
    let app = py.import("chat_core")?;
    let tools = py.import("chat_tools")?;
    crate::tool_policy::model_step_text(
        step,
        &tools.getattr("KINDS")?,
        &app.getattr("DUPLICATE")?,
        &tools.getattr("PART_CUT")?,
        app.getattr("web")?.getattr("NOTHING")?.extract()?,
    )
}

#[pyfunction]
fn chat_step_history<'py>(step: &Dict<'py>) -> PyResult<Obj<'py>> {
    chat_history_text(&chat_step_text(step)?)
}

#[pyfunction]
fn chat_summary_header<'py>(summary: &Obj<'py>, skill: &Obj<'py>) -> PyResult<Obj<'py>> {
    chat_summary_head(
        summary,
        skill,
        &summary.py().import("chat_core")?.getattr("SUMMARY_BLOCK")?,
    )
}

#[pyfunction]
#[pyo3(signature=(chat_id,upto,turns,ids,*,keep_skill=false))]
fn chat_history_summary<'py>(
    chat_id: &Obj<'py>,
    upto: &Obj<'py>,
    turns: &List<'py>,
    ids: &List<'py>,
    keep_skill: bool,
) -> PyResult<(List<'py>, String, Option<String>)> {
    let py = chat_id.py();
    dialog_summary_history(
        &db(py)?,
        chat_id,
        upto,
        turns,
        ids,
        keep_skill,
        &py.import("chat_core")?.getattr("SUMMARY_BLOCK")?,
    )
}

#[pyfunction]
fn chat_continue_error<'py>(exc: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = exc.py();
    let app = py.import("chat_continue")?;
    let words = obj!(py, "no_compact"=>app.getattr("NO_SUMMARY")?, "no_limit"=>app.getattr("NO_LIMIT")?, "nothing"=>app.getattr("NOTHING")?);
    let Some(detail) = summary_error(
        &exc.getattr("detail")?,
        &words,
        &app.getattr("chat")?.getattr("COMPACTING_BUSY")?,
        &app.getattr("BUSY")?,
    )?
    else {
        return Ok(exc.clone());
    };
    app.call_method1("HTTPException", (exc.getattr("status_code")?, detail))
}

#[pyfunction]
#[pyo3(signature=(now,zone="Europe/Moscow"))]
fn chat_today_line(now: &Obj<'_>, zone: &str) -> PyResult<String> {
    let app = now.py().import("chat_system")?;
    let tz = app.call_method1("ZoneInfo", (zone,))?;
    let d = app
        .getattr("datetime")?
        .call_method1("fromtimestamp", (now, tz))?;
    chat_prompt_date(&d, zone, &app.getattr("WEEKDAYS")?, &app.getattr("MONTHS")?)
}

#[pyfunction]
fn chat_clean_instruction(text: &Obj<'_>, limit: usize) -> PyResult<String> {
    let app = text.py().import("chat_system")?;
    let value = app
        .getattr("unicodedata")?
        .call_method1("normalize", ("NFC", text))?;
    Ok(crate::instructions::clean_instructions(
        value.extract()?,
        limit,
        app.getattr("CUT")?.extract()?,
    ))
}

#[pyfunction]
fn chat_mcp_block(servers: &Obj<'_>, files: &Obj<'_>) -> PyResult<String> {
    let app = servers.py().import("chat_system")?;
    let mcp = app.getattr("mcp_sources")?;
    crate::section_tools::mcp_rule_block(
        servers,
        files,
        app.getattr("MCP_FRAME")?.extract()?,
        app.getattr("CUT")?.extract()?,
        mcp.getattr("INSTRUCTIONS_MAX")?.extract()?,
        mcp.getattr("INSTRUCTIONS_TOTAL")?.extract()?,
    )
}
pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(chat_transcript_consent, m)?)?;
    m.add_function(wrap_pyfunction!(chat_model_endpoint, m)?)?;
    m.add_function(wrap_pyfunction!(chat_needs_web_consent, m)?)?;
    m.add_function(wrap_pyfunction!(chat_visible_connection, m)?)?;
    m.add_function(wrap_pyfunction!(chat_thinking_mode, m)?)?;
    m.add_function(wrap_pyfunction!(chat_model_pair, m)?)?;
    m.add_function(wrap_pyfunction!(chat_consent_free, m)?)?;
    m.add_function(wrap_pyfunction!(chat_mark_routed, m)?)?;
    m.add_function(wrap_pyfunction!(chat_external_error, m)?)?;
    m.add_function(wrap_pyfunction!(chat_context_error, m)?)?;
    m.add_function(wrap_pyfunction!(chat_builtin_round_limit, m)?)?;
    m.add_function(wrap_pyfunction!(chat_set_rounds, m)?)?;
    m.add_function(wrap_pyfunction!(chat_text_calls, m)?)?;
    m.add_function(wrap_pyfunction!(chat_answered, m)?)?;
    m.add_function(wrap_pyfunction!(chat_stop_unstarted, m)?)?;
    m.add_function(wrap_pyfunction!(chat_known_links, m)?)?;
    m.add_function(wrap_pyfunction!(chat_knowledge_step, m)?)?;
    m.add_function(wrap_pyfunction!(chat_usage_refused, m)?)?;
    m.add_function(wrap_pyfunction!(chat_note_usage, m)?)?;
    m.add_function(wrap_pyfunction!(chat_max_images, m)?)?;
    m.add_function(wrap_pyfunction!(chat_sees_images, m)?)?;
    m.add_function(wrap_pyfunction!(chat_active_role, m)?)?;
    m.add_function(wrap_pyfunction!(chat_ratio, m)?)?;
    m.add_function(wrap_pyfunction!(chat_history_text, m)?)?;
    m.add_function(wrap_pyfunction!(chat_tool_excerpt, m)?)?;
    m.add_function(wrap_pyfunction!(chat_step_text, m)?)?;
    m.add_function(wrap_pyfunction!(chat_step_history, m)?)?;
    m.add_function(wrap_pyfunction!(chat_summary_header, m)?)?;
    m.add_function(wrap_pyfunction!(chat_history_summary, m)?)?;
    m.add_function(wrap_pyfunction!(chat_continue_error, m)?)?;
    m.add_function(wrap_pyfunction!(chat_today_line, m)?)?;
    m.add_function(wrap_pyfunction!(chat_clean_instruction, m)?)?;
    m.add_function(wrap_pyfunction!(chat_mcp_block, m)?)?;
    Ok(())
}
