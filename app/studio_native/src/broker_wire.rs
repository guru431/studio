//! Подготовка запросов медиаконтейнера, прокси и фоновых сервисов. Без ввода-вывода.
use crate::media_broker::{proxy_headers, service_headers, service_route};
use crate::media_retry::broker_target;
use base64::{Engine, engine::general_purpose::STANDARD};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PySet, PyString};
use std::net::IpAddr;

type Value<'py> = Bound<'py, PyAny>;
type Packet<'py> = (String, u16, bool, Option<Value<'py>>, u64, bool, Vec<u8>);
type Socks = (Vec<u8>, Option<Vec<u8>>, Option<Vec<u8>>);

#[pyfunction]
pub(super) fn worker_credential(header: &[u8]) -> Option<&[u8]> {
    let white = |b: &u8| b.is_ascii_whitespace() || *b == 11;
    let mut start = 0;
    let mut lines = memchr::memmem::find_iter(header, b"\r\n")
        .chain([header.len()])
        .map(|end| {
            let line = &header[start..end];
            start = end + 2;
            line
        });
    let mut words = lines.next()?.split(white).filter(|s| !s.is_empty());
    words.next()?;
    if !words.next()?.starts_with(b"/studio-") || words.next().is_none() || words.next().is_some() {
        return None;
    }
    let mut found = None;
    for line in lines {
        let mut parts = line.splitn(2, |b| *b == b':');
        if !parts.next()?.eq_ignore_ascii_case(b"authorization") {
            continue;
        }
        if found.is_some() {
            return Some(b"");
        }
        let mut value = parts.next().unwrap_or_default();
        while value.first().is_some_and(white) {
            value = &value[1..];
        }
        while value.last().is_some_and(white) {
            value = &value[..value.len() - 1];
        }
        found = Some(value);
    }
    Some(found.unwrap_or_default())
}

fn ascii(py: Python<'_>, s: String) -> PyResult<Vec<u8>> {
    if s.is_ascii() {
        return Ok(s.into_bytes());
    }
    PyString::new(py, &s)
        .call_method1("encode", ("ascii",))?
        .extract()
}

#[pyfunction]
pub(super) fn service_packet<'py>(
    raw: Vec<Bound<'py, PyBytes>>,
    service: &Bound<'py, PyDict>,
) -> PyResult<Packet<'py>> {
    let py = service.py();
    let line = raw
        .first()
        .ok_or_else(|| PyValueError::new_err("request"))?
        .call_method1("decode", ("ascii",))?;
    let words = line.call_method0("split")?;
    if words.len()? != 3 {
        return Err(PyValueError::new_err("request"));
    }
    let method = words.get_item(0)?;
    let parsed = py
        .import("urllib.parse")?
        .call_method1("urlsplit", (words.get_item(1)?,))?;
    let (kind, path, destination) = service_route(
        method.extract()?,
        &parsed,
        words.get_item(2)?.extract()?,
        service,
    )?;
    let (base, host, port) = broker_target(py, &destination, None)?;
    let token = service
        .get_item(format!("{kind}_key"))?
        .and_then(|v| v.extract::<String>().ok())
        .filter(|s| !s.is_empty() && s.bytes().all(|b| b.is_ascii_graphic()))
        .ok_or_else(|| PyValueError::new_err("service credential"))?;
    let pin = if kind == "asr" {
        service.get_item("asr_pin")?
    } else {
        None
    };
    let tls = base.getattr("scheme")?.eq("https")?;
    if let Some(value) = &pin {
        if value.is_truthy()?
            && (!tls
                || !value
                    .extract::<&str>()?
                    .strip_prefix("sha256//")
                    .and_then(|v| v.strip_suffix('='))
                    .is_some_and(|s| {
                        s.len() == 43
                            && s.bytes()
                                .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'+' | b'/'))
                    }))
        {
            return Err(PyValueError::new_err("service pin"));
        }
    }
    let (headers, length, expect) = service_headers(raw)?;
    let query = parsed.getattr("query")?;
    let sep = if query.is_truthy()? { "?" } else { "" };
    let base_path = base.getattr("path")?;
    let prefix = base_path.extract::<&str>()?.trim_end_matches('/');
    let netloc = base.getattr("netloc")?;
    let mut head = ascii(
        py,
        format!(
            "{method} {prefix}{path}{sep}{query} HTTP/1.1\r\nHost: {netloc}\r\nAuthorization: Bearer {token}\r\nConnection: close\r\n"
        ),
    )?;
    head.extend(headers);
    head.extend_from_slice(b"\r\n");
    Ok((host, port, tls, pin, length, expect, head))
}

#[pyfunction]
pub(super) fn proxy_packet<'py>(
    method: &str,
    destination: &str,
    http: &str,
    raw: Vec<Bound<'py, PyBytes>>,
    allowed: &Value<'py>,
    ports: &Value<'py>,
) -> PyResult<(String, u16, Option<Vec<u8>>)> {
    if method.is_empty()
        || !method.bytes().all(|c| c.is_ascii_alphabetic())
        || !matches!(http, "HTTP/1.0" | "HTTP/1.1")
    {
        return Err(PyValueError::new_err("request"));
    }
    let py = allowed.py();
    let tunnel = method == "CONNECT";
    let (parts, host, port) = broker_target(py, destination, tunnel.then_some("https"))?;
    let path = parts.getattr("path")?;
    let query = parts.getattr("query")?;
    if tunnel && (path.is_truthy()? || query.is_truthy()?) {
        return Err(PyValueError::new_err("tunnel"));
    }
    if !tunnel && !parts.getattr("scheme")?.eq("http")? {
        return Err(PyValueError::new_err("proxy scheme"));
    }
    if allowed.is_none() {
        if !ports.contains(port)? {
            return Err(PyValueError::new_err("download port"));
        }
    } else if !allowed.contains((&host, port))? {
        return Err(PyValueError::new_err("service"));
    }
    if tunnel {
        return Ok((host, port, None));
    }
    let path = if path.is_truthy()? {
        path.extract::<&str>()?
    } else {
        "/"
    };
    let sep = if query.is_truthy()? { "?" } else { "" };
    let netloc = parts.getattr("netloc")?;
    let mut head = ascii(
        py,
        format!("{method} {path}{sep}{query} {http}\r\nHost: {netloc}\r\nConnection: close\r\n"),
    )?;
    head.extend(proxy_headers(raw));
    Ok((host, port, Some(head)))
}

