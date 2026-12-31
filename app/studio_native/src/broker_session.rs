//! Сеансы посредника, контроль объёма тела и выбор проверенной сборки загрузчика.
use crate::broker_policy::{
    Handshake, ProxyStep, broker_admission, broker_worker_packet, socks_steps,
};
use crate::broker_wire::{proxy_packet, socks_packets, socks_reply, worker_credential};
use crate::media_broker::broker_request;
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::{PyOSError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PySet};
use pyo3::types::{PyDict, PyList};

type Value<'py> = Bound<'py, PyAny>;
type List<'py> = Bound<'py, PyList>;
type Dict<'py> = Bound<'py, PyDict>;

type Bytes<'py> = Bound<'py, PyBytes>;

#[pyclass]
pub(super) struct BrokerBody {
    remaining: u64,
}

#[pymethods]
impl BrokerBody {
    #[new]
    pub(super) fn new(length: u64) -> Self {
        Self { remaining: length }
    }

    fn __iter__(slf: PyRef<'_, Self>) -> PyRef<'_, Self> {
        slf
    }

    pub(super) fn __next__(&mut self) -> Option<u64> {
        let size = self.remaining.min(65536);
        self.remaining -= size;
        (size != 0).then_some(size)
    }
}

#[pyfunction]
pub(super) fn broker_client(clients: &Bound<'_, PySet>, task: &Value<'_>) -> PyResult<bool> {
    // Ещё четыре места для коротких запросов A и C при 48 активных туннелях.
    if clients.len() >= 52 {
        return Ok(false);
    }
    clients.add(task)?;
    Ok(true)
}

#[pyfunction]
pub(super) fn broker_open<'py>(
    identity: &Bytes<'py>,
    allowed: &Value<'py>,
    policy: &Value<'py>,
    task: &Value<'py>,
    tunnels: &Dict<'py>,
) -> PyResult<Handshake<'py>> {
    let result = broker_admission(identity, allowed, policy, tunnels.len())?;
    if result.1.is_none() {
        tunnels.set_item(task, &result.0)?;
    }
    Ok(result)
}

#[pyfunction]
pub(super) fn broker_finish(
    clients: &Bound<'_, PySet>,
    tunnels: &Dict<'_>,
    task: &Value<'_>,
) -> PyResult<()> {
    clients.discard(task)?;
    tunnels.call_method1("pop", (task, tunnels.py().None()))?;
    Ok(())
}

#[pyfunction]
pub(super) fn broker_forward<'py>(
    header: &[u8],
    mode: &str,
    allowed: &Value<'py>,
    ports: &Value<'py>,
) -> PyResult<Value<'py>> {
    let py = allowed.py();
    let mut raw = Vec::new();
    let mut start = 0;
    for end in memchr::memmem::find_iter(header, b"\r\n") {
        raw.push(PyBytes::new(py, &header[start..end]));
        start = end + 2;
    }
    raw.push(PyBytes::new(py, &header[start..]));
    let (method, destination, http) = broker_request(raw.clone())?;
    if mode == "S" {
        return Ok(PyList::new(py, raw)?.into_any());
    }
    proxy_packet(&method, &destination, &http, raw, allowed, ports)?.into_bound_py_any(py)
}

#[pyfunction]
pub(super) fn broker_outbound<'py>(
    header: &[u8],
    name: &Value<'py>,
    key: &Value<'py>,
    compare: &Value<'py>,
) -> PyResult<Option<Bytes<'py>>> {
    let py = name.py();
    let mode = if let Some(credential) = worker_credential(header) {
        let expected = PyBytes::new(py, b"Bearer ").add(key.call_method1("encode", ("ascii",))?)?;
        if !compare
            .call1((PyBytes::new(py, credential), expected))?
            .is_truthy()?
        {
            return Ok(None);
        }
        b"S"
    } else {
        b"P"
    };
    Ok(Some(broker_worker_packet(mode, name, header)?))
}

#[pyfunction]
fn broker_socks<'py>(
    proxy: &Value<'py>,
    host: &str,
    port: u16,
) -> PyResult<(List<'py>, Value<'py>)> {
    let py = proxy.py();
    let (first, auth, connect) = socks_packets(proxy, host, port)?;
    let steps = PyList::new(py, socks_steps(first, auth, connect.is_some()))?;
    Ok((steps, connect.into_bound_py_any(py)?))
}

