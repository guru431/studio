//! Один запрос. Проверка маршрута предшествует открытию потока. При отказе
//! stream_options повтор проходит заново через те же проверки получателя.
use super::{Reply, warning};
use crate::async_task::{Io, Task, Value};
use crate::chat_execution::{chat_gateway_failure, chat_gateway_refusal};
use crate::dialog_event_rules::dialog_gateway_message;
use crate::generation::ToolCalls;
use crate::sqlite::Obj;
use crate::stream_delivery::{stream_cleaner_update, stream_mcp_result, stream_round_result};
use crate::stream_round::ChatRound;
use crate::turn_cycles::usage_payload;
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::{PyOSError, PyTimeoutError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

type Mode = (bool, bool);
type Round = (Py<ChatRound>, Py<ToolCalls>, Py<PyDict>);

fn failure<'py>(py: Python<'py>, error: impl IntoPyObject<'py>, text: &str) -> Reply {
    (error, py.None(), PyList::empty(py), text).into_py_any(py)
}

fn protected(task: &Obj<'_>) -> PyResult<bool> {
    task.py()
        .import("protected_policy")?
        .call_method1(
            "dialog",
            (task.getattr("user_id")?, task.getattr("chat_id")?),
        )?
        .is_truthy()
}

fn network_error(py: Python<'_>, err: &PyErr) -> PyResult<bool> {
    Ok(
        err.is_instance(py, &py.import("httpx")?.getattr("HTTPError")?)
            || err.is_instance(py, &py.import("upstream")?.getattr("UpstreamRefused")?),
    )
}

// Функция вызывается из within, пока контекст ответа HTTP ещё открыт.
#[pyfunction]
fn receive_response(
    response: Value,
    task: Value,
    round: Round,
    payload: Value,
    recipient: Value,
    modes: (Mode, Mode),
    route: (bool, bool),
) -> Task {
    Task::new(move |io| async move {
        let (flags, (silent, part)) = modes;
        let (routed, send_usage) = route;
        let (stream, calls, usage) = round;
        let lines = Python::attach(|py| -> PyResult<_> {
            let response = response.bind(py);
            if !response.getattr("status_code")?.eq(200)? {
                return Ok(None);
            }
            if routed && !silent && !part {
                task.call_method1(py, "_cleaner_request", (response,))?;
            }
            task.call_method0(py, "_card_free")?;
            Ok(Some(
                response
                    .call_method0("aiter_lines")?
                    .call_method0("__aiter__")?
                    .unbind(),
            ))
        })?;
        let Some(lines) = lines else {
            io.wait(|py| response.bind(py).call_method0("aread"))
                .await?;
            let refusal = Python::attach(|py| -> PyResult<_> {
                let providers = (
                    py.import("cleaner_route")?.into_any(),
                    py.import("upstream")?.into_any(),
                    py.import("profiles")?.into_any(),
                );
                let usage = (
                    send_usage,
                    py.import("chat_context")?.getattr("_usage_refused")?,
                );
                let helpers = (
                    py.import("chat_limits")?.into_any(),
                    usage.into_bound_py_any(py)?,
                );
                chat_gateway_refusal(
                    task.bind(py),
                    response.bind(py),
                    (routed, silent, part),
                    flags,
                    recipient.bind(py),
                    providers,
                    helpers,
                )?
                .map(|row| row.into_py_any(py))
                .transpose()
            })?;
            if let Some(result) = refusal {
                return Ok(result);
            }
            return io
                .wait(|py| {
                    task.bind(py).call_method(
                        "_round",
                        (payload, flags.0, flags.1),
                        Some(&obj!(py, "silent"=>silent, "part"=>part)),
                    )
                })
                .await;
        };
        let now = Python::attach(|py| py.import("clock")?.getattr("NOW").map(Bound::unbind))?;
        while let Some(line) = io.next(&lines).await? {
            let (done, error) = Python::attach(|py| {
                stream.bind(py).try_borrow_mut()?.feed_checked(
                    line.bind(py).extract()?,
                    task.bind(py),
                    calls.bind(py).try_borrow_mut()?,
                    usage.bind(py),
                    now.bind(py),
                )
            })?;
            if let Some(words) = error {
                return Python::attach(|py| {
                    failure(py, words, stream.bind(py).try_borrow()?.text())
                });
            }
            if done {
                break;
            }
        }
        Ok(Python::attach(|py| py.None()))
    })
}

