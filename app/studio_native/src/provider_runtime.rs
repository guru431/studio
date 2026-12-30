//! Проверка подключения и сохранение паспорта. Через границу asyncio передаются
//! только очередной маршрут и ответ либо исключение транспорта.
use crate::{
    async_task::{Io, Task, Value},
    diagnostics::{probe_millis, probe_route},
    gateway::route_outcome,
    provider_checks::provider_key_state,
    provider_checks::provider_probe_answer,
    provider_inspection::{
        ProviderInspection, provider_finish_test, provider_retry_test, provider_start_test,
    },
    provider_validation::{provider_probe_models, provider_unreachable_routes},
    sqlite::Obj,
};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

type Dict<'py> = Bound<'py, PyDict>;
type Start<'py> = (Obj<'py>, Option<Dict<'py>>);

#[pyfunction]
pub(crate) fn provider_model_target(
    conn: &Obj<'_>,
    slot: bool,
    reachable: &Obj<'_>,
) -> PyResult<Option<String>> {
    reachable.call1((conn,))?;
    if conn.getattr("routed")?.is_truthy()? {
        return Ok(None);
    }
    let url = if slot {
        format!("{}/slot/models", conn.getattr("base_url")?)
    } else {
        format!("{}/models", crate::endpoints::api_root(conn)?)
    };
    Ok(Some(url))
}

#[pyfunction]
pub(crate) fn provider_metadata_target(
    conn: &Obj<'_>,
    items: Option<&Obj<'_>>,
) -> PyResult<Option<String>> {
    let path = match items {
        Some(entries) if !entries.is_truthy()? || !conn.getattr("s06")?.is_truthy()? => {
            return Ok(None);
        }
        Some(_) => "/limits",
        None if conn.getattr("kind")?.ne("srvllm")? && !conn.getattr("s06")?.is_truthy()? => {
            return Ok(None);
        }
        None => "/model_group/info",
    };
    let base = conn.getattr("base_url")?;
    Ok(Some(format!(
        "{}{path}",
        base.extract::<&str>()?.trim_end_matches('/')
    )))
}

#[pyfunction]
pub(crate) fn provider_metadata<'py>(
    response: &Obj<'py>,
    model: &Obj<'py>,
    items: Option<&Bound<'py, PyList>>,
    read: &Obj<'py>,
    catalogue: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = response.py();
    let values = if !response.is_none() && response.getattr("is_success")?.is_truthy()? {
        let field = if items.is_some() { "services" } else { "data" };
        read.call1((response,))?.call_method1("get", (field,))?
    } else {
        py.None().into_bound(py)
    };
    match items {
        Some(items) => {
            Ok(crate::models::resolve_aliases(py, items, &values, catalogue)?.into_any())
        }
        None => crate::providers::gateway_parameters(&values, model, catalogue),
    }
}

fn reject<T>(checks: &Obj<'_>, status: u16, code: &str, message: &str) -> PyResult<T> {
    let detail = obj!(checks.py(), "code" => code, "message" => message);
    Err(PyErr::from_value(
        checks.call_method1("HTTPException", (status, detail))?,
    ))
}

fn announce(checks: &Obj<'_>, conn: &Obj<'_>, browser: bool, result: &str) -> PyResult<()> {
    let message = if browser {
        "пользователь %d: подключение %d — проверка браузером %s"
    } else {
        "пользователь %d: подключение %d — проверка %s"
    };
    checks.getattr("log")?.call_method1(
        "info",
        (
            message,
            conn.getattr("user_id")?,
            conn.getattr("id")?,
            result,
        ),
    )?;
    Ok(())
}

#[pyfunction]
fn provider_publish_check<'py>(
    conn: &Obj<'py>,
    snap: &Obj<'py>,
    passport: &Obj<'py>,
    found: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let checks = conn.py().import("checks")?;
    if !checks
        .getattr("connections")?
        .call_method1("save_passport", (snap, passport))?
        .is_truthy()?
    {
        return Err(PyErr::from_value(checks.call_method0("_changed")?));
    }
    announce(
        &checks,
        conn,
        false,
        route_outcome(&passport.get_item("routes")?)?,
    )?;
    Ok(obj!(conn.py(), "passport" => passport, "found" => found))
}

