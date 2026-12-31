//! Установка соединений с прямой проверкой адресов, CONNECT и SOCKS.
use crate::{
    async_task::{Io, Task, Value},
    broker_policy::broker_http_ok,
    broker_session::BrokerSocks,
    broker_wire::proxy_connect,
    media_retry::broker_endpoint,
};
use pyo3::exceptions::{PyOSError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict};

pub(super) async fn write(io: &Io, writer: &Value, bytes: &[u8]) -> PyResult<()> {
    io.wait(|py| {
        writer.call_method1(py, "write", (PyBytes::new(py, bytes),))?;
        writer.bind(py).call_method0("drain")
    })
    .await?;
    Ok(())
}

pub(super) async fn header(io: &Io, reader: &Value) -> PyResult<Value> {
    io.wait(|py| {
        reader
            .bind(py)
            .call_method1("readuntil", (PyBytes::new(py, b"\r\n\r\n"),))
    })
    .await
}

async fn addresses(io: &Io, host: &Value, port: u16, public: bool) -> PyResult<Vec<Value>> {
    let checked = io
        .wait(|py| {
            py.import("media_broker")?.call_method(
                "addresses",
                (host, port),
                Some(&obj!(py, "public"=>public)),
            )
        })
        .await?;
    Python::attach(|py| checked.extract(py))
}

#[pyfunction]
fn broker_connect(host: Value, port: u16, public: bool, tls: Value) -> Task {
    Task::new(move |io| async move {
        for address in addresses(&io, &host, port, public).await? {
            let result = io
                .wait(|py| {
                    let aio = py.import("asyncio")?;
                    let ssl = py.import("ssl")?;
                    let (context, name) = if tls.is_truthy(py)? {
                        let ctx = if tls.bind(py).is_instance(&ssl.getattr("SSLContext")?)? {
                            tls.clone_ref(py)
                        } else {
                            ssl.call_method0("create_default_context")?.unbind()
                        };
                        (ctx, host.clone_ref(py))
                    } else {
                        (py.None(), py.None())
                    };
                    let connection = aio.call_method(
                        "open_connection",
                        (address, port),
                        Some(&obj!(py, "ssl"=>context, "server_hostname"=>name)),
                    )?;
                    aio.call_method1("wait_for", (connection, 5))
                })
                .await;
            if !matches!(&result, Err(e) if Python::attach(|py| e.is_instance_of::<PyOSError>(py)))
            {
                return result;
            }
        }
        Err(PyOSError::new_err("connect"))
    })
}

#[pyfunction]
fn broker_connect_proxy(proxy: Value, parts: Value, port: u16) -> Task {
    Task::new(move |io| async move {
        let (host, tls, public, relay) = Python::attach(|py| -> PyResult<_> {
            let tls = parts.bind(py).getattr("scheme")?.eq("https")?;
            let public = !proxy.getattr(py, "configured")?.is_truthy(py)?;
            let address = proxy.getattr(py, "relay")?;
            let relay = if address.is_truthy(py)? {
                Some(
                    py.import("media_broker")?
                        .call_method("Proxy", (address,), Some(&obj!(py, "configured"=>true)))?
                        .unbind(),
                )
            } else {
                None
            };
            Ok((parts.getattr(py, "hostname")?, tls, public, relay))
        })?;
        let Some(relay) = relay else {
            return io
                .wait(|py| {
                    py.import("media_broker")?.call_method(
                        "connect",
                        (host, port),
                        Some(&obj!(py, "public"=>public, "tls"=>tls)),
                    )
                })
                .await;
        };
        // Реле получает проверенный IP. Для TLS остаётся исходное имя прокси.
        for address in addresses(&io, &host, port, public).await? {
            let pair = match io
                .wait(|py| {
                    py.import("media_broker")?
                        .call_method1("via_proxy", (&relay, address, port))
                })
                .await
            {
                Err(e)
                    if Python::attach(|py| {
                        e.is_instance_of::<PyOSError>(py) || e.is_instance_of::<PyValueError>(py)
                    }) =>
                {
                    continue;
                }
                other => other?,
            };
            if tls {
                let writer = Python::attach(|py| pair.bind(py).get_item(1).map(Bound::unbind))?;
                let handshake = io
                    .wait(|py| {
                        let context = py.import("ssl")?.call_method0("create_default_context")?;
                        writer.bind(py).call_method(
                            "start_tls",
                            (context,),
                            Some(&obj!(py, "server_hostname"=>&host, "ssl_handshake_timeout"=>5)),
                        )
                    })
                    .await;
                if let Err(e) = handshake {
                    Python::attach(|py| writer.call_method0(py, "close"))?;
                    if Python::attach(|py| e.is_instance_of::<PyOSError>(py)) {
                        continue;
                    }
                    return Err(e);
                }
            }
            return Ok(pair);
        }
        Err(PyOSError::new_err("connect"))
    })
}

#[pyfunction]
fn broker_via_proxy(proxy: Value, host: String, port: u16) -> Task {
    Task::new(move |io| async move {
        let (parts, endpoint) = Python::attach(|py| {
            broker_endpoint(py, proxy.bind(py).getattr("url")?.extract()?)
                .map(|(parts, port)| (parts.unbind(), port))
        })?;
        let pair = io
            .wait(|py| {
                py.import("media_broker")?
                    .call_method1("connect_proxy", (proxy, &parts, endpoint))
            })
            .await?;
        let (reader, writer): (Value, Value) = Python::attach(|py| pair.extract(py))?;
        let result = async {
            let http = Python::attach(|py| -> PyResult<_> {
                let scheme = parts.bind(py).getattr("scheme")?;
                Ok(scheme.eq("http")? || scheme.eq("https")?)
            })?;
            if http {
                let packet = Python::attach(|py| proxy_connect(parts.bind(py), &host, port))?;
                write(&io, &writer, &packet).await?;
                let response = header(&io, &reader).await?;
                if !Python::attach(|py| -> PyResult<_> {
                    Ok(broker_http_ok(response.bind(py).extract()?))
                })? {
                    return Err(PyValueError::new_err("upstream proxy"));
                }
            } else {
                io.wait(|py| {
                    py.import("media_broker")?
                        .call_method1("socks_proxy", (reader, &writer, parts, host, port))
                })
                .await?;
            }
            Ok(pair)
        }
        .await;
        if result.is_err() {
            Python::attach(|py| writer.call_method0(py, "close"))?;
        }
        result
    })
}

#[pyfunction]
fn broker_socks_proxy(reader: Value, writer: Value, proxy: Value, host: String, port: u16) -> Task {
    Task::new(move |io| async move {
        let mut tunnel = Python::attach(|py| BrokerSocks::new(proxy.bind(py), &host, port))?;
        let mut step = tunnel.advance(&[])?;
        while let Some((packet, size)) = step {
            if let Some(packet) = packet {
                write(&io, &writer, &packet).await?;
            }
            let reply = io
                .wait(|py| reader.bind(py).call_method1("readexactly", (size,)))
                .await?;
            step = Python::attach(|py| tunnel.advance(reply.bind(py).extract()?))?;
        }
        Ok(Python::attach(|py| py.None()))
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(broker_connect, m)?)?;
    m.add_function(wrap_pyfunction!(broker_connect_proxy, m)?)?;
    m.add_function(wrap_pyfunction!(broker_via_proxy, m)?)?;
    m.add_function(wrap_pyfunction!(broker_socks_proxy, m)?)
}
