//! Приём канала, ответ на приветствие и чтение кадров с ограничением числа запросов CLI.
use crate::{
    async_task::{Io, Task, Value},
    bridge_access::bridge_device,
    bridge_events::bridge_receive,
    bridge_lifecycle::agent_welcome,
    sqlite::Obj,
};
use pyo3::exceptions::{PyException, PyTimeoutError};
use pyo3::prelude::*;
use pyo3::types::PyDict;

fn current(link: &Obj<'_>) -> PyResult<bool> {
    let links = link.py().import("bridge")?.getattr("LINKS")?;
    Ok(links
        .call_method1("get", (link.getattr("agent_id")?,))?
        .is(link))
}

async fn welcome(io: &Io, link: &Value, login: Value, hello: Value) -> PyResult<()> {
    let android = Python::attach(|py| {
        hello
            .bind(py)
            .call_method1("get", ("android_v1",))?
            .is_truthy()
    })?;
    let apk = if android {
        io.wait(|py| {
            py.import("asyncio")?.call_method1(
                "to_thread",
                (py.import("agent_release")?.getattr("android")?,),
            )
        })
        .await?
    } else {
        Python::attach(|py| py.None())
    };
    io.wait(|py| {
        let link = link.bind(py);
        let hello = hello.bind(py).cast::<PyDict>()?;
        let info = if hello.contains("studio_install")? {
            py.import("studio_cli")?
                .call_method1("info", (link.getattr("user_id")?,))?
        } else {
            py.None().into_bound(py)
        };
        let frame = agent_welcome(
            link.getattr("agent_id")?.extract()?,
            &link.getattr("name")?,
            login.bind(py),
            hello,
            apk.bind(py),
            &py.import("release")?.getattr("VERSION")?,
            &info,
        )?;
        link.call_method1("send", (frame,))
    })
    .await?;
    Ok(())
}

#[pyfunction]
fn bridge_connect_socket(link: Value) -> Task {
    Task::new(move |io| async move {
        let (hello, code, login, announce) = Python::attach(|py| -> PyResult<_> {
            let b = py.import("bridge")?;
            let hello = link.getattr(py, "hello")?;
            let (code, login, announce) = crate::workspace_channel::bridge_attach(
                &py.import("state")?.getattr("DB")?,
                b.getattr("LINKS")?.cast()?,
                link.bind(py),
                &py.import("clock")?.getattr("NOW")?,
                (
                    b.getattr("record")?,
                    b.getattr("_fail_pending")?,
                    b.getattr("_offline")?,
                    b.getattr("_close_later")?,
                    b.getattr("_check_cards")?,
                ),
                (
                    b.getattr("CLOSE_PROTOCOL")?.extract()?,
                    b.getattr("CLOSE_RESTART")?.extract()?,
                    b.getattr("CLOSE_AUTH")?.extract()?,
                    b.getattr("CLOSE_REPLACED")?.extract()?,
                    b.getattr("disabled_code")?,
                ),
                &b.getattr("log")?,
            )?;
            Ok((
                hello,
                code,
                login.map_or_else(|| py.None(), Bound::unbind),
                announce,
            ))
        })?;
        if let Some(code) = code {
            io.wait(|py| link.bind(py).call_method1("close", (code,)))
                .await?;
        } else {
            // Отмена выходит наружу, а оборванный канал уберёт detach.
            if let Err(e) = welcome(&io, &link, login, hello).await {
                if !Python::attach(|py| e.is_instance_of::<PyException>(py)) {
                    return Err(e);
                }
            }
            Python::attach(|py| -> PyResult<()> {
                if announce && current(link.bind(py))? {
                    py.import("bridge")?
                        .call_method1("_online", (link.getattr(py, "agent_id")?,))?;
                }
                Ok(())
            })?;
        }
        Ok(Python::attach(|py| py.None()))
    })
}

async fn protocol_error(io: &Io, link: &Value) -> PyResult<()> {
    io.wait(|py| {
        let b = py.import("bridge")?;
        b.getattr("log")?.call_method1(
            "warning",
            (
                "агент %d: нарушение протокола",
                link.getattr(py, "agent_id")?,
            ),
        )?;
        link.bind(py)
            .call_method1("close", (b.getattr("CLOSE_PROTOCOL")?,))
    })
    .await?;
    Ok(())
}

