//! Маршруты контрактов MCP, запросы каталога и обработка ответов сервера.
use crate::agent_json::json_decode;
use crate::contracts::{mcp_file_item, mcp_jobs, valid_id};
use crate::mcp_exchange::mcp_entry;
use crate::mcp_pipeline::{mcp_job_result, mcp_user_files};
use crate::mcp_session::mcp_cache_put;
use crate::schema::at;
use crate::sqlite::Obj;
use pyo3::exceptions::{PyRecursionError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

type Dict<'py> = Bound<'py, PyDict>;

#[pyfunction]
pub(crate) fn mcp_user_file_spec<'py>(
    features: &Obj<'py>,
    key: &Obj<'py>,
    refused: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let files = features.getattr("user_files")?;
    if let Some(spec) = mcp_entry(&files, "key", key, false)? {
        return Ok(spec);
    }
    Err(PyErr::from_value(refused.call1((
        "Такого файла у сервера MCP нет",
        "not_found",
        404,
    ))?))
}

#[pyfunction]
pub(crate) fn mcp_user_file_response<'py>(
    declared: &Obj<'py>,
    reply: (i64, Obj<'py>),
    failed: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let (code, body) = reply;
    if code != 200 {
        return Err(PyErr::from_value(failed.call1((code, body))?));
    }
    if let Ok(files) = declared.cast::<PyList>() {
        mcp_user_files(files, &body)
    } else {
        mcp_file_item(declared.cast()?, &body)
    }
}

#[pyfunction]
pub(crate) fn mcp_job_output<'py>(
    response: &Dict<'py>,
    exception: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    if let Some(result) = mcp_job_result(response)? {
        return Ok(result);
    }
    Err(PyErr::from_value(
        exception.call1((409, "Результат задания недоступен"))?,
    ))
}

#[pyfunction]
pub(crate) fn mcp_contract_body<'py>(data: &Obj<'py>) -> PyResult<Option<Obj<'py>>> {
    if !data.is_truthy()? {
        return Ok(None);
    }
    match json_decode(data) {
        Ok(body) => Ok(Some(body)),
        Err(e)
            if e.is_instance_of::<PyValueError>(data.py())
                || e.is_instance_of::<PyRecursionError>(data.py()) =>
        {
            Ok(None)
        }
        Err(e) => Err(e),
    }
}

#[pyfunction]
pub(crate) fn mcp_job_request<'py>(
    value: &str,
    result: bool,
    exception: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let py = exception.py();
    if result {
        if !valid_id(value, "job_") {
            return Err(PyErr::from_value(
                exception.call1((404, "Задание недоступно"))?,
            ));
        }
        return Ok(obj!(py,"job_id"=>value));
    }
    if value.is_empty() {
        return Ok(PyDict::new(py));
    }
    if !valid_id(value, "job_") {
        return Err(PyErr::from_value(
            exception.call1((422, "Неверный номер задания"))?,
        ));
    }
    Ok(obj!(py,"X-Studio-Jobs-Cursor"=>value))
}

#[pyfunction]
pub(crate) fn mcp_job_access(
    session: &Obj<'_>,
    result: bool,
    allowed: &Obj<'_>,
    exception: &Obj<'_>,
) -> PyResult<()> {
    let uid = session.getattr("uid")?;
    let sid = session.getattr("sid")?;
    let required = if result {
        &["job_list", "job_result"][..]
    } else {
        &["job_list"][..]
    };
    for &tool in required {
        if !allowed.call1((&uid, &sid, tool))?.is_truthy()? {
            let reason = if result {
                "Задание недоступно"
            } else {
                "Сервер не объявляет список заданий"
            };
            return Err(PyErr::from_value(exception.call1((404, reason))?));
        }
    }
    Ok(())
}

#[pyfunction]
pub(crate) fn mcp_job_page<'py>(
    code: i64,
    body: &Obj<'py>,
    states: &Obj<'py>,
    exception: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    if code != 200 || !at(body, &["jobs"]).is_some_and(|jobs| jobs.is_instance_of::<PyList>()) {
        return Err(PyErr::from_value(
            exception.call1((503, "Задания сервера недоступны"))?,
        ));
    }
    mcp_jobs(body.py(), body, states)
}

#[pyfunction]
pub(crate) fn mcp_publish_catalog<'py>(
    cache: &Dict<'py>,
    key: &Obj<'py>,
    session: &Obj<'py>,
    tools: &Obj<'py>,
    prompts: &Obj<'py>,
    settings: (Obj<'py>, Obj<'py>, usize),
) -> PyResult<Obj<'py>> {
    let (catalog, now, keep) = settings;
    let item = catalog.call1((
        now.call0()?,
        tools,
        session.getattr("instructions")?,
        prompts,
        session.getattr("capabilities")?,
        session.getattr("trimmed")?,
    ))?;
    mcp_cache_put(cache, key, &item, keep)?;
    Ok(item)
}

#[pyfunction]
pub(super) fn mcp_contract_required(
    session: &Obj<'_>,
    method: &str,
    rule: &Obj<'_>,
) -> PyResult<bool> {
    Ok(method == "tools/call"
        && session.getattr("owner_id")?.is_none()
        && !rule
            .call1((session.getattr("sid")?,))?
            .get_item(0)?
            .eq("inherit")?)
}

#[pyfunction]
pub(crate) fn mcp_initialize<'py>(py: Python<'py>, protocol: &str) -> PyResult<Dict<'py>> {
    let client = obj!(py,"name"=>"Studio","version"=>"1");
    Ok(obj!(py,"protocolVersion"=>protocol,"capabilities"=>PyDict::new(py),"clientInfo"=>client))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(mcp_user_file_spec, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_user_file_response, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_job_output, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_contract_body, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_job_request, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_job_access, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_job_page, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_publish_catalog, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_contract_required, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_initialize, m)?)?;
    Ok(())
}
