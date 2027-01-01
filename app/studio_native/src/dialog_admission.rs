//! Допуск к ходу, вложениям и источникам ответа. Проверки отправки используют
//! текущие правила диалога и ту же сессию, что и при открытии его страницы.
use crate::agent_json::json_decode;
use crate::chat_submission::rejected;
use crate::dialog_attachment_rules::dialog_layer_output;
use crate::dialog_library::chat_skill_choice;
use crate::dialog_messages::dialog_message_sources;
use crate::dialog_state::dialog_busy;
use crate::knowledge_tasks::knowledge_source;
use crate::reasoning::reasoning_options;
use crate::sqlite::Obj;
use crate::streaming::part_offers;
use crate::turn_start::turn_validate_uploads;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};

/// Сначала отличаем сжатие от серверного ответа, затем проверяем живость вкладки.
#[pyfunction]
fn chat_require_idle(chat_id: &Obj<'_>) -> PyResult<()> {
    let py = chat_id.py();
    let app = py.import("chat_core")?;
    let state = app.getattr("state")?;
    let busy = dialog_busy(
        &state.getattr("DB")?,
        chat_id,
        &app.getattr("COMPACTING")?,
        &app.getattr("_chat_streams")?,
        &app.getattr("clock")?.getattr("NOW")?,
        app.getattr("ALIVE_SEC")?.extract()?,
    )?;
    let message = match busy {
        Some("compacting") => app.getattr("COMPACTING_BUSY")?,
        Some("server") => PyString::new(py, "ответ ещё идёт — дождитесь или остановите").into_any(),
        Some("browser") => {
            PyString::new(py, "ответ ещё идёт в другой вкладке — дождитесь его").into_any()
        }
        _ => return Ok(()),
    };
    Err(rejected(&app, 409, "busy", message)?)
}

#[pyfunction(signature=(body, atts, saved, *, routed=false))]
fn chat_validate_turn(
    body: &Obj<'_>,
    atts: &Obj<'_>,
    saved: &Obj<'_>,
    routed: bool,
) -> PyResult<()> {
    let app = body.py().import("chat")?;
    let max = app.getattr("ATTACH_MAX")?.extract()?;
    match turn_validate_uploads(body, atts, saved, max, routed)? {
        Some("cleaner_images") => Err(rejected(
            &app,
            409,
            "cleaner_images",
            app.getattr("CLEANER_IMAGES")?,
        )?),
        Some("empty") => Err(rejected(&app, 422, "empty", "пустое сообщение")?),
        Some("attachments") => Err(rejected(
            &app,
            422,
            "attachments",
            app.getattr("ATTACHMENTS")?,
        )?),
        _ => Ok(()),
    }
}

/// Пустая страница без картинки допустима. При пропуске скана документ целиком отклоняется.
#[pyfunction]
fn chat_layer_text<'py>(
    layer: Vec<(Bound<'py, PyString>, bool)>,
    reader: &Obj<'py>,
) -> PyResult<String> {
    let py = reader.py();
    let app = py.import("chat_uploads")?;
    let docs = app.getattr("documents")?;
    let invalid = |key| -> PyResult<PyErr> {
        Ok(PyErr::from_value(
            docs.call_method1("DocumentError", (docs.getattr(key)?,))?,
        ))
    };
    let output = dialog_layer_output(
        layer,
        reader,
        docs.getattr("TEXT_MAX_CHARS")?.extract()?,
        &app.getattr("sections")?.getattr("unlisted")?,
        app.getattr("NO_OCR")?.extract()?,
        &app.getattr("SOME_SCANS")?,
    );
    match output {
        Err(err) if err.is_instance_of::<PyValueError>(py) => Err(invalid("TOO_LONG")?),
        Err(err) => Err(err),
        Ok((_, Some(message))) => Err(rejected(&app, 422, "scan", message)?),
        Ok((Some(text), _)) if !text.is_empty() => Ok(text),
        _ => Err(invalid("SCAN")?),
    }
}