#[pyfunction]
fn provider_begin_check<'py>(conn: &Obj<'py>) -> PyResult<Start<'py>> {
    let py = conn.py();
    let checks = py.import("checks")?;
    let connections = checks.getattr("connections")?;
    let snap = connections.call_method1("snapshot", (conn,))?;
    if connections.call_method1("dropped", (conn,))?.is_truthy()? {
        let refusal = checks
            .getattr("upstream")?
            .call_method1("UpstreamRefused", ("убран",))?;
        let words = checks.call_method1("refused_words", (refusal, conn))?;
        let routes = provider_unreachable_routes(
            &checks.call_method1("_urls", (conn,))?,
            &checks.getattr("httpx")?.getattr("URL")?,
            words.extract()?,
        )?;
        let probes = checks.call_method1("_probes", (&snap,))?;
        let passport = checks.call_method1(
            "passport",
            (conn, "server", routes, PyList::empty(py), probes),
        )?;
        let report = provider_publish_check(conn, &snap, &passport, &PyDict::new(py))?;
        return Ok((snap, Some(report)));
    }
    if !conn.getattr("proxied")?.is_truthy()? {
        return reject(
            &checks,
            409,
            "direct",
            "прямое подключение проверяет браузер",
        );
    }
    Ok((snap, None))
}

fn failure(
    checks: &Obj<'_>,
    conn: &Obj<'_>,
    error: &Obj<'_>,
    cleaner: bool,
    test: bool,
) -> PyResult<String> {
    if error.is_instance(&checks.getattr("HTTPException")?)? {
        let detail = error.getattr("detail")?.get_item("message")?;
        return if test {
            let limit = checks.getattr("WORDS_MAX")?.extract::<usize>()?;
            Ok(detail.str()?.to_string().chars().take(limit).collect())
        } else {
            detail.extract()
        };
    }
    if error.is_instance(&checks.getattr("upstream")?.getattr("UpstreamRefused")?)? {
        return checks
            .call_method1("refused_words", (error, conn))?
            .extract();
    }
    let timeout = checks.getattr(if test {
        "PROBE_TIMEOUT_SEC"
    } else {
        "CHECK_TIMEOUT_SEC"
    })?;
    if cleaner {
        return checks
            .getattr("cleaner_route")?
            .call_method1("down", (error, timeout))?
            .extract();
    }
    let text = checks
        .call_method1("_down", (error, timeout))?
        .extract::<String>()?;
    Ok(if test {
        text.replace("не отвечает", "не ответила")
    } else {
        text
    })
}

#[pyfunction]
fn provider_receive_route<'py>(
    mut plan: PyRefMut<'py, ProviderInspection>,
    conn: &Obj<'py>,
    start: &Obj<'py>,
    response: &Obj<'py>,
    error: &Obj<'py>,
) -> PyResult<()> {
    receive_route(&mut plan, conn, start, response, error)
}

fn receive_route<'py>(
    plan: &mut ProviderInspection,
    conn: &Obj<'py>,
    start: &Obj<'py>,
    response: &Obj<'py>,
    error: &Obj<'py>,
) -> PyResult<()> {
    let py = conn.py();
    let checks = py.import("checks")?;
    let (channel, path) = plan
        .target()
        .ok_or_else(|| pyo3::exceptions::PyValueError::new_err("check completed"))?;
    let via = channel == "cleaner";
    let cleaner = checks.getattr("cleaner_route")?;
    let limit = checks.getattr("WORDS_MAX")?.extract::<usize>()?;
    let none = py.None().into_bound(py);
    if !via && !error.is_none() && error.is_instance(&checks.getattr("HTTPException")?)? {
        return Err(PyErr::from_value(error.clone()));
    }
    let row = if channel == "keyless" {
        none.clone()
    } else {
        let route = if via {
            format!("{}{path}", cleaner.getattr("AGENT_PATH")?)
        } else {
            path.to_owned()
        };
        let name = checks
            .getattr("httpx")?
            .call_method1("URL", (route,))?
            .getattr("path")?;
        let path = name.extract::<&str>()?;
        if !error.is_none() {
            let words = failure(&checks, conn, error, via, false)?;
            probe_route(py, path, None, None, &none, Some(&words))?.into_any()
        } else {
            let now = checks.getattr("clock")?.call_method0("NOW")?;
            let ms = probe_millis(start.extract()?, now.extract()?);
            let status = response.getattr("status_code")?.extract()?;
            let key = provider_key_state(
                response,
                checks.getattr("KEY_WORDS")?.cast()?,
                limit,
                if via { &cleaner } else { &none },
            )?;
            probe_route(py, path, Some(ms), Some(status), &key, None)?.into_any()
        }
    };
    plan.accept(
        &row,
        response,
        checks.getattr("UNVERIFIED")?.cast()?,
        &cleaner.getattr("words")?,
        limit as isize,
    )
}

#[pyfunction]
fn provider_probe_failure<'py>(conn: &Obj<'py>, error: &Obj<'py>) -> PyResult<Dict<'py>> {
    let py = conn.py();
    let words = failure(
        py.import("checks")?.as_any(),
        conn,
        error,
        conn.getattr("routed")?.is_truthy()?,
        true,
    )?;
    Ok(obj!(py, "ok" => false, "ms" => py.None(), "words" => words))
}

