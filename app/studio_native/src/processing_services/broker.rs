//! От указания локального клиента до разрешённой стороны туннеля.
//! При обращении к сервису проверка ключа предшествует передаче даже заголовков.
use super::proxy::{header, write};
use crate::{
    async_task::{Io, Task, Value},
    broker_policy::broker_tunnel_tasks,
    broker_session::{broker_client, broker_finish, broker_forward, broker_open, broker_outbound},
    broker_wire::{broker_ips, service_packet},
    sqlite::Obj,
};
use base64::{Engine, engine::general_purpose::STANDARD};
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::{PyEOFError, PyOSError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::PyBytesMethods;
use pyo3::types::{PyDict, PySet};
use sha2::{Digest, Sha256};

#[pyfunction]
fn broker_service_request(raw: Value, service: Value, reader: Value, writer: Value) -> Task {
    Task::new(move |io| async move {
        let (host, port, tls, pin, length, expect, packet) = Python::attach(|py| -> PyResult<_> {
            let (host, port, tls, pin, length, expect, packet) =
                service_packet(raw.extract(py)?, service.bind(py).cast()?)?;
            let pin = match pin {
                Some(pin) if pin.is_truthy()? => Some(pin.extract::<String>()?),
                _ => None,
            };
            Ok((host, port, tls, pin, length, expect, packet))
        })?;
        let pair = io
            .wait(|py| {
                let app = py.import("media_broker")?;
                let context = if pin.is_some() {
                    app.call_method0("_pinned_context")?
                } else {
                    tls.into_pyobject(py)?.to_owned().into_any()
                };
                app.call_method(
                    "connect",
                    (host, port),
                    Some(&obj!(py, "public"=>false, "tls"=>context)),
                )
            })
            .await?;
        let (remote, upstream): (Value, Value) = Python::attach(|py| pair.extract(py))?;
        let result = async {
            if let Some(pin) = pin {
                Python::attach(|py| -> PyResult<()> {
                    let app = py.import("media_broker")?;
                    let key = app.call_method1("_peer_key", (&upstream,))?;
                    let actual = STANDARD.encode(Sha256::digest(key.extract::<&[u8]>()?));
                    let expected = pin
                        .strip_prefix("sha256//")
                        .ok_or_else(|| PyValueError::new_err("service pin"))?;
                    if !app
                        .getattr("hmac")?
                        .call_method1("compare_digest", (actual, expected))?
                        .is_truthy()?
                    {
                        return Err(PyValueError::new_err("service pin"));
                    }
                    Ok(())
                })?;
            }
            write(&io, &upstream, &packet).await?;
            if expect {
                write(&io, &writer, b"HTTP/1.1 100 Continue\r\n\r\n").await?;
            }
            io.wait(|py| {
                let app = py.import("media_broker")?;
                let core = app.getattr("core")?;
                let aio = py.import("asyncio")?;
                let send = core.call_method1("broker_transfer", (reader, &upstream, length))?;
                let upload =
                    aio.call_method1("create_task", (app.call_method1("execute", (send,))?,))?;
                let download = aio.call_method1(
                    "create_task",
                    (app.call_method1("relay", (remote, writer))?,),
                )?;
                app.call_method1(
                    "execute",
                    (core.call_method1("broker_exchange", (upload, download))?,),
                )
            })
            .await
        }
        .await;
        Python::attach(|py| upstream.call_method0(py, "close"))?;
        result
    })
}

async fn admit(
    io: &Io,
    admission: Value,
    broker: &Value,
    reader: &Value,
    writer: &Value,
    task: &Value,
    upstream: &mut Option<(Value, Value)>,
) -> PyResult<()> {
    let identity = io
        .wait(|py| reader.bind(py).call_method1("readexactly", (33,)))
        .await?;
    let (token, response, tunnel) = Python::attach(|py| -> PyResult<_> {
        let broker = broker.bind(py);
        let (token, response, tunnel) = broker_open(
            identity.bind(py).cast()?,
            &broker.getattr("job_allowed")?,
            &broker.getattr("policy")?,
            task.bind(py),
            broker.getattr("tunnels")?.cast()?,
        )?;
        Ok((
            token.unbind(),
            response.map(|bytes| bytes.as_bytes().to_vec()),
            tunnel.map(Bound::unbind),
        ))
    })?;
    if let Some(response) = response {
        return write(io, writer, &response).await;
    }
    let tunnel = tunnel.ok_or_else(|| PyValueError::new_err("tunnel"))?;
    let (mode, allowed, proxy, service): (String, Value, Value, Value) =
        Python::attach(|py| tunnel.extract(py))?;
    let block = header(io, reader).await?;
    let frame = Python::attach(|py| {
        let ports = py.import("media_broker")?.getattr("DOWNLOAD_PORTS")?;
        broker_forward(block.bind(py).extract()?, &mode, allowed.bind(py), &ports)
            .map(Bound::unbind)
    })?;
    if mode == "S" {
        return io
            .wait(|py| {
                let now: f64 = py
                    .import("asyncio")?
                    .call_method0("get_running_loop")?
                    .call_method0("time")?
                    .extract()?;
                admission.call_method1(py, "reschedule", (now + 1800.,))?;
                py.import("media_broker")?
                    .call_method1("service_request", (frame, service, reader, writer))
            })
            .await
            .map(drop);
    }
    let (host, port, packet): (Value, u16, Value) = Python::attach(|py| {
        let parsed = frame.extract(py)?;
        broker.call_method1(py, "policy", (token,))?;
        Ok::<_, PyErr>(parsed)
    })?;
    let pair = if Python::attach(|py| proxy.is_truthy(py))? {
        // Прокси получает только проверенный IP. Повторного DNS у него быть не должно.
        let checked = io
            .wait(|py| {
                py.import("media_broker")?.call_method(
                    "addresses",
                    (host, port),
                    Some(&obj!(py, "public"=>true)),
                )
            })
            .await?;
        io.wait(|py| {
            py.import("media_broker")?
                .call_method1("via_proxy", (proxy, checked.bind(py).get_item(0)?, port))
        })
        .await?
    } else {
        io.wait(|py| {
            py.import("media_broker")?.call_method(
                "connect",
                (host, port),
                Some(&obj!(py, "public"=>allowed.is_none(py))),
            )
        })
        .await?
    };
    let (_, other) = upstream.insert(Python::attach(|py| pair.extract(py))?);
    if Python::attach(|py| packet.is_none(py)) {
        return write(io, writer, b"HTTP/1.1 200 Connection Established\r\n\r\n").await;
    }
    io.wait(|py| {
        other.call_method1(py, "write", (packet,))?;
        other.bind(py).call_method0("drain")
    })
    .await
    .map(drop)
}

#[pyfunction]
fn broker_admit_client(broker: Value, reader: Value, writer: Value) -> Task {
    Task::new(move |io| async move {
        let task = Python::attach(|py| -> PyResult<_> {
            let task = py.import("asyncio")?.call_method0("current_task")?;
            let clients = broker.bind(py).getattr("clients")?;
            if !broker_client(clients.cast()?, &task)? {
                writer.call_method0(py, "close")?;
                return Ok(None);
            }
            Ok(Some(task.unbind()))
        })?;
        let Some(task) = task else {
            return Ok(Python::attach(|py| py.None()));
        };
        let mut upstream = None;
        let result = async {
            super::listeners::timeout(&io, 30., |timer| {
                admit(&io, timer, &broker, &reader, &writer, &task, &mut upstream)
            })
            .await?;
            if let Some((remote, other)) = &upstream {
                super::listeners::timeout(&io, 1800., |_| {
                    io.wait(|py| {
                        py.import("media_broker")?
                            .call_method1("exchange", (&reader, &writer, remote, other))
                    })
                })
                .await?;
            }
            PyResult::Ok(())
        }
        .await;
        let result = async {
            if let Err(e) = result {
                let expected = Python::attach(|py| -> PyResult<_> {
                    let aio = py.import("asyncio")?;
                    Ok(e.is_instance_of::<PyOSError>(py) || e.is_instance_of::<PyValueError>(py) ||
                        e.is_instance(py, &aio.getattr("IncompleteReadError")?) ||
                        e.is_instance(py, &aio.getattr("LimitOverrunError")?))
                })?;
                if !expected { return Err(e); }
                if upstream.is_none() {
                    let bad = b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\nConnection: close\r\n\r\n";
                    if let Err(e) = write(&io, &writer, bad).await {
                        if !Python::attach(|py| e.is_instance_of::<PyOSError>(py)) {
                            return Err(e);
                        }
                    }
                }
            }
            Ok(())
        }.await;
        Python::attach(|py| {
            if let Some((_, other)) = upstream {
                other.call_method0(py, "close")?;
            }
            writer.call_method0(py, "close")?;
            let broker = broker.bind(py);
            broker_finish(
                broker.getattr("clients")?.cast()?,
                broker.getattr("tunnels")?.cast()?,
                task.bind(py),
            )?;
            result.map(|()| py.None())
        })
    })
}

#[pyfunction]
fn broker_lookup_host(host: Value, port: Value, public: bool) -> Task {
    Task::new(move |io| async move {
        let rows = io
            .wait(|py| {
                let app = py.import("media_broker")?;
                let event_loop = app.getattr("asyncio")?.call_method0("get_running_loop")?;
                let options = obj!(py, "type"=>app.getattr("socket")?.getattr("SOCK_STREAM")?);
                event_loop.call_method("getaddrinfo", (host, port), Some(&options))
            })
            .await?;
        Python::attach(|py| {
            let check = py.import("media_broker")?.getattr("public_ip")?;
            broker_ips(rows.bind(py), public, &check)?.into_py_any(py)
        })
    })
}

#[pyfunction]
fn broker_start_server(broker: Value) -> Task {
    Task::new(move |io| async move {
        let server = io
            .wait(|py| {
                let app = py.import("media_broker")?;
                let aio = app.getattr("asyncio")?;
                let instance = broker.bind(py);
                instance.setattr("loop", aio.call_method0("get_running_loop")?)?;
                let options =
                    obj!(py, "path"=>instance.getattr("socket")?, "limit"=>app.getattr("HEADERS")?);
                aio.call_method(
                    "start_unix_server",
                    (instance.getattr("accept")?,),
                    Some(&options),
                )
            })
            .await?;
        Python::attach(|py| {
            broker.bind(py).setattr("server", server)?;
            broker
                .bind(py)
                .getattr("socket")?
                .call_method1("chmod", (0o600,))?;
            Ok(py.None())
        })
    })
}

#[pyfunction]
fn broker_cancel_tunnels(tunnels: &Bound<'_, PyDict>, token: &Obj<'_>) -> PyResult<()> {
    for task in broker_tunnel_tasks(tunnels, token)? {
        task.call_method0("cancel")?;
    }
    Ok(())
}

#[pyfunction]
fn broker_shutdown(broker: Value) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            let app = broker.bind(py);
            app.getattr("server")?.call_method0("close")?;
            let clients = app.getattr("clients")?;
            for task in clients.call_method0("copy")?.try_iter()? {
                task?.call_method0("cancel")?;
            }
            let pending =
                pyo3::types::PyTuple::new(py, clients.try_iter()?.collect::<PyResult<Vec<_>>>()?)?;
            py.import("asyncio")?.call_method(
                "gather",
                pending,
                Some(&obj!(py, "return_exceptions"=>true)),
            )
        })
        .await?;
        io.wait(|py| {
            broker
                .bind(py)
                .getattr("server")?
                .call_method0("wait_closed")
        })
        .await?;
        Python::attach(|py| {
            broker.bind(py).getattr("socket")?.call_method(
                "unlink",
                (),
                Some(&obj!(py, "missing_ok"=>true)),
            )?;
            Ok(py.None())
        })
    })
}