#[pyfunction]
fn chat_apply_skill<'py>(
    uid: &Obj<'py>,
    body: &Obj<'py>,
    edit: &Obj<'py>,
) -> PyResult<Option<(String, Obj<'py>)>> {
    let py = uid.py();
    let app = py.import("chat_skills")?;
    let skills = app.getattr("skills")?;
    let id = body.getattr("skill_id")?;
    let found = if id.is_none() {
        id
    } else {
        skills.call_method1("get", (uid, id))?
    };
    let (issue, result) = chat_skill_choice(
        body,
        &found,
        edit,
        &skills.getattr("SCOPES")?.get_item("chat")?,
    )?;
    if let Some(reason) = issue {
        let detail = app.getattr(if reason == "agents" {
            "AGENTS_ONLY"
        } else {
            "NO_SKILL"
        })?;
        return Err(PyErr::from_value(
            app.call_method1("HTTPException", (422, detail))?,
        ));
    }
    Ok(result)
}

#[pyfunction(signature=(conn, model, row, tool=None))]
fn chat_reasoning_options<'py>(
    conn: &Obj<'py>,
    model: &Obj<'py>,
    row: &Obj<'py>,
    tool: Option<&Obj<'py>>,
) -> PyResult<(Option<bool>, Bound<'py, PyDict>)> {
    let app = row.py().import("chat_records")?;
    if conn.is_none() {
        let controls = app
            .getattr("mcp_sections")?
            .call_method1("chat_controls", (tool,))?;
        return reasoning_options(
            row,
            None,
            controls.get_item("thinking_ok")?.extract()?,
            None,
        );
    }
    let mode = app.call_method1("_thinking_mode", (conn, model))?;
    let provider = if !mode.is_truthy()?
        && app
            .getattr("profiles")?
            .call_method1("effort_ok", (conn,))?
            .is_truthy()?
    {
        app.getattr("capabilities")?
            .call_method1("profile", (conn,))?
            .extract::<Option<String>>()?
    } else {
        None
    };
    reasoning_options(row, mode.extract()?, false, provider.as_deref())
}

#[pyfunction]
fn chat_part_specs<'py>(task: &Obj<'py>) -> PyResult<Bound<'py, PyList>> {
    let py = task.py();
    let parts = py.import("chat_parts")?;
    let web = parts
        .getattr("web")?
        .call_method1("specs", (task.getattr("tools")?,))?;
    let server = task.getattr("mcp")?;
    let (specs, confirm) = if server.is_truthy()? {
        (
            server.getattr("specs")?.cast_into::<PyList>()?,
            server.getattr("confirm_hint")?,
        )
    } else {
        (PyList::empty(py), py.None().into_bound(py))
    };
    let tools = parts.getattr("chat_tools")?;
    let builtin = if task.getattr("builtin_off")?.is_truthy()? {
        PyList::empty(py)
    } else {
        tools.call_method1("specs", (task,))?.cast_into()?
    };
    part_offers(
        web.cast()?,
        &specs,
        &confirm,
        &builtin,
        &tools.getattr("PART_EXCLUDED")?,
    )
}

#[pyfunction]
pub(super) fn chat_source_chunk<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    chat: &Obj<'py>,
    message: &Obj<'py>,
    step: &Obj<'py>,
    n: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let app = db.py().import("chat_sources")?;
    app.getattr("chat")?
        .call_method1("_chat_row", (uid, chat))?;
    let row = dialog_message_sources(db, message, chat)?;
    if !row.is_none() {
        let raw = row.get_item("tools")?;
        if raw.is_truthy()? {
            if let Some((id, part)) = knowledge_source(&json_decode(&raw)?, step, n)? {
                let out = app
                    .getattr("knowledge")?
                    .call_method1("chunk", (uid, chat, id, part))?;
                if !out.is_none() {
                    return Ok(out);
                }
            }
        }
    }
    Err(rejected(&app, 404, "gone", app.getattr("GONE")?)?)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(chat_require_idle, m)?)?;
    m.add_function(wrap_pyfunction!(chat_validate_turn, m)?)?;
    m.add_function(wrap_pyfunction!(chat_layer_text, m)?)?;
    m.add_function(wrap_pyfunction!(chat_apply_skill, m)?)?;
    m.add_function(wrap_pyfunction!(chat_reasoning_options, m)?)?;
    m.add_function(wrap_pyfunction!(chat_part_specs, m)?)?;
    m.add_function(wrap_pyfunction!(chat_source_chunk, m)?)?;
    Ok(())
}