struct Request {
    stream: Py<ChatRound>,
    calls: Py<ToolCalls>,
    usage: Py<PyDict>,
    routed: bool,
    recipient: Value,
    send_usage: bool,
    sent: Py<PyDict>,
    timeout: Value,
}

impl Request {
    fn prepare(task: &Obj<'_>, payload: &Bound<'_, PyDict>, mode: Mode) -> PyResult<Self> {
        let py = task.py();
        let conn = task.getattr("conn")?;
        let limits = py.import("chat_limits")?;
        let parts = py.import("chat_parts")?;
        let down = py.import("upstream")?.getattr("DEPLOYMENT_DOWN")?;
        let stream = ChatRound::new(
            mode.0,
            mode.1,
            limits.clone().into_any().unbind(),
            parts.into_any().unbind(),
            down.extract()?,
        );
        let routed = conn.getattr("routed")?.is_truthy()?;
        let recipient = py
            .import("connections")?
            .call_method1("chat_recipient", (&conn, task.getattr("model")?))?;
        let (send_usage, sent) = usage_payload(
            payload,
            limits.getattr("NO_USAGE")?.cast()?,
            &conn.getattr("id")?,
            &recipient,
        )?;
        let timeout = py.import("httpx")?.call_method(
            "Timeout",
            (limits.getattr("STREAM_READ_SEC")?,),
            Some(&obj!(py,"connect"=>30)),
        )?;
        Ok(Self {
            stream: Py::new(py, stream)?,
            calls: Py::new(py, ToolCalls::default())?,
            usage: PyDict::new(py).unbind(),
            routed,
            recipient: recipient.unbind(),
            send_usage,
            sent: sent.unbind(),
            timeout: timeout.unbind(),
        })
    }

    async fn exchange(
        &self,
        io: &Io,
        task: &Value,
        payload: Value,
        flags: Mode,
        mode: Mode,
    ) -> Reply {
        if self.routed
            && Python::attach(|py| task.bind(py).getattr("cleaner_chat").map(|v| v.is_none()))?
        {
            let remote = io
                .wait(|py| {
                    let task = task.bind(py);
                    py.import("cleaner_route")?.call_method1(
                        "context",
                        (task.getattr("conn")?, "chat", task.getattr("chat_id")?),
                    )
                })
                .await?;
            Python::attach(|py| task.setattr(py, "cleaner_chat", remote))?;
        }
        io.wait(|py| {
            let task = task.bind(py);
            let conn = task.getattr("conn")?;
            let options = obj!(py, "json"=>&self.sent, "timeout"=>&self.timeout);
            let opened = if self.routed {
                py.import("chat_records")?
                    .call_method1("_mark_routed", (&conn, task.getattr("chat_id")?))?;
                options.set_item("remote", task.getattr("cleaner_chat")?)?;
                options.set_item("hold", task.call_method0("_held")?)?;
                py.import("cleaner_route")?.call_method(
                    "stream",
                    (conn, "/chat/completions"),
                    Some(&options),
                )?
            } else {
                let url = py
                    .import("connections")?
                    .call_method1("chat_url", (&conn,))?;
                py.import("upstream")?
                    .call_method("stream", (conn, "POST", url), Some(&options))?
            };
            let round = (&self.stream, &self.calls, &self.usage);
            let route = (self.routed, self.send_usage);
            py.import("studio_native")?.call_method1(
                "within",
                (
                    opened,
                    wrap_pyfunction!(receive_response, py)?,
                    task,
                    round,
                    payload,
                    &self.recipient,
                    (flags, mode),
                    route,
                ),
            )
        })
        .await
    }

    fn result(&self, task: &Obj<'_>, silent: bool, result: Reply) -> Reply {
        let py = task.py();
        let limits = py.import("chat_limits")?;
        let now = py.import("clock")?.getattr("NOW")?;
        let stream = self.stream.bind(py);
        stream.try_borrow()?.finish(task, &now)?;
        match result {
            Err(err) if err.is_instance(py, &py.import("fastapi")?.getattr("HTTPException")?) => {
                let words = dialog_gateway_message(&err.value(py).getattr("detail")?)?;
                failure(py, words, stream.try_borrow()?.text())
            }
            Err(err) if network_error(py, &err)? => {
                let providers = (
                    py.import("cleaner_route")?.into_any(),
                    py.import("upstream")?.into_any(),
                    py.import("httpx")?.into_any(),
                );
                let words = chat_gateway_failure(
                    task,
                    err.value(py),
                    self.routed,
                    &limits.getattr("STREAM_READ_SEC")?,
                    providers,
                )?;
                failure(py, words, stream.try_borrow()?.text())
            }
            Ok(reply) if reply.is_none(py) => {
                let context = py.import("chat_context")?;
                let handlers = (
                    context.getattr("note_usage")?,
                    context.getattr("ToolCall")?,
                    limits.getattr("MODEL_ABORTED")?,
                );
                stream_round_result(
                    task,
                    stream.as_any(),
                    self.usage.bind(py),
                    self.sent.bind(py),
                    silent,
                    self.calls.bind(py).as_any(),
                    handlers,
                )
                .map(Bound::unbind)
            }
            other => other,
        }
    }
}

