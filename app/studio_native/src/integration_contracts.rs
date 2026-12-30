//! Контракты MCP. Доступ проверяется до обращения к источнику, включая чтение каталога заданий.
use super::close;
use crate::async_task::{Io, Task, Value};
use crate::mcp_protocol::{
    mcp_job_access, mcp_job_output, mcp_job_page, mcp_job_request, mcp_user_file_response,
    mcp_user_file_spec,
};
use crate::mcp_transfer_policy::{mcp_status_cached, mcp_status_response};
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::PyException;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

async fn features(io: &Io, session: &Value) -> PyResult<Value> {
    io.wait(|py| {
        py.import("mcp_contracts")?
            .call_method1("server_features", (session,))
    })
    .await
}

async fn user_files(
    io: &Io,
    session: &Value,
    key: Option<String>,
    request: Option<Value>,
) -> PyResult<Value> {
    let offered = features(io, session).await?;
    let (path, declared) = Python::attach(|py| {
        let app = py.import("mcp_contracts")?;
        if let Some(key) = &key {
            let refused = app.getattr("mcp")?.getattr("refused")?;
            let spec = mcp_user_file_spec(offered.bind(py), &key.into_bound_py_any(py)?, &refused)?;
            Ok::<_, PyErr>((format!("/user-files/{key}"), spec.unbind()))
        } else {
            Ok(("/user-files".into(), offered.getattr(py, "user_files")?))
        }
    })?;
    if key.is_none() && !Python::attach(|py| declared.is_truthy(py))? {
        return Python::attach(|py| Ok(obj!(py, "items" => PyList::empty(py)).into_any().unbind()));
    }
    let (method, data) = if let Some(request) = request {
        let data = io
            .wait(|py| {
                let limit = declared.bind(py).get_item("max_bytes")?;
                py.import("mcp_contracts")?
                    .getattr("forms")?
                    .call_method1("read_body", (request, limit))
            })
            .await?;
        ("PUT", Some(data))
    } else if key.is_some() {
        ("DELETE", None)
    } else {
        ("GET", None)
    };
    let reply = io
        .wait(|py| {
            let app = py.import("mcp_contracts")?;
            let args = (session, method, path);
            if let Some(data) = &data {
                if !data.is_truthy(py)? {
                    return Err(PyErr::from_value(app.getattr("mcp")?.call_method1(
                        "refused",
                        ("Выберите непустой файл", "invalid", 422),
                    )?));
                }
                app.call_method("call", args, Some(&obj!(py, "content" => data)))
            } else {
                app.call_method1("call", args)
            }
        })
        .await?;
    Python::attach(|py| {
        let app = py.import("mcp_contracts")?;
        let item = mcp_user_file_response(
            declared.bind(py),
            reply.bind(py).extract()?,
            &app.getattr("_failed")?,
        )?;
        if key.is_some() {
            let log = app.getattr("log")?;
            let sid = session.getattr(py, "sid")?;
            if let Some(data) = data {
                log.call_method1(
                    "info",
                    (
                        "mcp %d: файл пользователя загружен, %d байт",
                        sid,
                        data.bind(py).len()?,
                    ),
                )?;
            } else {
                log.call_method1("info", ("mcp %d: файл пользователя убран", sid))?;
            }
        }
        Ok(item.into_any().unbind())
    })
}

#[pyfunction]
fn mcp_contract_files(session: Value, key: Option<String>, request: Option<Value>) -> Task {
    Task::new(move |io| async move {
        let result = user_files(&io, &session, key, request).await;
        close(&io, &session, result).await
    })
}

