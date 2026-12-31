//! Проверки перед отправкой инструментов, выбор получателя и продление заданий MCP.
use crate::mcp_activity::mcp_active_owner;
use crate::mcp_models::mcp_image_budget;
use crate::mcp_work::mcp_run_size;
use crate::schema::{chat_message_limit, chat_text_layout, fit_chat_text};
use crate::sqlite::Obj;
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::{PyRecursionError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyList, PyString};

type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Checks<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);

#[pyfunction]
pub(super) fn mcp_model_messages<'py>(
    tool: &Obj<'py>,
    messages: &Bound<'py, PyList>,
    limits: (usize, usize, usize),
    refused: &Obj<'py>,
) -> PyResult<Bound<'py, PyList>> {
    let (maximum, image, total) = limits;
    let large = |words: &str| -> PyResult<Bound<'py, PyList>> {
        Err(PyErr::from_value(refused.call1((
            words,
            "too_large",
            413,
        ))?))
    };
    if messages.len() > chat_message_limit(tool, maximum) {
        return large("Контекст превышает предел модели MCP. Продолжите в новом диалоге");
    }
    let Some(fitted) = fit_chat_text(tool.py(), messages, chat_text_layout(tool, maximum))? else {
        return large("Текст сообщения превышает предел схемы модели MCP");
    };
    if !mcp_image_budget(&fitted, image, total)? {
        return large("Фото превышают предел модели MCP");
    }
    Ok(fitted)
}

fn destination<'py>(item: &Obj<'py>, stamp: &Obj<'py>) -> PyResult<(Obj<'py>, Obj<'py>)> {
    Ok((
        item.get_item("url")?,
        stamp.call1((item.get_item("secret_enc")?,))?,
    ))
}

#[pyfunction]
pub(super) fn mcp_model_recipient<'py>(
    sid: &Obj<'py>,
    item: &Obj<'py>,
    target: &Obj<'py>,
    model: &Obj<'py>,
    handlers: Triple<'py>,
) -> PyResult<()> {
    let (stamp, selection, refused) = handlers;
    if !target.eq(destination(item, &stamp)?)? {
        return Err(PyErr::from_value(refused.call1((
            "Подключение MCP изменилось — отправьте запрос заново",
            "changed",
        ))?));
    }
    let chosen = selection.call1((sid, "chat"))?;
    if !chosen.is_none() && !chosen.contains(model)? {
        return Err(PyErr::from_value(refused.call1((
            "Эта модель MCP недоступна для чата. Выберите другую модель.",
        ))?));
    }
    Ok(())
}

#[pyfunction]
pub(super) fn mcp_model_current(
    uid: &Obj<'_>,
    sid: &Obj<'_>,
    current: &Obj<'_>,
    item: &Obj<'_>,
    allowed: &Obj<'_>,
) -> PyResult<bool> {
    Ok(current.get_item("enabled")?.is_truthy()?
        && allowed.call1((uid, sid, "llm_ask"))?.is_truthy()?
        && current
            .get_item("secret_enc")?
            .eq(item.get_item("secret_enc")?)?
        && current.get_item("url")?.eq(item.get_item("url")?)?)
}

#[pyfunction]
pub(super) fn mcp_cancel_allowed(
    uid: &Obj<'_>,
    sid: &Obj<'_>,
    current: &Obj<'_>,
    target: &Obj<'_>,
    stamp: &Obj<'_>,
    allowed: &Obj<'_>,
) -> PyResult<bool> {
    Ok(current.get_item("enabled")?.is_truthy()?
        && target.eq(destination(current, stamp)?)?
        && allowed.call1((uid, sid, "job_cancel"))?.is_truthy()?)
}

#[pyfunction]
pub(super) fn mcp_section_invocation(
    session: &Obj<'_>,
    name: &Obj<'_>,
    args: &Obj<'_>,
    section_tool: bool,
    allow: &Obj<'_>,
    allowed: &Obj<'_>,
    mcp: &Obj<'_>,
) -> PyResult<()> {
    if !allow.is_none() && !allow.call0()?.is_truthy()? {
        return Err(PyErr::from_value(mcp.call_method1(
            "refused",
            ("Подключение или права MCP изменились",),
        )?));
    }
    if !section_tool {
        return Ok(());
    }
    let uid = session.getattr("uid")?;
    let sid = session.getattr("sid")?;
    if !allowed.call1((&uid, &sid, name))?.is_truthy()? {
        return Err(PyErr::from_value(
            mcp.call_method1("refused", ("Нет доступа к инструменту MCP",))?,
        ));
    }
    if mcp
        .call_method1("row", (uid, sid))?
        .get_item("protected")?
        .is_truthy()?
        && mcp.call_method1("has_url", (args,))?.is_truthy()?
    {
        return Err(PyErr::from_value(mcp.call_method1(
            "refused",
            (mcp.getattr("URL_REFUSED")?, "protected"),
        )?));
    }
    Ok(())
}