#[pyfunction]
pub(crate) fn chat_gateway_round(task: Value, payload: Value, flags: Mode, mode: Mode) -> Task {
    Task::new(move |io| async move {
        let request = Python::attach(|py| -> PyResult<_> {
            let task = task.bind(py);
            if protected(task)?
                && !py
                    .import("protected_policy")?
                    .call_method1("api_model_trusted", (task.getattr("conn")?,))?
                    .is_truthy()?
            {
                return Ok(None);
            }
            Request::prepare(task, payload.bind(py).cast()?, mode).map(Some)
        })?;
        let Some(request) = request else {
            return Python::attach(|py| {
                failure(py, py.import("chat_limits")?.getattr("PROTECTED_OUT")?, "")
            });
        };
        let result = request.exchange(&io, &task, payload, flags, mode).await;
        Python::attach(|py| request.result(task.bind(py), mode.0, result))
    })
}

// Тайм-аут включает повторное чтение фотографий. Проверять защищённый
// источник нужно после него, непосредственно перед отправкой на MCP.
#[pyfunction]
fn ask(_context: Value, task: Value, payload: Value) -> Task {
    Task::new(move |io| async move {
        let messages = io
            .wait(|py| {
                let task = task.bind(py);
                py.import("chat_core")?.call_method1(
                    "fill_photos",
                    (
                        task.getattr("chat_id")?,
                        task.getattr("user_id")?,
                        payload.bind(py).get_item("messages")?,
                        task.getattr("photos")?,
                    ),
                )
            })
            .await?;
        let start = Python::attach(|py| -> PyResult<_> {
            let task = task.bind(py);
            if protected(task)? {
                let server = py.import("mcp_client")?.call_method1(
                    "row",
                    (task.getattr("user_id")?, task.getattr("mcp_model_sid")?),
                )?;
                if !py
                    .import("protected_policy")?
                    .call_method1("mcp_model_trusted", (server,))?
                    .is_truthy()?
                {
                    return Ok(None);
                }
            }
            Ok(Some(
                py.import("clock")?.call_method0("NOW")?.extract::<f64>()?,
            ))
        })?;
        let Some(start) = start else {
            return Ok(Python::attach(|py| py.None()));
        };
        let reply = io.wait(|py| {
            let task = task.bind(py);
            let options = obj!(py, "target"=>task.getattr("mcp_model_target")?, "tool"=>task.getattr("mcp_model_tool")?,
                "options"=>payload, "continuing"=>task.getattr("recovery")?.eq("continue")?, "accepted"=>task.getattr("_card_free")?);
            py.import("mcp_sections")?.call_method("ask_chat", (
                task.getattr("user_id")?,task.getattr("mcp_model_sid")?,task.getattr("model")?,messages,
            ), Some(&options))
        }).await?;
        Python::attach(|py| (start, reply).into_py_any(py))
    })
}

