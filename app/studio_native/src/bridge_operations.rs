//! Операции сеанса моста. Ошибки ответа не раскрывают данные подключений.
//! Отмена asyncio проходит через все блокировки и закрывает поток.
use crate::{
    agent_exchange::cli_response,
    async_task::{Io, Task, Value},
    bridge_events::bridge_close_links,
    bridge_updates::bridge_reconnected,
    cli_session::{cli_check_plan, cli_check_reply},
    sqlite::Obj,
};
use pyo3::exceptions::{
    PyException, PyPermissionError, PyRecursionError, PyTimeoutError, PyValueError,
};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PySet, PyTuple};

fn bridge(py: Python<'_>) -> PyResult<Bound<'_, PyModule>> {
    py.import("bridge")
}

#[pyfunction]
fn bridge_complete_batch(link: &Obj<'_>, frame: &Obj<'_>) -> PyResult<()> {
    let py = link.py();
    let m = bridge(py)?;
    let result = bridge_reconnected(
        link,
        frame,
        (
            m.getattr("LINKS")?.cast_into()?,
            m.getattr("CARDS")?.cast_into()?,
        ),
        (
            m.getattr("ASK_WORDS")?.cast_into()?,
            m.getattr("DONE_WORDS")?.cast_into()?,
        ),
        (
            m.getattr("_phone_turn")?,
            m.getattr("code_attention")?.getattr("completed")?,
            m.getattr("_push")?,
            m.getattr("_after_turn")?,
        ),
        &m.getattr("clock")?.getattr("NOW")?,
        (
            m.getattr("COMPLETIONS_MAX")?.extract()?,
            m.getattr("COMPLETION_AGE_MAX")?.extract()?,
        ),
    )?;
    if let Some((valid, count)) = result {
        let log = m.getattr("log")?;
        let aid = link.getattr("agent_id")?;
        if valid {
            log.call_method1("info", ("агент %d: досланных завершений %d", aid, count))?;
        } else {
            log.call_method1("warning", ("агент %d: неверные досланные завершения", aid))?;
        }
    }
    Ok(())
}

async fn check_cli(io: &Io, link: &Value, rid: &Value, probe: bool) -> PyResult<()> {
    let plan = Python::attach(|py| -> PyResult<_> {
        let m = bridge(py)?;
        let link = link.bind(py);
        if !m
            .getattr("LINKS")?
            .call_method1("get", (link.getattr("agent_id")?,))?
            .is(link)
        {
            return Ok(None);
        }
        let info = m
            .getattr("studio_cli")?
            .call_method1("info", (link.getattr("user_id")?,))?;
        let now = m.getattr("clock")?.call_method0("NOW")?.extract()?;
        let (check, info) = cli_check_plan(link, &info, probe, now)?;
        Ok(Some((check, info.unbind())))
    })?;
    let Some((check, mut info)) = plan else {
        return Ok(());
    };
    if check {
        let tested = io
            .wait(|py| {
                let timeout = py.import("asyncio")?.call_method1("timeout", (35,))?;
                let inspect = bridge(py)?.getattr("studio_cli_api")?.getattr("probe")?;
                py.import("studio_native")?
                    .call_method1("scoped", (timeout, inspect, link.getattr(py, "user_id")?))
            })
            .await;
        info = Python::attach(|py| {
            link.setattr(py, "studio_checking", false)?;
            match tested {
                Err(e) if e.is_instance_of::<PyTimeoutError>(py) => {
                    Ok(obj!(py,"warning"=>"network").into_any().unbind())
                }
                result => result,
            }
        })?;
    }
    let (reply, android) = Python::attach(|py| -> PyResult<_> {
        let l = link.bind(py);
        let reply = cli_check_reply(l, rid.bind(py), info.bind(py), check)?;
        Ok((
            reply.unbind(),
            l.getattr("hello")?
                .call_method1("get", ("android_v1",))?
                .is_truthy()?,
        ))
    })?;
    if android {
        let release = io
            .wait(|py| {
                py.import("asyncio")?.call_method1(
                    "to_thread",
                    (bridge(py)?.getattr("agent_release")?.getattr("android")?,),
                )
            })
            .await?;
        Python::attach(|py| reply.bind(py).set_item("android_release", release))?;
    }
    io.wait(|py| link.bind(py).call_method1("send", (reply,)))
        .await?;
    Ok(())
}

#[pyfunction]
fn bridge_check_cli(link: Value, rid: Value, probe: bool) -> Task {
    Task::new(move |io| async move {
        let result = check_cli(&io, &link, &rid, probe).await;
        Python::attach(|py| {
            if let Err(e) = result {
                if !e.is_instance_of::<PyException>(py) {
                    return Err(e);
                }
            }
            Ok(py.None())
        })
    })
}

#[pyfunction]
fn bridge_watch_request(
    request: Value,
    aid: Value,
    chat: Value,
    op: Value,
    quiet: bool,
    args: Py<PyDict>,
) -> Task {
    Task::new(move |io| async move {
        let q = Python::attach(|py| -> PyResult<_> {
            let m = bridge(py)?;
            let state = request.getattr(py, "state")?;
            let session = m.call_method1("tag", (state.getattr(py, "digest")?,))?;
            let window = py
                .import("code_transport")?
                .call_method1("_window", (&request,))?;
            let project = args.bind(py).as_any().get_item("project")?;
            Ok(m.call_method1(
                "watch",
                (
                    &aid,
                    &chat,
                    session,
                    state.getattr(py, "user")?.getattr(py, "id")?,
                    window,
                    project,
                ),
            )?
            .unbind())
        })?;
        let answer = io
            .wait(|py| {
                let params = args.bind(py).copy()?;
                params.set_item("quiet", quiet)?;
                params.set_item("chat", &chat)?;
                py.import("code_transport")?
                    .call_method("ask", (request, &aid, op), Some(&params))
            })
            .await;
        Python::attach(|py| match answer {
            Ok(data) => Ok((q, data).into_pyobject(py)?.into_any().unbind()),
            Err(e) => {
                bridge(py)?.call_method1("unwatch", (aid, chat, q))?;
                Err(e)
            }
        })
    })
}

#[pyfunction]
fn bridge_stop_channels() -> Task {
    Task::new(move |io| async move {
        let draining = Python::attach(|py| -> PyResult<_> {
            let m = bridge(py)?;
            let targets = m.getattr("LINKS")?.call_method0("values")?;
            let links = py.import("builtins")?.call_method1("tuple", (targets,))?;
            bridge_close_links(
                &py.import("state")?.getattr("DB")?,
                &links,
                m.getattr("CLOSE_RESTART")?.extract()?,
                false,
            )?;
            let tasks = m.getattr("TASKS")?;
            if !tasks.is_truthy()? {
                return Ok(None);
            }
            let pending = py.import("builtins")?.call_method1("list", (tasks,))?;
            let kwargs = obj!(py,"timeout"=>m.getattr("STOP_SEC")?);
            Ok(Some(
                py.import("asyncio")?
                    .call_method("wait", (pending,), Some(&kwargs))?
                    .unbind(),
            ))
        })?;
        if let Some(wait) = draining {
            io.wait(|py| Ok(wait.into_bound(py))).await?;
        }
        io.wait(|py| {
            let tasks = bridge(py)?.getattr("TASKS")?;
            for task in tasks.cast::<PySet>()?.iter() {
                task.call_method0("cancel")?;
            }
            let rest = py.import("builtins")?.call_method1("tuple", (tasks,))?;
            py.import("asyncio")?.call_method(
                "gather",
                rest.cast::<PyTuple>()?,
                Some(&obj!(py,"return_exceptions"=>true)),
            )
        })
        .await?;
        Ok(Python::attach(|py| py.None()))
    })
}

async fn relay(
    io: &Io,
    link: &Value,
    rid: &Value,
    first: Value,
    queue: Value,
    status: &mut u16,
) -> PyResult<()> {
    let exchange = Python::attach(|py| -> PyResult<_> {
        let api = py.import("studio_cli_api")?;
        Ok(api
            .getattr("core")?
            .call_method1(
                "CliExchange",
                (
                    link,
                    first,
                    api.getattr("PATHS")?,
                    api.getattr("authorize")?,
                ),
            )?
            .unbind())
    })?;
    io.wait(|py| {
        let native = py.import("studio_native")?;
        let parts = native
            .getattr("core")?
            .call_method1("cli_receive_parts", (&exchange, queue))?;
        let timeout = py.import("asyncio")?.call_method1("timeout", (300,))?;
        native.call_method1("scoped", (timeout, native.getattr("execute")?, parts))
    })
    .await?;
    let body = io
        .wait(|py| {
            let api = py.import("studio_cli_api")?;
            py.import("studio_native")?.call_method1(
                "scoped",
                (
                    api.getattr("DECODE_SLOTS")?,
                    api.getattr("async_file")?.getattr("file_io")?,
                    exchange.getattr(py, "decode")?,
                    api.getattr("MAX_BODY")?,
                    api.getattr("JSON_VALUES_MAX")?,
                ),
            )
        })
        .await?;
    // Повторная авторизация обязательна после получения всех частей.
    // Лишь затем допускается расшифровка ключа для проверенного адреса.
    let (url, headers, token, timeout): (Value, Value, Value, Value) = Python::attach(|py| {
        exchange
            .bind(py)
            .call_method1(
                "prepare",
                (
                    link,
                    &body,
                    py.import("studio_cli_api")?.getattr("authorize")?,
                ),
            )?
            .extract()
    })?;
    *status = 502;
    let result=io.wait(|py|{
        let api=py.import("studio_cli_api")?;
        let caller=api.call_method("SimpleNamespace",(),Some(&obj!(py,"id"=>"studio_cli")))?;
        let key=api.getattr("security")?.call_method1("decrypt",(token,))?;
        let fields=obj!(py,"headers"=>headers,"auth"=>format!("Bearer {key}"),"json"=>body,"timeout"=>timeout);
        let stream=api.getattr("upstream")?.call_method("stream",(caller,"POST",url),Some(&fields))?;
        py.import("studio_native")?.call_method1("within",(stream,api.getattr("core")?.getattr("cli_forward_response")?,link,rid))
    }).await?;
    *status = Python::attach(|py| result.extract(py))?;
    Ok(())
}

#[pyfunction]
pub(super) fn cli_relay_request(link: Value, rid: Value, first: Value, queue: Value) -> Task {
    Task::new(move |io| async move {
        let mut status = 400;
        if let Err(e) = relay(&io, &link, &rid, first, queue, &mut status).await {
            Python::attach(|py| -> PyResult<()> {
                if !e.is_instance_of::<PyException>(py) {
                    return Err(e);
                }
                let api = py.import("studio_cli_api")?;
                if e.is_instance_of::<PyPermissionError>(py)
                    || e.is_instance(py, &api.getattr("HTTPException")?)
                    || e.is_instance(py, &api.getattr("InvalidToken")?)
                {
                    status = 403;
                } else if !(e.is_instance_of::<PyValueError>(py)
                    || e.is_instance_of::<PyRecursionError>(py)
                    || e.is_instance_of::<PyTimeoutError>(py)
                    || e.is_instance(py, &api.getattr("httpx")?.getattr("HTTPError")?)
                    || e.is_instance(py, &api.getattr("upstream")?.getattr("UpstreamRefused")?))
                {
                    status = 502;
                }
                Ok(())
            })?;
        }
        // Успешный поток уже послал свой завершающий кадр.
        if status != 200 {
            let sent = io
                .wait(|py| {
                    let frame = cli_response(rid.bind(py), &obj!(py,"status"=>status,"end"=>true))?;
                    link.bind(py).call_method1("send", (frame,))
                })
                .await;
            if let Err(e) = sent {
                if !Python::attach(|py| e.is_instance_of::<PyException>(py)) {
                    return Err(e);
                }
            }
        }
        Ok(Python::attach(|py| py.None()))
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(bridge_complete_batch, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_check_cli, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_watch_request, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_stop_channels, m)?)?;
    m.add_function(wrap_pyfunction!(cli_relay_request, m)?)?;
    Ok(())
}
