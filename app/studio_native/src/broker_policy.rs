//! Выбор разрешённых адресов и служебные пакеты медиапосредника.
use crate::agent_json::json_encode;
use crate::downloads::job_metadata;
use crate::media_broker::proxy_address;
use crate::media_retry::{broker_counts, broker_services, broker_target};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PySet};
use pyo3::types::{PyDict, PyList};
type Value<'py> = Bound<'py, PyAny>;
type List<'py> = Bound<'py, PyList>;
type Dict<'py> = Bound<'py, PyDict>;

#[pyfunction]
pub(super) fn media_cache_policy<'py>(
    cache: &Dict<'py>,
    path: &Value<'py>,
    job: &Value<'py>,
) -> PyResult<Dict<'py>> {
    if !job.is_truthy()? {
        return Ok(PyDict::new(cache.py()));
    }
    let metadata = job_metadata(job.cast::<PyDict>()?)?;
    if cache.len() >= 256 && !cache.contains(path)? {
        let first = cache.keys().get_item(0)?;
        cache.del_item(first)?;
    }
    cache.set_item(path, &metadata)?;
    Ok(metadata)
}

fn setting<'py>(env: &Value<'py>, name: &str) -> PyResult<Value<'py>> {
    env.call_method1("get", (format!("STUDIO_MEDIA_{name}"), ""))?
        .call_method0("strip")
}

#[pyfunction]
fn broker_settings<'py>(environment: &Value<'py>) -> PyResult<Dict<'py>> {
    let out = PyDict::new(environment.py());
    for (field, key) in [
        ("remote", "TRANSCODE_URL"),
        ("remote_key", "TRANSCODE_KEY"),
        ("asr", "ASR_URL"),
        ("asr_key", "ASR_KEY"),
        ("asr_pin", "ASR_PIN"),
    ] {
        out.set_item(field, setting(environment, key)?)?;
    }
    Ok(out)
}

#[pyfunction]
pub(super) fn broker_service_policy<'py>(
    job: &Dict<'py>,
    settings: &Value<'py>,
) -> PyResult<(Bound<'py, PySet>, &'static str, Dict<'py>)> {
    let (endpoints, service) = broker_services(job, settings)?;
    let allowed = PySet::empty(job.py())?;
    for url in endpoints {
        if url.is_truthy()? {
            let (_, host, port) = broker_target(job.py(), url.extract()?, None)?;
            allowed.add((host, port))?;
        }
    }
    Ok((allowed, "", service))
}

#[pyfunction]
pub(super) fn broker_proxy_config<'py>(
    row: &Value<'py>,
    environment: &Value<'py>,
    unseal: &Value<'py>,
    proxy: &Value<'py>,
) -> PyResult<Option<Value<'py>>> {
    let relay = setting(environment, "DOWNLOAD_PROXY_RELAY")?;
    // Только адрес из среды сервера может находиться в локальной сети.
    if !row.is_none() {
        let url = unseal.call1((row.get_item("value")?,))?;
        return if url.is_truthy()? {
            proxy.call1((url, false, relay)).map(Some)
        } else {
            Ok(None)
        };
    }
    let url = setting(environment, "DOWNLOAD_PROXY")?;
    if proxy_address(environment.py(), url.extract()?)?.is_none() {
        return Ok(None);
    }
    proxy.call1((url, true, relay)).map(Some)
}

pub(super) type Handshake<'py> = (Value<'py>, Option<Bound<'py, PyBytes>>, Option<Value<'py>>);