async fn channel(io: &Io, ws: &Value, link: &Value) -> PyResult<()> {
    let first = io
        .wait(|py| {
            py.import("asyncio")?.call_method1(
                "wait_for",
                (
                    ws.bind(py).call_method0("receive")?,
                    py.import("bridge")?.getattr("HELLO_SEC")?,
                ),
            )
        })
        .await;
    let hello = first.and_then(|frame| {
        Python::attach(|py| {
            let b = py.import("bridge")?;
            let raw = b.call_method1("_frame", (frame, link))?;
            link.setattr(py, "hello", b.call_method1("parse_hello", (raw,))?)
        })
    });
    if let Err(error) = hello {
        if Python::attach(|py| error.is_instance_of::<PyTimeoutError>(py)) {
            return protocol_error(io, link).await;
        }
        return Err(error);
    }
    io.wait(|py| py.import("bridge")?.call_method1("attach", (link,)))
        .await?;
    if !Python::attach(|py| current(link.bind(py)))? {
        return Ok(());
    }
    loop {
        let frame = io.wait(|py| ws.bind(py).call_method0("receive")).await?;
        let pending = Python::attach(|py| {
            let b = py.import("bridge")?;
            bridge_receive(
                &frame.into_bound(py),
                link.bind(py),
                &b.getattr("_frame")?,
                &b.getattr("deliver")?,
                py.import("studio_cli_api")?
                    .getattr("PENDING_MAX")?
                    .extract()?,
            )
            .map(|v| v.map(Bound::unbind))
        })?;
        if let Some(tasks) = pending {
            io.wait(|py| {
                let event_loop = py.import("asyncio")?;
                event_loop.call_method(
                    "wait",
                    (tasks,),
                    Some(&obj!(py,"return_when"=>event_loop.getattr("FIRST_COMPLETED")?)),
                )
            })
            .await?;
        }
    }
}

async fn serve(io: &Io, ws: &Value, link: &Value) -> PyResult<()> {
    if let Err(e) = channel(io, ws, link).await {
        let (protocol, disconnected) = Python::attach(|py| -> PyResult<_> {
            let b = py.import("bridge")?;
            Ok((
                e.is_instance(py, &b.getattr("ProtocolError")?),
                e.is_instance(py, &b.getattr("WebSocketDisconnect")?),
            ))
        })?;
        if protocol {
            return protocol_error(io, link).await;
        }
        if !disconnected {
            return Err(e);
        }
    }
    Ok(())
}

#[pyfunction]
fn bridge_socket(ws: Value) -> Task {
    Task::new(move |io| async move {
        let (ip, row) = Python::attach(|py| -> PyResult<_> {
            let ip = py.import("auth")?.call_method1("client_ip", (&ws,))?;
            let header = ws
                .bind(py)
                .getattr("headers")?
                .call_method1("get", ("authorization", ""))?;
            let row = bridge_device(
                &py.import("state")?.getattr("DB")?,
                header.extract()?,
                "link",
                &py.import("security")?.getattr("digest")?,
            )?;
            Ok((ip.unbind(), row.map(Bound::unbind)))
        })?;
        io.wait(|py| ws.bind(py).call_method0("accept")).await?;
        let Some(row) = row else {
            io.wait(|py| {
                let b = py.import("bridge")?;
                b.getattr("log")?
                    .call_method1("warning", ("канал: неизвестный ключ с %s", ip))?;
                ws.bind(py)
                    .call_method1("close", (b.getattr("CLOSE_AUTH")?,))
            })
            .await?;
            return Ok(Python::attach(|py| py.None()));
        };
        let link = Python::attach(|py| {
            let row = row.bind(py);
            py.import("bridge")?
                .call_method1(
                    "SocketLink",
                    (
                        &ws,
                        row.get_item("id")?,
                        row.get_item("user_id")?,
                        row.get_item("name")?,
                        ip,
                        row.get_item("key_hash")?,
                    ),
                )
                .map(Bound::unbind)
        })?;
        let result = serve(&io, &ws, &link).await;
        io.wait(|py| py.import("bridge")?.call_method1("detach", (link,)))
            .await?;
        result?;
        Ok(Python::attach(|py| py.None()))
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(bridge_connect_socket, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_socket, m)?)?;
    Ok(())
}