#[pyfunction]
pub(crate) fn mcp_section_request<'py>(
    section: &str,
    identity: Triple<'py>,
    body: &Obj<'py>,
    names: &Obj<'py>,
    stamp: &Obj<'py>,
    limits: (usize, usize),
    handlers: Checks<'py>,
) -> PyResult<bool> {
    let py = body.py();
    let (uid, sid, item) = identity;
    let (mcp, fingerprint, source, allowed) = handlers;
    let (long_max, params_max) = limits;
    let url = item.get_item("url")?;
    mcp.call_method1("require_destination", (&url,))?;
    if !stamp.is_none() && !stamp.eq(fingerprint.call1((item.get_item("secret_enc")?,))?)? {
        return Err(PyErr::from_value(mcp.call_method1(
            "refused",
            ("Подключение или права MCP изменились",),
        )?));
    }
    let invalid = |words: &str| -> PyResult<bool> {
        Err(PyErr::from_value(
            mcp.call_method1("refused", (words, "invalid", 422))?,
        ))
    };
    let origin = body.getattr("origin")?;
    let record = body.getattr("record")?.is_truthy()?;
    if !origin.is_none() {
        if section != "speech"
            || record
            || body.getattr("files")?.is_truthy()?
            || body.getattr("voice_id")?.is_truthy()?
        {
            return invalid("Неверные параметры инструмента MCP");
        }
        source.call1((&uid, origin, url))?;
    }
    let args = body.getattr("arguments")?;
    let (long_speech, size) = match mcp_run_size(section, record, args.cast()?, long_max) {
        Ok(Some(pair)) => pair,
        Ok(None) => {
            return Err(PyErr::from_value(mcp.call_method1(
                "refused",
                ("Текст озвучки больше 200 000 знаков", "too_big", 413),
            )?));
        }
        Err(e)
            if e.is_instance_of::<PyValueError>(py) || e.is_instance_of::<PyRecursionError>(py) =>
        {
            return invalid("Неверные параметры инструмента MCP");
        }
        Err(e) => return Err(e),
    };
    let tool = body.getattr("tool")?;
    if !names.contains(&tool)?
        || size > params_max
        || !allowed.call1((uid, sid, tool))?.is_truthy()?
    {
        return invalid("Инструмент недоступен в этом разделе MCP");
    }
    if item.get_item("protected")?.is_truthy()?
        && mcp.call_method1("has_url", (args,))?.is_truthy()?
    {
        return Err(PyErr::from_value(mcp.call_method1(
            "refused",
            (mcp.getattr("URL_REFUSED")?, "protected"),
        )?));
    }
    Ok(long_speech)
}

#[pyfunction]
pub(crate) fn mcp_history_target<'py>(
    db: &Obj<'py>,
    row: &Obj<'py>,
    now: &Obj<'py>,
    timeout: f64,
    handlers: Checks<'py>,
    finish: (Obj<'py>, Obj<'py>),
) -> PyResult<Option<Obj<'py>>> {
    let (mcp, fingerprint, allowed, denied) = handlers;
    let (stop, end) = finish;
    let rid = row.get_item("id")?;
    let uid = row.get_item("user_id")?;
    let sid = row.get_item("server_id")?;
    if !mcp_active_owner(db, &uid)?.is_truthy()? {
        stop.call1((uid,))?;
        return Ok(None);
    }
    if now.call0()?.extract::<f64>()? - row.get_item("created")?.extract::<f64>()? > timeout {
        end.call1((rid, "failed", "Истекло время ожидания задания MCP"))?;
        return Ok(None);
    }
    let current = (|| -> PyResult<Option<Obj<'py>>> {
        let item = mcp.call_method1("row", (&uid, &sid))?;
        mcp.call_method1("require_destination", (item.get_item("url")?,))?;
        Ok((item.get_item("enabled")?.is_truthy()?
            && row
                .get_item("stamp")?
                .eq(fingerprint.call1((item.get_item("secret_enc")?,))?)?
            && allowed
                .call1((uid, sid, row.get_item("tool")?))?
                .is_truthy()?)
        .then_some(item))
    })();
    match current {
        Ok(Some(item)) => return Ok(Some(item)),
        Err(e) if !e.matches(db.py(), &denied)? => return Err(e),
        _ => {}
    }
    end.call1((rid, "failed", "Подключение или права MCP изменились"))?;
    Ok(None)
}

#[pyfunction]
pub(crate) fn mcp_result_location<'py>(
    uid: &Obj<'py>,
    server: &Obj<'py>,
    tool: &Obj<'py>,
    entry: &Obj<'py>,
    rules: (Obj<'py>, Obj<'py>),
    handlers: (Obj<'py>, Obj<'py>),
) -> PyResult<Option<(Obj<'py>, Obj<'py>)>> {
    let (ids, types) = rules;
    let (allowed, valid) = handlers;
    let py = entry.py();
    if !allowed
        .call1((uid, server.get_item("id")?, tool))?
        .is_truthy()?
    {
        return Ok(None);
    }
    if entry.contains("path")? {
        let path = entry.get_item("path")?;
        return Ok(valid
            .call1((&path, tool))?
            .is_truthy()?
            .then_some((path, py.None().into_bound(py))));
    }
    let aid = entry.call_method1("get", ("aid",))?;
    if !aid.is_instance_of::<PyString>() || ids.call_method1("fullmatch", (&aid,))?.is_none() {
        return Ok(None);
    }
    let mime = entry.call_method1("get", ("mime",))?;
    let mime = if types.contains(&mime)? {
        mime
    } else {
        "application/octet-stream".into_bound_py_any(py)?
    };
    Ok(Some((aid, mime)))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(mcp_model_messages, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_model_recipient, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_model_current, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_cancel_allowed, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_section_invocation, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_section_request, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_history_target, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_result_location, m)?)?;

    Ok(())
}