async fn forward(
    io: &Io,
    reader: &Value,
    writer: &Value,
    path: Value,
    key: Value,
    upstream: &mut Option<Value>,
) -> PyResult<()> {
    let header = io
        .wait(|py| {
            py.import("asyncio")?.call_method1(
                "wait_for",
                (
                    reader
                        .bind(py)
                        .call_method1("readuntil", (pyo3::types::PyBytes::new(py, b"\r\n\r\n"),))?,
                    15,
                ),
            )
        })
        .await?;
    let packet = Python::attach(|py| {
        let compare = py.import("hmac")?.getattr("compare_digest")?;
        broker_outbound(
            header.bind(py).extract()?,
            &path.bind(py).getattr("name")?,
            key.bind(py),
            &compare,
        )
        .map(|packet| packet.map(|p| p.unbind()))
    })?;
    let Some(packet) = packet else {
        return Ok(());
    };
    let pair = io
        .wait(|py| {
            let socket = path
                .bind(py)
                .getattr("parent")?
                .call_method1("joinpath", ("egress.sock",))?;
            py.import("asyncio")?
                .call_method1("open_unix_connection", (socket,))
        })
        .await?;
    let (remote, other): (Value, Value) = Python::attach(|py| pair.extract(py))?;
    let other = upstream.insert(other);
    io.wait(|py| {
        other.call_method1(py, "write", (packet,))?;
        other.bind(py).call_method0("drain")
    })
    .await?;
    io.wait(|py| {
        py.import("media_broker")?
            .call_method1("exchange", (reader, writer, remote, &*other))
    })
    .await?;
    Ok(())
}