fn credentials(parts: &Value<'_>) -> PyResult<Option<(String, String)>> {
    let username = parts.getattr("username")?;
    if username.is_none() {
        return Ok(None);
    }
    let unquote = parts.py().import("urllib.parse")?.getattr("unquote")?;
    let password = parts.getattr("password")?;
    let password = if password.is_none() {
        String::new()
    } else {
        unquote.call1((password,))?.extract()?
    };
    Ok(Some((unquote.call1((username,))?.extract()?, password)))
}

#[pyfunction]
pub(super) fn proxy_connect(parts: &Value<'_>, host: &str, port: u16) -> PyResult<Vec<u8>> {
    let address = if host.contains(':') {
        format!("[{host}]:{port}")
    } else {
        format!("{host}:{port}")
    };
    let mut head = format!("CONNECT {address} HTTP/1.1\r\nHost: {address}\r\n");
    if let Some((user, password)) = credentials(parts)? {
        let pair = STANDARD.encode(format!("{user}:{password}"));
        head.push_str(&format!("Proxy-Authorization: Basic {pair}\r\n"));
    }
    head.push_str("\r\n");
    Ok(head.into_bytes())
}

#[pyfunction]
pub(super) fn socks_packets(proxy: &Value<'_>, host: &str, port: u16) -> PyResult<Socks> {
    let ip = host.parse::<IpAddr>().map_err(|_| {
        PyValueError::new_err(format!(
            "'{host}' does not appear to be an IPv4 or IPv6 address"
        ))
    })?;
    let login = credentials(proxy)?;
    let port = port.to_be_bytes();
    if proxy
        .getattr("scheme")?
        .extract::<&str>()?
        .starts_with("socks4")
    {
        let username = login.unwrap_or_default().0;
        let IpAddr::V4(ip) = ip else {
            return Err(PyValueError::new_err("SOCKS4 destination"));
        };
        if username.contains('\0') {
            return Err(PyValueError::new_err("SOCKS4 destination"));
        }
        let mut packet = vec![4, 1];
        packet.extend(port);
        packet.extend(ip.octets());
        packet.extend(username.as_bytes());
        packet.push(0);
        return Ok((packet, None, None));
    }
    let auth = if let Some((username, password)) = login {
        let mut auth = vec![1];
        for field in [username, password] {
            auth.push(
                u8::try_from(field.len())
                    .map_err(|_| PyValueError::new_err("bytes must be in range(0, 256)"))?,
            );
            auth.extend(field.as_bytes());
        }
        Some(auth)
    } else {
        None
    };
    let mut packet = vec![5, 1, 0, if ip.is_ipv4() { 1 } else { 4 }];
    match ip {
        IpAddr::V4(ip) => packet.extend(ip.octets()),
        IpAddr::V6(ip) => packet.extend(ip.octets()),
    }
    packet.extend(port);
    Ok((
        vec![5, 1, if auth.is_some() { 2 } else { 0 }],
        auth,
        Some(packet),
    ))
}

#[pyfunction]
pub(super) fn socks_reply(data: &[u8]) -> PyResult<Option<usize>> {
    match data {
        [5, 0, _, 1] => Ok(Some(4)),
        [5, 0, _, 3] => Ok(None),
        [5, 0, _, 4] => Ok(Some(16)),
        [5, 0, _, _] => Err(PyValueError::new_err("SOCKS5 address")),
        _ => Err(PyValueError::new_err("SOCKS5 connection")),
    }
}

#[pyfunction]
pub(super) fn broker_ips<'py>(
    result: &Value<'py>,
    public: bool,
    public_ip: &Value<'py>,
) -> PyResult<Vec<Value<'py>>> {
    let seen = PySet::empty(result.py())?;
    let mut ips = Vec::new();
    for record in result.try_iter()? {
        let ip = record?.get_item(4)?.get_item(0)?;
        if !seen.contains(&ip)? {
            seen.add(&ip)?;
            ips.push(ip);
        }
    }
    if ips.is_empty() {
        return Err(PyValueError::new_err("address"));
    }
    if public {
        for ip in &ips {
            if !public_ip.call1((ip,))?.is_truthy()? {
                return Err(PyValueError::new_err("address"));
            }
        }
    }
    Ok(ips)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(worker_credential, m)?)?;
    m.add_function(wrap_pyfunction!(service_packet, m)?)?;
    m.add_function(wrap_pyfunction!(proxy_packet, m)?)?;
    m.add_function(wrap_pyfunction!(proxy_connect, m)?)?;
    m.add_function(wrap_pyfunction!(socks_packets, m)?)?;
    m.add_function(wrap_pyfunction!(socks_reply, m)?)?;
    m.add_function(wrap_pyfunction!(broker_ips, m)?)?;
    Ok(())
}