#[pyfunction]
pub(super) fn broker_admission<'py>(
    identity: &Bound<'py, PyBytes>,
    allowed: &Value<'py>,
    policy: &Value<'py>,
    count: usize,
) -> PyResult<Handshake<'py>> {
    let py = identity.py();
    let name = identity.call_method1("decode", ("ascii",))?;
    let mode = name.get_item(0)?;
    let token = name.get_item(pyo3::types::PySlice::new(py, 1, isize::MAX, 1))?;
    // Управляющие запросы не занимают место в очереди туннелей.
    if mode.eq("A")? && !allowed.is_none() {
        let owner = allowed.call1((&token,))?.is_truthy()?;
        return Ok((
            token,
            Some(PyBytes::new(py, if owner { b"1" } else { b"0" })),
            None,
        ));
    }
    let (hosts, proxy, service): (Value, Value, Value) = policy.call1((&token,))?.extract()?;
    match mode.extract::<&str>()? {
        "C" => {
            let counts = broker_counts(service.cast::<PyDict>()?)?;
            let text = json_encode(&counts, true, true, false, None, None)?;
            let response = PyBytes::new(py, text.extract::<&str>()?.as_bytes());
            return Ok((token, Some(response), None));
        }
        "P" | "S" => {}
        _ => return Err(PyValueError::new_err("mode")),
    }
    if count >= 48 {
        let busy = PyBytes::new(
            py,
            b"HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\nConnection: close\r\n\r\n",
        );
        return Ok((token, Some(busy), None));
    }
    Ok((
        token,
        None,
        Some((mode, hosts, proxy, service).into_pyobject(py)?.into_any()),
    ))
}

#[pyfunction]
pub(super) fn broker_worker_packet<'py>(
    mode: &[u8],
    name: &Value<'py>,
    data: &[u8],
) -> PyResult<Bound<'py, PyBytes>> {
    let ascii = name.call_method1("encode", ("ascii",))?;
    let id = ascii.extract::<&[u8]>()?;
    PyBytes::new_with(name.py(), mode.len() + id.len() + data.len(), |out| {
        let (head, rest) = out.split_at_mut(mode.len());
        let (token, body) = rest.split_at_mut(id.len());
        head.copy_from_slice(mode);
        token.copy_from_slice(id);
        body.copy_from_slice(data);
        Ok(())
    })
}

pub(super) type ProxyStep = (Vec<u8>, usize, Vec<u8>, &'static str);

pub(super) fn socks_steps(first: Vec<u8>, auth: Option<Vec<u8>>, connect: bool) -> Vec<ProxyStep> {
    if !connect {
        return vec![(first, 8, vec![0, 0x5a], "SOCKS4 proxy")];
    }
    let mut reply = vec![5];
    reply.extend(first.last());
    let mut steps = vec![(first, 2, reply, "SOCKS5 proxy")];
    if let Some(auth) = auth {
        steps.push((auth, 2, vec![1, 0], "SOCKS5 credentials"));
    }
    steps
}

#[pyfunction]
pub(super) fn broker_proxy_steps<'py>(
    first: &Bound<'py, PyBytes>,
    auth: &Value<'py>,
    connect: &Value<'py>,
) -> PyResult<List<'py>> {
    let steps = socks_steps(
        first.as_bytes().to_vec(),
        auth.extract()?,
        !connect.is_none(),
    );
    PyList::new(first.py(), steps)
}

#[pyfunction]
pub(super) fn broker_http_ok(reply: &[u8]) -> bool {
    reply.starts_with(b"HTTP/1.1 200 ") || reply.starts_with(b"HTTP/1.0 200 ")
}

#[pyfunction]
pub(super) fn broker_tunnel_tasks<'py>(
    tunnels: &Dict<'py>,
    token: &Value<'py>,
) -> PyResult<List<'py>> {
    let tasks = PyList::empty(tunnels.py());
    for (task, job) in tunnels {
        if job.eq(token)? {
            tasks.append(task)?;
        }
    }
    Ok(tasks)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(media_cache_policy, m)?)?;
    m.add_function(wrap_pyfunction!(broker_settings, m)?)?;
    m.add_function(wrap_pyfunction!(broker_service_policy, m)?)?;
    m.add_function(wrap_pyfunction!(broker_proxy_config, m)?)?;
    m.add_function(wrap_pyfunction!(broker_admission, m)?)?;
    m.add_function(wrap_pyfunction!(broker_worker_packet, m)?)?;
    m.add_function(wrap_pyfunction!(broker_proxy_steps, m)?)?;
    m.add_function(wrap_pyfunction!(broker_http_ok, m)?)?;
    m.add_function(wrap_pyfunction!(broker_tunnel_tasks, m)?)?;
    Ok(())
}