#[pyfunction]
fn provider_check_model(conn: &Obj<'_>, model: &Obj<'_>) -> PyResult<()> {
    let checks = conn.py().import("checks")?;
    let links = checks
        .getattr("sections")?
        .call_method1("links", (conn.getattr("user_id")?, "chat"))?;
    if !provider_probe_models(conn, &links)?.contains(model)? {
        return reject(
            &checks,
            422,
            "model",
            "пробный ответ — только у отмеченной модели чата",
        );
    }
    Ok(())
}

#[pyfunction]
fn provider_browser_result<'py>(
    conn: &Obj<'py>,
    result: &str,
    report: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let checks = conn.py().import("checks")?;
    match result {
        "server" => return reject(&checks, 409, "server", "это подключение проверяет сервер"),
        "changed" => return Err(PyErr::from_value(checks.call_method0("_changed")?)),
        _ => announce(&checks, conn, true, result)?,
    }
    Ok(report.clone())
}

fn expected(py: Python<'_>, error: &PyErr) -> PyResult<bool> {
    Ok(
        error.is_instance(py, &py.import("checks")?.getattr("HTTPException")?)
            || error.is_instance(py, &py.import("httpx")?.getattr("HTTPError")?)
            || error.is_instance(py, &py.import("upstream")?.getattr("UpstreamRefused")?),
    )
}

#[pyfunction]
fn provider_check(conn: Value) -> Task {
    Task::new(move |io| async move {
        let (snap, report) = Python::attach(|py| {
            provider_begin_check(conn.bind(py))
                .map(|(snap, report)| (snap.unbind(), report.map(Bound::unbind)))
        })?;
        if let Some(report) = report {
            return Ok(report.into_any());
        }
        let mut plan = Python::attach(|py| {
            let checks = py.import("checks")?;
            ProviderInspection::new(
                conn.bind(py),
                &checks.getattr("_urls")?,
                checks.call_method0("_model_rules")?.extract()?,
            )
        })?;
        while let Some((channel, path)) = plan.target() {
            let start = Python::attach(|py| -> PyResult<Value> {
                if channel == "keyless" {
                    Ok(py.None())
                } else {
                    Ok(py.import("clock")?.call_method0("NOW")?.unbind())
                }
            })?;
            let reply = io
                .wait(|py| {
                    let options =
                        obj!(py, "timeout"=>py.import("checks")?.getattr("CHECK_TIMEOUT_SEC")?);
                    let transport = if channel == "cleaner" {
                        "cleaner_route"
                    } else {
                        options.set_item("keyless", channel == "keyless")?;
                        "upstream"
                    };
                    py.import(transport)?.call_method(
                        "request",
                        (&conn, "GET", path),
                        Some(&options),
                    )
                })
                .await;
            Python::attach(|py| {
                let (response, error) = match reply {
                    Ok(r) => (r, py.None()),
                    Err(e) if expected(py, &e)? => (py.None(), e.into_value(py).into_any()),
                    Err(e) => return Err(e),
                };
                receive_route(
                    &mut plan,
                    conn.bind(py),
                    start.bind(py),
                    response.bind(py),
                    error.bind(py),
                )
            })?;
        }
        Python::attach(|py| {
            let checks = py.import("checks")?;
            let (conn, snap) = (conn.bind(py), snap.bind(py));
            let (report, found) = plan.report(
                conn,
                snap,
                (
                    checks.getattr("passport")?,
                    checks.getattr("_probes")?,
                    checks.getattr("found_of")?,
                ),
            )?;
            Ok(provider_publish_check(conn, snap, &report, &found)?
                .into_any()
                .unbind())
        })
    })
}

async fn send_probe(io: &Io, conn: &Value, body: &Py<PyDict>, tokens: usize) -> PyResult<Value> {
    let routed = Python::attach(|py| conn.bind(py).getattr("routed")?.is_truthy())?;
    let remote = if routed {
        Some(
            io.wait(|py| {
                py.import("cleaner_route")?.call_method1(
                    "context",
                    (conn, "probe", conn.bind(py).getattr("id")?.str()?),
                )
            })
            .await?,
        )
    } else {
        None
    };
    let post = |py: Python<'_>, payload: &Py<PyDict>| {
        let options =
            obj!(py,"timeout"=>py.import("checks")?.getattr("PROBE_TIMEOUT_SEC")?,"json"=>payload);
        let request = if let Some(token) = &remote {
            options.set_item("remote", token)?;
            py.import("cleaner_route")?.call_method(
                "request",
                (conn, "POST", "/chat/completions"),
                Some(&options),
            )?
        } else {
            let url = py
                .import("connections")?
                .call_method1("chat_url", (conn,))?;
            py.import("upstream")?
                .call_method("request", (conn, "POST", url), Some(&options))?
        };
        Ok::<_, PyErr>(request.unbind())
    };
    let response = io.wait(|py| Ok(post(py, body)?.into_bound(py))).await?;
    let retry = Python::attach(|py| {
        provider_retry_test(
            response.bind(py),
            body.bind(py),
            tokens,
            &py.import("upstream")?.getattr("json_body")?,
        )
        .map(|v| v.map(Bound::unbind))
    })?;
    match retry {
        Some(payload) => io.wait(|py| Ok(post(py, &payload)?.into_bound(py))).await,
        None => Ok(response),
    }
}

