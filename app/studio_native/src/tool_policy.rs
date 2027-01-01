//! Правила сохранения подключений MCP, подбора и передачи результатов инструментов.
//! Секреты расшифровывает сервер, он же проверяет права доступа и сетевой адрес.
use crate::mcp_session::mcp_connection_values;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyBytes, PyDict, PyList, PyString};
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type Pair<'py> = (Value<'py>, Value<'py>);

#[pyfunction]
pub(super) fn mcp_save_policy<'py>(
    shared: bool,
    body: &Value<'py>,
    old: &Value<'py>,
) -> PyResult<(u8, u8, Value<'py>)> {
    if shared && body.getattr("url")?.contains("?")? {
        return Err(PyValueError::new_err(
            "Адрес общего MCP — без строки запроса. Передайте ключ в токене или HTTP-заголовке",
        ));
    }
    let protected = body.getattr("protected")?.is_truthy()?;
    if !shared && protected {
        return Err(PyValueError::new_err(
            "«Защищённый источник» — только у общих подключений MCP",
        ));
    }
    let mut mode = body.getattr("default_new_tool_policy")?;
    if !shared && !mode.is_none() && !mode.eq("inherit")? {
        return Err(PyValueError::new_err(
            "Политика новых инструментов доступна только для общих MCP",
        ));
    }
    let dialog = if !old.is_none()
        && !body
            .getattr("model_fields_set")?
            .contains("dialog_default")?
    {
        old.get_item("dialog_default")?
    } else {
        body.getattr("dialog_default")?
    };
    if !mode.is_truthy()? {
        mode = if old.is_none() {
            PyString::new(body.py(), "inherit").into_any()
        } else {
            old.get_item("default_new_tool_policy")?
        };
    }
    Ok((
        u8::from(protected),
        u8::from(!shared || dialog.is_truthy()?),
        mode,
    ))
}

fn partial_headers(headers: &Value<'_>) -> PyResult<bool> {
    Ok(!headers.is_none() && headers.cast::<PyDict>()?.iter().any(|(_, v)| v.is_none()))
}

#[pyfunction]
pub(crate) fn mcp_keep_fields(body: &Value<'_>) -> PyResult<bool> {
    let headers = body.getattr("headers")?;
    Ok(body.getattr("token")?.is_none() || headers.is_none() || partial_headers(&headers)?)
}

#[pyfunction]
pub(crate) fn mcp_updated_fields<'py>(
    body: &Value<'py>,
    previous: &Dict<'py>,
    moved: bool,
    forbidden: &Value<'py>,
) -> PyResult<(Value<'py>, Dict<'py>)> {
    let token = body.getattr("token")?;
    let headers = body.getattr("headers")?;
    if moved {
        let kept = |key: &str| previous.call_method1("get", (key,))?.is_truthy();
        if (token.is_none() && kept("token")?)
            || (headers.is_none() && kept("headers")?)
            || partial_headers(&headers)?
        {
            return Err(PyValueError::new_err(
                "Новый адрес MCP — введите токен и значения заголовков заново",
            ));
        }
    }
    mcp_connection_values(&token, &headers, previous, forbidden)?
        .ok_or_else(|| PyValueError::new_err("Проверьте токен и дополнительные HTTP-заголовки"))
}

#[pyfunction]
pub(crate) fn mcp_same_server(body: &Value<'_>, old: &Value<'_>) -> PyResult<bool> {
    if old.is_none() || !body.getattr("url")?.eq(old.get_item("url")?)? {
        return Ok(false);
    }
    for name in ["enabled", "protected"] {
        if body.getattr(name)?.is_truthy()? != old.get_item(name)?.is_truthy()? {
            return Ok(false);
        }
    }
    Ok(true)
}

#[pyfunction]
pub(crate) fn mcp_upload_refusal<'py>(
    item: &Value<'py>,
    tool: &Value<'py>,
    on: &Dict<'py>,
    offer: Pair<'py>,
    web: (bool, bool),
    errors: (Value<'py>, Value<'py>, Value<'py>),
) -> PyResult<Value<'py>> {
    let (hint, refusal) = offer;
    let (enabled, restricted) = web;
    let (off, cleaner, confirm) = errors;
    if enabled && restricted && refusal.eq(off)? {
        return Ok(cleaner);
    }
    if refusal.is_none() && !hint.get_item("confirm")?.is_none() {
        if let Some(selected) = on.get_item(item.get_item("id")?)? {
            if selected.contains(tool.get_item("name")?)? {
                return Ok(refusal);
            }
        }
        return Ok(confirm);
    }
    Ok(refusal)
}

#[pyfunction]
pub(crate) fn mcp_copy_allowed(
    server: &Value<'_>,
    step: &Value<'_>,
    stamp: &Value<'_>,
) -> PyResult<bool> {
    Ok(!server.get_item("protected")?.is_truthy()?
        && server.get_item("enabled")?.is_truthy()?
        && stamp
            .call1((server.get_item("secret_enc")?,))?
            .eq(step.get_item("stamp")?)?)
}

