//! Состояние потока, параметры рассуждения, ограничения изображений и экспорта.
use crate::sqlite::Obj;
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyDict;

#[pyfunction]
pub(super) fn dialog_gateway_message(detail: &Obj<'_>) -> PyResult<String> {
    if let Ok(data) = detail.cast::<PyDict>() {
        if let Some(message) = data.get_item("message")? {
            if message.is_truthy()? {
                return message.str()?.extract();
            }
        }
        return Ok("Ошибка запроса".into());
    }
    detail.str()?.extract()
}

#[pyfunction]
pub(super) fn dialog_card_accepted(task: &Obj<'_>) -> PyResult<()> {
    if !task.getattr("card_wait")?.is_none() {
        task.setattr("card_wait", task.py().None())?;
        task.setattr("fresh", true)?;
        task.call_method1("put", ("wait", task.py().None()))?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn dialog_short_reasoning<'py>(
    task: &Obj<'py>,
    payload: &Obj<'py>,
    local: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let conn = task.getattr("conn")?;
    if !conn.is_none()
        && !task.getattr("thinking")?.is_none()
        && local.call1((conn, task.getattr("model")?))?.is_truthy()?
    {
        payload.set_item(
            "chat_template_kwargs",
            obj!(task.py(),"enable_thinking"=>false),
        )?;
    }
    Ok(payload.clone())
}

#[pyfunction]
pub(super) fn dialog_recovery_event(task: &Obj<'_>, stage: &Obj<'_>) -> PyResult<()> {
    if !task.getattr("recovery")?.eq(stage)? {
        task.setattr("recovery", stage)?;
        task.call_method1("put", ("recovery", obj!(task.py(),"stage"=>stage)))?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn dialog_tool_polls(mcp: &Obj<'_>, call: &Obj<'_>) -> PyResult<bool> {
    if !mcp.is_truthy()? {
        return Ok(false);
    }
    let hint = mcp.call_method1("confirm_hint", (call.getattr("name")?,))?;
    Ok(hint.is_truthy()? && hint.get_item("poll")?.is_truthy()?)
}

#[pyfunction]
pub(super) fn dialog_image_limit<'py>(
    conn: &Obj<'py>,
    model: &Obj<'py>,
    profiles: &Obj<'py>,
    none: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    if conn.is_none() {
        return profiles.getattr("DEFAULT_MAX_IMAGES");
    }
    if conn.getattr("routed")?.is_truthy()? {
        return Ok(none.clone());
    }
    profiles.call_method1("max_images", (conn, model))
}

#[pyfunction]
pub(super) fn dialog_reasoning_mode<'py>(
    conn: &Obj<'py>,
    model: &Obj<'py>,
    mode: &Obj<'py>,
    api: &Obj<'py>,
    local: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    if conn.is_none() || !model.is_truthy()? {
        return "".into_bound_py_any(conn.py());
    }
    let id = api.call1((conn, "chat", model))?;
    mode.call(
        (conn, id),
        Some(&obj!(conn.py(),"local"=>local.call1((conn,model))?)),
    )
}

#[pyfunction]
pub(super) fn dialog_consent_exempt(
    conn: &Obj<'_>,
    model: &Obj<'_>,
    local: &Obj<'_>,
) -> PyResult<bool> {
    Ok(conn.getattr("cleaner")?.is_truthy()?
        || conn.getattr("routed")?.is_truthy()?
        || local.call1((conn, (model,)))?.is_truthy()?)
}

#[pyfunction]
fn dialog_export_selection<'py>(body: &Obj<'py>) -> PyResult<Obj<'py>> {
    if !body.getattr("selection")?.is_none() && !body.getattr("format")?.eq("pdf")? {
        return Err(PyValueError::new_err("selection requires PDF"));
    }
    Ok(body.clone())
}

#[pyfunction]
pub(super) fn dialog_export_error<'py>(detail: &Obj<'py>) -> PyResult<Option<Bound<'py, PyDict>>> {
    if detail.is_instance_of::<PyDict>()
        && detail.call_method1("get", ("code",))?.eq("share_size")?
    {
        return Ok(Some(
            obj!(detail.py(),"code"=>"export_size","message"=>"переписка слишком большая для экспорта — выделите часть и скачайте её PDF"),
        ));
    }
    Ok(None)
}

#[pyfunction]
#[pyo3(signature = (parser, fragment, css, error=None))]
pub(super) fn dialog_selection_document(
    parser: &Obj<'_>,
    fragment: &Obj<'_>,
    css: &str,
    error: Option<&Obj<'_>>,
) -> PyResult<String> {
    let py = parser.py();
    let body = parser
        .call_method1("feed", (fragment,))
        .and_then(|_| parser.call_method0("close"))
        .and_then(|_| parser.getattr("selection")?.call_method0("finish"));
    let body = match (body, error) {
        (Err(e), Some(http)) if e.is_instance_of::<PyValueError>(py) => {
            if e.value(py).str()?.eq("large") {
                return crate::translation_intake::fail(
                    http,
                    413,
                    "selection_large",
                    "выделите меньший фрагмент",
                );
            }
            return crate::translation_intake::fail(
                http,
                422,
                "selection_empty",
                "сначала выделите текст в чате",
            );
        }
        (result, _) => result?,
    };
    Ok(format!(
        "<style>{css}</style><div class=\"chat-export\">{body}</div>"
    ))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(dialog_gateway_message, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_card_accepted, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_short_reasoning, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_recovery_event, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_tool_polls, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_image_limit, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_reasoning_mode, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_consent_exempt, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_export_selection, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_export_error, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_selection_document, m)?)?;

    Ok(())
}
