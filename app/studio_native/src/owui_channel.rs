//! Открытие канала, сверка незавершённых ответов и смена рабочего токена при получении кадра.
use super::{owui_socket_open, owui_socket_resume, owui_socket_step};
use crate::async_task::{Io, Task, Value};
use crate::owui_session::{owui_pending_ids, owui_wire_token};
use pyo3::IntoPyObjectExt;
use pyo3::prelude::*;
use pyo3::types::PySet;

async fn frame(
    io: &Io,
    link: &Value,
    joining: Option<&Value>,
    timeout: &Value,
    refusal: &Value,
    dropped: &Value,
) -> PyResult<Option<Py<PySet>>> {
    let incoming = io
        .wait(|py| link.bind(py).call_method1("_recv", (timeout,)))
        .await?;
    let (reply, chats) = Python::attach(|py| {
        let (reply, chats) = owui_socket_step(
            link.bind(py),
            incoming.bind(py).extract()?,
            joining.map(|v| v.bind(py)),
            refusal.bind(py),
            dropped.bind(py),
        )?;
        Ok::<_, PyErr>((reply.map(Bound::unbind), chats.map(Bound::unbind)))
    })?;
    if let Some(reply) = reply {
        io.wait(|py| {
            link.bind(py)
                .getattr("transport")?
                .call_method1("send", (&reply,))
        })
        .await?;
        if joining.is_none() {
            Python::attach(|py| {
                if !reply.bind(py).eq("3")? {
                    py.import("owui_link")?.getattr("log")?.call_method1(
                        "info",
                        (
                            "owui %d: отказ обратному вызову",
                            link.bind(py).getattr("acc")?.getattr("id")?,
                        ),
                    )?;
                }
                Ok::<_, PyErr>(())
            })?;
        }
    }
    Ok(chats)
}

#[pyfunction]
pub(crate) fn owui_join(
    link: Value,
    token: Value,
    timeout: Value,
    limits: (f64, f64, f64),
    refusal: Value,
    dropped: Value,
) -> Task {
    Task::new(move |io| async move {
        let opening = io
            .wait(|py| link.bind(py).call_method1("_recv", (&timeout,)))
            .await?;
        io.wait(|py| {
            let channel = link.bind(py);
            let hello = owui_socket_open(
                channel,
                opening.bind(py).extract()?,
                token.bind(py),
                limits,
                dropped.bind(py),
            )?;
            channel.getattr("transport")?.call_method1("send", (hello,))
        })
        .await?;
        let chats = loop {
            if let Some(chats) =
                frame(&io, &link, Some(&token), &timeout, &refusal, &dropped).await?
            {
                break chats;
            }
        };
        let active = Python::attach(|py| link.bind(py).getattr("turns")?.is_truthy())?;
        if active {
            let chats =
                Python::attach(|py| chats.bind(py).iter().map(Bound::unbind).collect::<Vec<_>>());
            for chat in chats {
                // Проверяем только те ответы, которые уже были в момент запроса.
                let pending = Python::attach(|py| {
                    let turns = link.bind(py).getattr("turns")?;
                    owui_pending_ids(turns.cast()?, chat.bind(py)).map(Bound::unbind)
                })?;
                let tasks = io
                    .wait(|py| {
                        let path = format!("/api/tasks/chat/{}", chat.bind(py));
                        py.import("owui")?
                            .call_method1("call", (link.getattr(py, "acc")?, "GET", path))
                    })
                    .await?;
                Python::attach(|py| {
                    owui_socket_resume(
                        link.bind(py),
                        pending.bind(py),
                        tasks.bind(py),
                        &py.import("upstream")?.getattr("json_body")?,
                    )
                })?;
            }
            Python::attach(|py| link.call_method0(py, "_released"))?;
        }
        Python::attach(|py| link.call_method1(py, "_set", ("up",)))
    })
}

async fn rejoin(io: &Io, link: &Value) -> PyResult<()> {
    let access = io
        .wait(|py| {
            py.import("owui_tokens")?
                .call_method1("access", (link.getattr(py, "acc")?,))
        })
        .await;
    let token = Python::attach(|py| {
        let client = link.bind(py);
        match access {
            Err(err) if err.matches(py, &py.import("owui_tokens")?.getattr("Unavailable")?)? => {
                let code = err.value(py).getattr("code")?;
                let aid = client.getattr("acc")?.getattr("id")?;
                py.import("owui_link")?
                    .getattr("log")?
                    .call_method1("info", ("owui %d: токен не обновлён (код %s)", aid, code))?;
                Ok(None)
            }
            Ok(token) if token.bind(py).eq(client.getattr("sent_token")?)? => Ok(None),
            other => other.map(Some),
        }
    })?;
    if let Some(token) = token {
        io.wait(|py| {
            let payload = owui_wire_token(token.bind(py), true)?;
            link.bind(py)
                .getattr("transport")?
                .call_method1("send", (payload,))
        })
        .await?;
        Python::attach(|py| link.bind(py).setattr("sent_token", token))?;
    }
    Ok(())
}

#[pyfunction]
fn owui_pump(link: Value, refusal: Value, dropped: Value) -> Task {
    Task::new(move |io| async move {
        loop {
            let timeout = Python::attach(|py| link.getattr(py, "silence"))?;
            frame(&io, &link, None, &timeout, &refusal, &dropped).await?;
            rejoin(&io, &link).await?;
            if Python::attach(|py| link.bind(py).call_method0("_idle")?.is_truthy())? {
                return Python::attach(|py| true.into_py_any(py));
            }
        }
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(owui_join, m)?)?;
    m.add_function(wrap_pyfunction!(owui_pump, m)?)
}