enum ProxyReply {
    Start,
    Prefix(usize, Vec<u8>, &'static str),
    Address,
    NameLength,
    Tail(usize),
}

type ProxyExchange = (Option<Vec<u8>>, usize);

#[pyclass(module = "studio_native._core")]
pub(super) struct BrokerSocks {
    steps: std::vec::IntoIter<ProxyStep>,
    connect: Option<Vec<u8>>,
    reply: ProxyReply,
}

#[pymethods]
impl BrokerSocks {
    #[new]
    pub(super) fn new(proxy: &Value<'_>, host: &str, port: u16) -> PyResult<Self> {
        let (first, auth, connect) = socks_packets(proxy, host, port)?;
        Ok(Self {
            steps: socks_steps(first, auth, connect.is_some()).into_iter(),
            connect,
            reply: ProxyReply::Start,
        })
    }

    pub(super) fn advance(&mut self, data: &[u8]) -> PyResult<Option<ProxyExchange>> {
        let bad = || PyValueError::new_err("SOCKS reply");
        match &self.reply {
            ProxyReply::Start if !data.is_empty() => return Err(bad()),
            ProxyReply::Prefix(size, prefix, error)
                if *size != data.len() || !data.starts_with(prefix) =>
            {
                return Err(PyValueError::new_err(*error));
            }
            ProxyReply::Address | ProxyReply::NameLength => {
                let address = match self.reply {
                    ProxyReply::Address => socks_reply(data)?,
                    _ if data.len() == 1 => Some(usize::from(data[0])),
                    _ => return Err(bad()),
                };
                // Единственный байт длины предшествует доменному адресу. В конце всегда два байта порта.
                let (stage, count) = match address {
                    Some(n) => (ProxyReply::Tail(n + 2), n + 2),
                    None => (ProxyReply::NameLength, 1),
                };
                self.reply = stage;
                return Ok(Some((None, count)));
            }
            ProxyReply::Tail(n) if *n != data.len() => return Err(bad()),
            _ => {}
        }
        if let Some((packet, size, prefix, error)) = self.steps.next() {
            self.reply = ProxyReply::Prefix(size, prefix, error);
            return Ok(Some((Some(packet), size)));
        }
        if let Some(connect) = self.connect.take() {
            self.reply = ProxyReply::Address;
            return Ok(Some((Some(connect), 4)));
        }
        Ok(None)
    }
}

#[pyclass]
struct ApprovedTool {
    next_check: f64,
    selected: Option<Py<PyAny>>,
}

#[pymethods]
impl ApprovedTool {
    #[new]
    fn new() -> Self {
        Self {
            next_check: 0.,
            selected: None,
        }
    }

    fn select<'py>(
        &mut self,
        default: Value<'py>,
        refresh: bool,
        now: f64,
        lifetime: f64,
        verify: &Value<'py>,
        directory: &Value<'py>,
    ) -> PyResult<Value<'py>> {
        let py = default.py();
        if refresh || now >= self.next_check {
            self.selected = match verify.call1((directory,)) {
                Ok(value) if value.is_truthy()? => Some(value.unbind()),
                Ok(_) => None,
                Err(error)
                    if error.is_instance_of::<PyOSError>(py)
                        || error.is_instance_of::<PyValueError>(py) =>
                {
                    None
                }
                Err(error) => return Err(error),
            };
            self.next_check = now + lifetime;
        }
        Ok(self
            .selected
            .as_ref()
            .map(|s| s.bind(py).clone())
            .unwrap_or(default))
    }
}

#[pyfunction(signature=(uid,action,value=None))]
pub(super) fn media_cookie_query<'py>(
    uid: &Value<'py>,
    action: &str,
    value: Option<&Value<'py>>,
) -> PyResult<(&'static str, Value<'py>)> {
    let key = format!("youtube_cookies:{uid}");
    let sql = match action {
        "save" => {
            return Ok((
                "INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value).into_bound_py_any(uid.py())?,
            ));
        }
        "remove" => "DELETE FROM settings WHERE key=?",
        "read" => "SELECT value FROM settings WHERE key=?",
        _ => return Err(PyValueError::new_err("cookie action")),
    };
    Ok((sql, (key,).into_bound_py_any(uid.py())?))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<BrokerSocks>()?;
    m.add_function(wrap_pyfunction!(broker_client, m)?)?;
    m.add_function(wrap_pyfunction!(broker_open, m)?)?;
    m.add_function(wrap_pyfunction!(broker_finish, m)?)?;
    m.add_function(wrap_pyfunction!(broker_forward, m)?)?;
    m.add_function(wrap_pyfunction!(broker_outbound, m)?)?;
    m.add_function(wrap_pyfunction!(broker_socks, m)?)?;
    m.add_function(wrap_pyfunction!(media_cookie_query, m)?)?;
    m.add_class::<BrokerBody>()?;
    m.add_class::<ApprovedTool>()?;
    Ok(())
}