#[pyfunction]
pub(crate) fn chat_mcp_round(task: Value, payload: Value, mode: Mode) -> Task {
    Task::new(move |io| async move {
        let (silent, part) = mode;
        let reply = io
            .wait(|py| {
                let task = task.bind(py);
                let mut deadline = task.getattr("deadline")?.extract::<f64>()?;
                if part {
                    deadline = deadline.min(task.getattr("part_deadline")?.extract()?);
                }
                let now = py.import("clock")?.call_method0("NOW")?.extract::<f64>()?;
                let timeout = py
                    .import("asyncio")?
                    .call_method1("timeout", ((deadline - now).max(0.0),))?;
                py.import("studio_native")?.call_method1(
                    "within",
                    (timeout, wrap_pyfunction!(ask, py)?, task, payload),
                )
            })
            .await;
        Python::attach(|py| {
            let task = task.bind(py);
            let limits = py.import("chat_limits")?;
            let parts = py.import("chat_parts")?;
            let answer = match reply {
                Err(err)
                    if err.is_instance(py, &py.import("fastapi")?.getattr("HTTPException")?) =>
                {
                    let detail = err.value(py).getattr("detail")?;
                    if let Ok(data) = detail.cast::<PyDict>() {
                        if data
                            .get_item("code")?
                            .is_some_and(|code| code.eq("queue_full").unwrap_or(false))
                        {
                            return (py.None(), limits.getattr("BUSY")?, PyList::empty(py), "")
                                .into_py_any(py);
                        }
                    }
                    return failure(py, dialog_gateway_message(&detail)?, "");
                }
                Err(err) if err.is_instance_of::<PyTimeoutError>(py) => {
                    let words = if part {
                        parts.getattr("TIME")?
                    } else {
                        task.call_method0("_cut_time")?
                    };
                    return failure(py, words, "");
                }
                Err(err) if err.is_instance_of::<PyOSError>(py) => {
                    warning(task, "чат %s: вложение не прочиталось (%s)", &err)?;
                    return failure(py, limits.getattr("STORAGE")?, "");
                }
                Err(err) => return Err(err),
                Ok(value) if value.is_none(py) => {
                    return failure(py, limits.getattr("PROTECTED_OUT")?, "");
                }
                Ok(value) => value.into_bound(py),
            };
            let handlers = (
                py.import("clock")?.getattr("NOW")?,
                py.import("chat_context")?.getattr("ToolCall")?,
                parts.getattr("THINK_LONG")?,
            );
            let reply = stream_mcp_result(
                task,
                answer.get_item(1)?.extract()?,
                (silent, part, answer.get_item(0)?.extract()?),
                &Bound::new(py, ToolCalls::default())?,
                &limits,
                handlers,
            )?;
            match reply {
                Some(reply) => Ok(reply.unbind()),
                None => Err(PyErr::from_value(py.import("mcp_client")?.call_method1(
                    "refused",
                    ("Слишком много данных в вызовах инструментов",),
                )?)),
            }
        })
    })
}

#[pyfunction]
fn cleaner_events(_context: Value, task: Value) -> Task {
    Task::new(move |io| async move {
        let events = Python::attach(|py| {
            py.import("cleaner_client")?
                .call_method1("events", (task.getattr(py, "cleaner_preview")?,))?
                .call_method0("__aiter__")
                .map(Bound::unbind)
        })?;
        while let Some(event) = io.next(&events).await? {
            let error = Python::attach(|py| -> PyResult<_> {
                let pair = event.bind(py);
                Ok(stream_cleaner_update(
                    &py.import("state")?.getattr("DB")?,
                    task.bind(py),
                    pair.get_item(0)?.extract()?,
                    pair.get_item(1)?.cast()?,
                    py.import("chat_limits")?.as_any(),
                )?
                .map(Bound::unbind))
            })?;
            if let Some(error) = error {
                return Ok(error);
            }
        }
        Ok(Python::attach(|py| py.None()))
    })
}

#[pyfunction]
pub(crate) fn chat_cleaner_events(task: Value) -> Task {
    Task::new(move |io| async move {
        let result = io
            .wait(|py| {
                let total = py.import("chat_limits")?.getattr("STREAM_TOTAL_SEC")?;
                let timeout = py.import("asyncio")?.call_method1("timeout", (total,))?;
                py.import("studio_native")?.call_method1(
                    "within",
                    (timeout, wrap_pyfunction!(cleaner_events, py)?, &task),
                )
            })
            .await;
        Python::attach(|py| match result {
            Err(err) if err.is_instance(py, &py.import("fastapi")?.getattr("HTTPException")?) => {
                dialog_gateway_message(&err.value(py).getattr("detail")?)?.into_py_any(py)
            }
            Err(err) if network_error(py, &err)? => {
                "Связь с Cleaner оборвалась: сохранена полученная часть".into_py_any(py)
            }
            Err(err) if err.is_instance_of::<PyTimeoutError>(py) => {
                task.call_method0(py, "_cut_time")
            }
            other => other,
        })
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(chat_gateway_round, m)?)?;
    m.add_function(wrap_pyfunction!(chat_mcp_round, m)?)?;
    m.add_function(wrap_pyfunction!(chat_cleaner_events, m)?)?;
    Ok(())
}