#[pyfunction]
pub(crate) fn mcp_source_current(
    item: &Value<'_>,
    source: &Dict<'_>,
    stamp: &Value<'_>,
) -> PyResult<bool> {
    if let Some(expected) = source.get_item("stamp")? {
        if !expected.eq(stamp.call1((item.get_item("secret_enc")?,))?)? {
            return Ok(false);
        }
    }
    Ok(!item.get_item("protected")?.is_truthy()?
        || !source
            .get_item("protected")?
            .is_some_and(|v| v.is(PyBool::new(item.py(), false))))
}

#[pyfunction]
pub(super) fn mcp_contract_failure(
    code: i64,
    body: &Value<'_>,
    maximum: usize,
) -> PyResult<(String, &'static str, i64)> {
    let (default, kind, status) = match code {
        404 => ("Файла нет на сервере MCP".to_owned(), "not_found", 404),
        413 => ("Файл больше предела сервера MCP".to_owned(), "too_big", 413),
        _ => (format!("MCP ответил HTTP {code}"), "mcp", 409),
    };
    let mut words = String::new();
    if let Some(text) =
        crate::schema::at(body, &["message"]).filter(|v| v.is_instance_of::<PyString>())
    {
        // Совпадение с isprintable() версии Unicode интерпретатора, включая одиночные суррогаты.
        for c in text.try_iter()? {
            let c = c?;
            if c.call_method0("isprintable")?.is_truthy()? {
                words.push_str(c.extract::<&str>()?);
            }
        }
    }
    let text = words.trim().chars().take(maximum).collect::<String>();
    Ok((if text.is_empty() { default } else { text }, kind, status))
}

#[pyfunction]
pub(super) fn contract_path<'py>(py: Python<'py>, path: &str) -> PyResult<Bound<'py, PyBytes>> {
    if !path.starts_with('/') || !path.is_ascii() || path.contains(['?', '#']) {
        return Err(PyValueError::new_err("contract path"));
    }
    Ok(PyBytes::new(py, path.as_bytes()))
}

#[pyfunction]
pub(super) fn model_step_text<'py>(
    step: &Dict<'py>,
    kinds: &Value<'py>,
    duplicate: &Value<'py>,
    cut: &Value<'py>,
    nothing: &str,
) -> PyResult<Value<'py>> {
    let kind = step.as_any().get_item("kind")?;
    if kind.eq("duplicate")? {
        Ok(duplicate.clone())
    } else if kinds.contains(kind)? {
        crate::turn_material::builtin_text(step, cut)
    } else {
        crate::web_inputs::web_model_text(step, nothing)
    }
}

#[pyfunction]
pub(super) fn profile_tool_count<'py>(
    conn: &Value<'py>,
    model: &Value<'py>,
    saved: &Value<'py>,
    local: &Value<'py>,
    maximum: &Value<'py>,
    is_local: &Value<'py>,
) -> PyResult<Value<'py>> {
    if !saved.is_none() {
        return Ok(saved.clone());
    }
    if !model.is_none() && is_local.call1((conn, model))?.is_truthy()? {
        return Ok(local.clone());
    }
    Ok(maximum.clone())
}

#[pyfunction]
pub(super) fn pending_tool_key<'py>(
    mcp: &Value<'py>,
    name: &Value<'py>,
) -> PyResult<Option<Bound<'py, PyList>>> {
    if mcp.is_none() {
        return Ok(None);
    }
    let calls = mcp.getattr("calls")?;
    if !calls.contains(name)? {
        return Ok(None);
    }
    let call = calls.get_item(name)?;
    PyList::new(
        mcp.py(),
        [
            call.get_item(0)?.getattr("sid")?,
            call.get_item(1)?,
            call.get_item(2)?,
            mcp.call_method1("catalog_confirmation", (name,))?,
        ],
    )
    .map(Some)
}

#[pyfunction]
pub(super) fn forced_cleaner_issue(
    conn: &Value<'_>,
    section: &Value<'_>,
    model: &Value<'_>,
    supported: bool,
    external: bool,
    routed: &Value<'_>,
    local: &Value<'_>,
) -> PyResult<Option<&'static str>> {
    if external {
        if !supported {
            return Ok(Some("section"));
        }
        if !routed.call1((conn,))?.is_truthy()? {
            return Ok(Some("gateway"));
        }
    }
    if conn.getattr("kind")?.eq("srvllm")? || conn.getattr("s06")?.is_truthy()? {
        if supported {
            if !local.call1((conn, model, section))?.is_truthy()? {
                return Ok(Some("srvllm"));
            }
        } else if let Some(options) = conn
            .getattr("model_options")?
            .cast::<PyDict>()?
            .get_item(section)?
        {
            if let Some(item) = options.cast::<PyDict>()?.get_item(model)? {
                if item
                    .call_method1("get", ("local",))?
                    .is(PyBool::new(conn.py(), false))
                {
                    return Ok(Some("srvllm"));
                }
            }
        }
    }
    Ok(None)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(mcp_save_policy, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_keep_fields, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_updated_fields, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_same_server, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_upload_refusal, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_copy_allowed, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_source_current, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_contract_failure, m)?)?;
    m.add_function(wrap_pyfunction!(contract_path, m)?)?;
    m.add_function(wrap_pyfunction!(model_step_text, m)?)?;
    m.add_function(wrap_pyfunction!(profile_tool_count, m)?)?;
    m.add_function(wrap_pyfunction!(pending_tool_key, m)?)?;
    m.add_function(wrap_pyfunction!(forced_cleaner_issue, m)?)?;
    Ok(())
}
