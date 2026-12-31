//! Права на каталог llm_ask, выбор моделей, подготовка запроса и чтение ответа MCP.
use crate::arguments::check_bounds;
use crate::contracts::{mcp_chat_reply, mcp_first_text};
use crate::generation::reported_params;
use crate::mcp_catalogue::mcp_tool_names;
use crate::mcp_job_policy::{mcp_model_current, mcp_model_messages, mcp_model_recipient};
use crate::mcp_models::{
    mcp_chat_options, mcp_model_choices, mcp_model_modes, mcp_model_parameters,
};
use crate::mcp_pipeline::{mcp_job_id, mcp_job_result, mcp_job_status};
use crate::schema::{chat_attachments, model_catalog, service_models};
use crate::sqlite::Obj;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};

type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Pair<'py> = (Obj<'py>, Obj<'py>);
type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Selection<'py> = (Dict<'py>, Dict<'py>, Option<List<'py>>, Obj<'py>, bool);
type Reply<'py> = (Obj<'py>, Option<Obj<'py>>, Dict<'py>, Dict<'py>);
type Answer<'py> = (Option<String>, Option<Reply<'py>>);

fn allowed(uid: &Obj<'_>, sid: &Obj<'_>, check: &Obj<'_>) -> PyResult<bool> {
    for name in ["models_list", "llm_ask"] {
        if !check.call1((uid, sid, name))?.is_truthy()? {
            return Ok(false);
        }
    }
    Ok(true)
}

#[pyfunction]
pub(super) fn mcp_chat_offer<'py>(
    uid: &Obj<'py>,
    sid: &Obj<'py>,
    tools: &Obj<'py>,
    managing: bool,
    checks: Triple<'py>,
) -> PyResult<Option<(Obj<'py>, bool)>> {
    let (check, row, supported) = checks;
    let names = mcp_tool_names(tools)?;
    if !names.contains("models_list")? || !names.contains("llm_ask")? || !allowed(uid, sid, &check)?
    {
        return Ok(None);
    }
    let py = uid.py();
    let item = if managing {
        py.None().into_bound(py)
    } else {
        row.call1((uid, sid))?
    };
    let kwargs = obj!(py,"uid"=>uid,"sid"=>sid,"item"=>item);
    let mut offers = supported.call(("chat", tools), Some(&kwargs))?.try_iter()?;
    let has_services = names.contains("services_list")?;
    Ok(offers.next().transpose()?.map(|tool| (tool, has_services)))
}

#[pyfunction]
pub(crate) fn mcp_chat_window_item<'py>(
    uid: &Obj<'py>,
    sid: &Obj<'py>,
    forced: bool,
    check: &Obj<'py>,
    row: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    if forced || !allowed(uid, sid, check)? {
        return Ok(None);
    }
    let item = row.call1((uid, sid))?;
    Ok(item.get_item("enabled")?.is_truthy()?.then_some(item))
}

#[pyfunction]
pub(crate) fn mcp_chat_catalog<'py>(
    uid: &Obj<'py>,
    sid: &Obj<'py>,
    offer: (Dict<'py>, bool),
    reply: &Obj<'py>,
    limits: (usize, usize),
    checks: Pair<'py>,
) -> PyResult<(Selection<'py>, bool)> {
    let (tool, services) = offer;
    let (choose, check) = checks;
    let entries = model_catalog(
        uid.py(),
        &reply.call_method1("get", ("structuredContent",))?,
        limits.0,
        limits.1,
    )?;
    let (modes, allowed) = mcp_model_modes(&entries, &tool)?;
    let chosen = choose.call1((sid, "chat"))?;
    let has_services =
        allowed.is_none() && services && check.call1((uid, sid, "services_list"))?.is_truthy()?;
    let load = has_services && modes.iter().any(|(_, mode)| mode.is_none());
    Ok(((entries, modes, allowed, chosen, has_services), load))
}

#[pyfunction]
pub(crate) fn mcp_chat_choices<'py>(
    selection: Selection<'py>,
    tool: Dict<'py>,
    managing: bool,
    services: &Obj<'py>,
    windows: &Dict<'py>,
    settings: (Vec<String>, Vec<String>, Vec<String>),
) -> PyResult<(List<'py>, Dict<'py>)> {
    let (entries, modes, allowed, chosen, offered) = selection;
    let (paths, params, fields) = settings;
    let list = mcp_model_choices(
        &modes,
        &tool,
        allowed.as_ref(),
        &chosen,
        managing,
        offered,
        service_models(services, paths),
    )?;
    if managing {
        return Ok((list, tool));
    }
    let sampling = crate::schema::chat_sampling(&tool, params);
    let (card, context) = mcp_model_parameters(&entries, &tool, &list, sampling, fields)?;
    windows.clear();
    windows.update(context.as_mapping())?;
    Ok((list, card))
}

#[pyfunction]
pub(crate) fn mcp_chat_model_check(
    model: &Obj<'_>,
    models: &Obj<'_>,
    tool: &Obj<'_>,
    attachments: bool,
    refused: &Obj<'_>,
) -> PyResult<()> {
    if !models.contains(model)? {
        return Err(PyErr::from_value(refused.call1((
            "Эта модель MCP недоступна для чата. Выберите другую модель.",
        ))?));
    }
    if attachments && !chat_attachments(tool) {
        return Err(PyErr::from_value(
            refused.call1(("Этот инструмент MCP не принимает вложения диалога",))?,
        ));
    }
    Ok(())
}