#[pyfunction]
fn provider_probe(conn: Value, model: Value) -> Task {
    Task::new(move |io| async move {
        let (snap, params, body, start, tokens) = Python::attach(|py| {
            let c = py.import("checks")?;
            let connections = py.import("connections")?;
            let tokens = c.getattr("PROBE_TOKENS")?.extract()?;
            let prepared = provider_start_test(
                conn.bind(py),
                model.bind(py),
                &connections,
                (
                    c.getattr("sections")?.getattr("is_local")?,
                    c.getattr("cleaner_route")?.getattr("refuse_forced")?,
                    c.getattr("core")?.getattr("provider_check_model")?,
                ),
                (
                    c.getattr("profiles")?.getattr("request_params")?,
                    c.getattr("model_options")?.getattr("api_id")?,
                    c.getattr("clock")?.getattr("NOW")?,
                ),
                (c.getattr("PROBE_TEXT")?.extract()?, tokens),
            );
            match prepared {
                Ok(Some((snap, params, body, start))) => {
                    Ok((snap.unbind(), params.unbind(), body.unbind(), start, tokens))
                }
                Ok(None) => {
                    let reason = py
                        .import("upstream")?
                        .call_method1("UpstreamRefused", ("убран",))?;
                    Err(PyErr::from_value(
                        connections.call_method1("refused", (&conn, reason))?,
                    ))
                }
                Err(e) if e.is_instance_of::<pyo3::exceptions::PyValueError>(py) => {
                    let args = e.value(py).getattr("args")?;
                    reject(
                        &c,
                        409,
                        args.get_item(0)?.extract()?,
                        args.get_item(1)?.extract()?,
                    )
                }
                Err(e) => Err(e),
            }
        })?;
        let reply = send_probe(&io, &conn, &body, tokens).await;
        Python::attach(|py| {
            let c = py.import("checks")?;
            let conn = conn.bind(py);
            let result = match reply {
                Ok(response) => provider_probe_answer(
                    response.bind(py),
                    conn,
                    params.bind(py),
                    probe_millis(start, py.import("clock")?.call_method0("NOW")?.extract()?),
                    c.getattr("WORDS_MAX")?.extract()?,
                    (
                        c.getattr("cleaner_route")?,
                        c.getattr("profiles")?.getattr("refusal")?,
                        c.getattr("_refusal")?,
                    ),
                )?,
                Err(e) if expected(py, &e)? => provider_probe_failure(conn, e.value(py))?,
                Err(e) => return Err(e),
            };
            let report = provider_finish_test(
                conn,
                snap.bind(py),
                model.bind(py),
                &result,
                (
                    c.getattr("clock")?.getattr("NOW")?,
                    c.getattr("_with_probes")?,
                    c.getattr("connections")?.getattr("save_passport")?,
                ),
                &c.getattr("log")?,
            )?;
            match report {
                Some(data) => Ok(data.into_any().unbind()),
                None => Err(PyErr::from_value(c.call_method0("_changed")?)),
            }
        })
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(provider_check, m)?)?;
    m.add_function(wrap_pyfunction!(provider_probe, m)?)?;
    m.add_function(wrap_pyfunction!(provider_model_target, m)?)?;
    m.add_function(wrap_pyfunction!(provider_metadata_target, m)?)?;
    m.add_function(wrap_pyfunction!(provider_metadata, m)?)?;
    m.add_function(wrap_pyfunction!(provider_begin_check, m)?)?;
    m.add_function(wrap_pyfunction!(provider_publish_check, m)?)?;
    m.add_function(wrap_pyfunction!(provider_receive_route, m)?)?;
    m.add_function(wrap_pyfunction!(provider_probe_failure, m)?)?;
    m.add_function(wrap_pyfunction!(provider_check_model, m)?)?;
    m.add_function(wrap_pyfunction!(provider_browser_result, m)?)?;
    Ok(())
}