#[pyfunction]
fn accept_tunnel(
    py: Python<'_>,
    clients: Value,
    path: Value,
    key: Value,
    reader: Value,
    writer: Value,
) -> PyResult<Obj<'_>> {
    let task = worker_forward_client(clients, path, key, reader, writer);
    py.import("studio_native")?
        .call_method1("execute", (Py::new(py, task)?,))
}

#[pyfunction]
fn worker_proxy_socket(path: Value) -> Task {
    Task::new(move |io| async move {
        let (clients, key) = Python::attach(|py| -> PyResult<_> {
            let key = py.import("secrets")?.call_method1("token_urlsafe", (32,))?;
            Ok((PySet::empty(py)?.unbind(), key.unbind()))
        })?;
        let server = io
            .wait(|py| {
                let accept = py.import("functools")?.call_method1(
                    "partial",
                    (wrap_pyfunction!(accept_tunnel, py)?, &clients, path, &key),
                )?;
                py.import("asyncio")?
                    .call_method1("start_server", (accept, "127.0.0.1", 0))
            })
            .await?;
        Python::attach(|py| {
            server.bind(py).setattr("tunnels", clients)?;
            server.bind(py).setattr("service_key", key)?;
            Ok(server)
        })
    })
}

#[pyfunction]
fn worker_forward_client(
    clients: Value,
    path: Value,
    key: Value,
    reader: Value,
    writer: Value,
) -> Task {
    Task::new(move |io| async move {
        let task = Python::attach(|py| -> PyResult<_> {
            let task = py.import("asyncio")?.call_method0("current_task")?;
            clients.call_method1(py, "add", (&task,))?;
            Ok(task.unbind())
        })?;
        let mut upstream = None;
        let result = forward(&io, &reader, &writer, path, key, &mut upstream).await;
        Python::attach(|py| {
            clients.call_method1(py, "discard", (task,))?;
            if let Some(other) = upstream {
                other.call_method0(py, "close")?;
            }
            writer.call_method0(py, "close")?;
            match result {
                Err(e)
                    if e.is_instance_of::<PyOSError>(py)
                        || e.is_instance_of::<PyEOFError>(py)
                        || e.is_instance(
                            py,
                            &py.import("asyncio")?.getattr("LimitOverrunError")?,
                        ) =>
                {
                    Ok(py.None())
                }
                other => other.map(|()| py.None()),
            }
        })
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(broker_lookup_host, m)?)?;
    m.add_function(wrap_pyfunction!(broker_start_server, m)?)?;
    m.add_function(wrap_pyfunction!(broker_cancel_tunnels, m)?)?;
    m.add_function(wrap_pyfunction!(worker_proxy_socket, m)?)?;
    m.add_function(wrap_pyfunction!(broker_admit_client, m)?)?;
    m.add_function(wrap_pyfunction!(broker_shutdown, m)?)?;
    m.add_function(wrap_pyfunction!(broker_service_request, m)?)?;
    m.add_function(wrap_pyfunction!(worker_forward_client, m)?)
}