#[pyfunction]
pub(super) fn mcp_chat_request<'py>(
    sid: &Obj<'py>,
    item: &Obj<'py>,
    target: &Obj<'py>,
    model: &Obj<'py>,
    messages: &List<'py>,
    tool: &Dict<'py>,
    options: (Dict<'py>, bool),
) -> PyResult<Dict<'py>> {
    let py = sid.py();
    let app = py.import("mcp_sections")?;
    let refused = app.getattr("mcp")?.getattr("refused")?;
    let handlers = (
        app.getattr("mcp_sources")?.getattr("stamp")?,
        app.getattr("model_selection")?,
        refused.clone(),
    );
    mcp_model_recipient(sid, item, target, model, handlers)?;
    let limits = (
        app.getattr("CHAT_MAX_MESSAGES")?.extract()?,
        app.getattr("CHAT_IMAGE_URL_MAX")?.extract()?,
        app.getattr("CHAT_IMAGE_TOTAL_MAX")?.extract()?,
    );
    let messages = mcp_model_messages(tool, messages, limits, &refused)?;
    let sampling = app.call_method1("chat_sampling", (tool,))?.extract()?;
    let (limit, max, text): (usize, usize, usize) = (
        app.getattr("LIMIT_MAX")?.extract()?,
        app.getattr("ENUM_MAX")?.extract()?,
        app.getattr("ENUM_TEXT")?.extract()?,
    );
    let overrides = mcp_chat_options(
        tool,
        model.extract()?,
        &options.0,
        sampling,
        options.1,
        app.getattr("CHAT_MAX_OUTPUT")?.extract()?,
        (limit as f64, max, text),
    )?;
    if let Err(error) = check_bounds(tool, &overrides, (limit, max, text)) {
        if error.is_instance_of::<PyValueError>(py) {
            return Err(PyErr::from_value(refused.call1((
                error.value(py).str()?,
                "invalid",
                422,
            ))?));
        }
        return Err(error);
    }
    let body = obj!(py,"model"=>model,"messages"=>messages,"wait_seconds"=>2);
    body.update(overrides.as_mapping())?;
    Ok(body)
}

#[pyfunction]
pub(crate) fn mcp_chat_confirm(
    uid: &Obj<'_>,
    sid: &Obj<'_>,
    item: &Obj<'_>,
    checks: Triple<'_>,
) -> PyResult<()> {
    let (require, mcp, check) = checks;
    require.call0()?;
    let current = mcp.call_method1("row", (uid, sid))?;
    if !mcp_model_current(uid, sid, &current, item, &check)? {
        return Err(PyErr::from_value(
            mcp.call_method1("refused", ("Инструмент MCP недоступен",))?,
        ));
    }
    Ok(())
}

#[pyfunction]
pub(super) fn mcp_chat_progress<'py>(
    job: &Obj<'py>,
    active: &Obj<'py>,
    refused: &Obj<'py>,
) -> PyResult<bool> {
    let status = mcp_job_status(job, active)?;
    if status.as_any().get_item("status")?.eq("completed")? {
        return Ok(true);
    }
    if !status.as_any().get_item("active")?.is_truthy()? {
        let error = status.as_any().get_item("error")?;
        let words = if error.is_truthy()? {
            error
        } else {
            PyString::new(job.py(), "Не удалось получить ответ модели MCP").into_any()
        };
        return Err(PyErr::from_value(refused.call1((words,))?));
    }
    Ok(false)
}

fn answer<'py>(result: &Dict<'py>, limit: usize) -> PyResult<Reply<'py>> {
    let py = result.py();
    if let Some(data) = result
        .get_item("structuredContent")?
        .filter(|v| v.is_instance_of::<PyDict>())
    {
        let applied = reported_params(&data.call_method1("get", ("applied_parameters",))?)?;
        return mcp_chat_reply(py, &data, &applied);
    }
    Ok((
        PyString::new(py, &mcp_first_text(result, limit)?).into_any(),
        None,
        PyDict::new(py),
        PyDict::new(py),
    ))
}

#[pyfunction]
pub(super) fn mcp_chat_answer<'py>(result: &Dict<'py>, limit: usize) -> PyResult<Answer<'py>> {
    if let Some(job) = mcp_job_id(result) {
        return Ok((Some(job), None));
    }
    Ok((None, Some(answer(result, limit)?)))
}

#[pyfunction]
pub(super) fn mcp_chat_finished<'py>(result: &Dict<'py>) -> PyResult<Reply<'py>> {
    if let Some(reply) = mcp_job_result(result)? {
        return answer(&reply, 0);
    }
    let py = result.py();
    Ok((
        PyString::new(py, "").into_any(),
        None,
        PyDict::new(py),
        PyDict::new(py),
    ))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(mcp_chat_offer, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_chat_window_item, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_chat_catalog, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_chat_choices, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_chat_model_check, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_chat_request, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_chat_confirm, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_chat_progress, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_chat_answer, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_chat_finished, m)?)?;
    Ok(())
}