async fn status(io: &Io, session: &Value, sid: &Value) -> PyResult<Value> {
    let (key, hit) = Python::attach(|py| {
        let app = py.import("mcp_contracts")?;
        let key = (sid, app.call_method1("_user", (session,))?).into_bound_py_any(py)?;
        let hit = mcp_status_cached(
            app.getattr("STATUS")?.cast()?,
            &key,
            &app.getattr("clock")?.getattr("NOW")?,
            app.getattr("STATUS_TTL_SEC")?.extract()?,
        )?;
        Ok::<_, PyErr>((key.unbind(), hit.map(Bound::unbind)))
    })?;
    if let Some(hit) = hit {
        return Ok(hit);
    }
    let found = features(io, session).await;
    let enabled = Python::attach(|py| {
        let app = py.import("mcp_contracts")?;
        match found.and_then(|m| m.bind(py).getattr("status")?.is_truthy()) {
            Err(e) if e.matches(py, &app.getattr("HTTPException")?)? => Ok(false),
            Err(e) if e.is_instance_of::<PyException>(py) => {
                app.getattr("log")?.call_method1(
                    "warning",
                    (
                        "mcp %d: состояние не прочитано (%s)",
                        sid,
                        e.get_type(py).name()?,
                    ),
                )?;
                Ok(false)
            }
            result => result,
        }
    })?;
    if !enabled {
        return Ok(Python::attach(|py| py.None()));
    }
    let reply = io
        .wait(|py| {
            let app = py.import("mcp_contracts")?;
            app.call_method(
                "call",
                (session, "GET", "/status"),
                Some(&obj!(py,"timeout"=>app.getattr("STATUS_SEC")?)),
            )
        })
        .await;
    Python::attach(|py| {
        let app = py.import("mcp_contracts")?;
        let reply = match &reply {
            Ok(data) => Some(data.bind(py).extract()?),
            Err(e) if e.matches(py, &app.getattr("HTTPException")?)? => None,
            Err(e) => return Err(e.clone_ref(py)),
        };
        let settings = (
            app.getattr("STATES")?,
            app.getattr("QUEUE_MAX")?.extract()?,
            app.getattr("MESSAGE_MAX")?.extract()?,
        );
        mcp_status_response(
            app.getattr("STATUS")?.cast()?,
            key.bind(py),
            reply,
            settings,
            &app.getattr("clock")?.getattr("NOW")?,
            app.getattr("STATUS_KEEP")?.extract()?,
            &app.getattr("STATUS_FAILED")?,
        )
        .map(Bound::unbind)
    })
}

#[pyfunction]
fn mcp_contract_status(session: Value, sid: Value) -> Task {
    Task::new(move |io| async move {
        let result = status(&io, &session, &sid).await;
        close(&io, &session, result).await
    })
}

async fn jobs(io: &Io, session: &Value, args: Py<PyDict>, result: bool) -> PyResult<Value> {
    Python::attach(|py| {
        let app = py.import("mcp_contracts")?;
        mcp_job_access(
            session.bind(py),
            result,
            &app.getattr("access")?.getattr("tool_allowed")?,
            &app.getattr("HTTPException")?,
        )
    })?;
    let features = features(io, session).await?;
    let reply = io
        .wait(|py| {
            let app = py.import("mcp_contracts")?;
            if !features.bind(py).getattr("jobs")?.is_truthy()? {
                return Err(PyErr::from_value(app.call_method1(
                    "HTTPException",
                    (404, "Сервер не объявляет список заданий"),
                )?));
            }
            if result {
                session.bind(py).call_method0("initialize")
            } else {
                let options = obj!(py, "headers"=>&args, "timeout"=>10, "reply_max"=>1<<20);
                app.call_method("call", (session, "GET", "/jobs"), Some(&options))
            }
        })
        .await?;
    if result {
        let reply = io
            .wait(|py| {
                py.import("mcp_sections")?
                    .call_method1("call", (session, "job_result", args))
            })
            .await?;
        Python::attach(|py| {
            let error = py.import("mcp_contracts")?.getattr("HTTPException")?;
            let result = mcp_job_output(reply.bind(py).cast()?, &error)?;
            py.import("mcp_sections")?
                .call_method1("present", (session, "jobs", result))
                .map(Bound::unbind)
        })
    } else {
        Python::attach(|py| {
            let app = py.import("mcp_contracts")?;
            let (code, body) = reply.bind(py).extract()?;
            Ok(mcp_job_page(
                code,
                &body,
                &app.getattr("JOB_STATES")?,
                &app.getattr("HTTPException")?,
            )?
            .into_any()
            .unbind())
        })
    }
}

#[pyfunction]
fn mcp_contract_jobs(request: Value, sid: Value, value: String, result: bool) -> Task {
    Task::new(move |io| async move {
        let (session, args) = Python::attach(|py| {
            let app = py.import("mcp_contracts")?;
            let args = mcp_job_request(&value, result, &app.getattr("HTTPException")?)?;
            let session = app.call_method1("_session", (request, sid))?;
            Ok::<_, PyErr>((session.unbind(), args.unbind()))
        })?;
        let reply = jobs(&io, &session, args, result).await;
        close(&io, &session, reply).await
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(mcp_contract_files, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_contract_status, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_contract_jobs, m)?)
}
