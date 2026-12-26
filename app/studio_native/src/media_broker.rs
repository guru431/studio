//! Разбор запросов медиаконтейнера до передачи на выбранный сервер.
use crate::text::{lines, space};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict};
use regex::Regex;
use std::collections::HashSet;
use std::sync::LazyLock;

fn split<'py>(py: Python<'py>, value: &str, proxy: bool) -> PyResult<Bound<'py, PyAny>> {
    let (limit, reason) = if proxy {
        (1100, "proxy")
    } else {
        (4096, "URL")
    };
    if value.is_empty()
        || value.chars().count() > limit
        || value
            .chars()
            .any(|c| space(c) || c < '!' || c == '\\' || (proxy && c == '\x7f'))
    {
        return Err(PyValueError::new_err(reason));
    }
    py.import("urllib.parse")?
        .call_method1("urlsplit", (value,))
}

#[pyfunction]
pub fn download_url<'py>(py: Python<'py>, value: &str) -> PyResult<Bound<'py, PyAny>> {
    let parts = split(py, value, false)?;
    if !matches!(parts.getattr("scheme")?.extract()?, "http" | "https")
        || !parts.getattr("hostname")?.is_truthy()?
        || !parts.getattr("username")?.is_none()
    {
        return Err(PyValueError::new_err("HTTP(S) URL"));
    }
    parts.getattr("port")?;
    Ok(parts)
}

#[pyfunction]
pub fn download_proxy<'py>(py: Python<'py>, value: &str) -> PyResult<Bound<'py, PyAny>> {
    let parts = split(py, value, true)?;
    let hostname = parts.getattr("hostname")?;
    if !matches!(
        parts.getattr("scheme")?.extract()?,
        "http" | "https" | "socks4" | "socks4a" | "socks5" | "socks5h"
    ) || !hostname.is_truthy()?
        || parts.getattr("path")?.is_truthy()?
        || parts.getattr("query")?.is_truthy()?
        || parts.getattr("fragment")?.is_truthy()?
        || parts.getattr("port")?.eq(0)?
        || hostname.extract::<&str>()?.contains(['%', '@'])
    {
        return Err(PyValueError::new_err("proxy"));
    }
    Ok(parts)
}

#[pyfunction]
pub fn proxy_address(py: Python<'_>, url: &str) -> PyResult<Option<String>> {
    let parts = match download_proxy(py, url) {
        Ok(parts) => parts,
        Err(e) if e.is_instance_of::<PyValueError>(py) => return Ok(None),
        Err(e) => return Err(e),
    };
    let mut host = parts.getattr("hostname")?.extract::<String>()?;
    if host.contains(':') {
        host = format!("[{host}]");
    }
    let scheme = parts.getattr("scheme")?;
    let port = parts.getattr("port")?;
    let suffix = if port.is_none() {
        String::new()
    } else {
        format!(":{port}")
    };
    Ok(Some(format!("{scheme}://{host}{suffix}")))
}

#[pyfunction]
pub fn download_cookies(data: &[u8]) -> Option<String> {
    let text = std::str::from_utf8(data.strip_prefix(b"\xef\xbb\xbf").unwrap_or(data)).ok()?;
    let mut out = String::new();
    for line in lines(text) {
        let row = line.strip_prefix("#HttpOnly_").unwrap_or(line);
        let mut fields = row.split('\t');
        let domain = fields.next()?.trim_start_matches('.').to_lowercase();
        if !matches!(
            domain.as_str(),
            "youtube.com" | "www.youtube.com" | "m.youtube.com"
        ) || !matches!(fields.next(), Some("TRUE" | "FALSE"))
            || !fields.next().is_some_and(|s| s.starts_with('/'))
            || !matches!(fields.next(), Some("TRUE" | "FALSE"))
            || !fields.next().is_some_and(|s| {
                (1..=14).contains(&s.len()) && s.bytes().all(|c| c.is_ascii_digit())
            })
            || fields.next().is_none_or(str::is_empty)
            || fields.next().is_none()
            || fields.next().is_some()
            || line.contains('\0')
        {
            continue;
        }
        if out.is_empty() {
            out.push_str("# Netscape HTTP Cookie File\n");
        }
        out.push_str(line);
        out.push('\n');
    }
    (!out.is_empty()).then_some(out)
}

fn fields<'a>(raw: &'a [Bound<'_, PyBytes>]) -> impl Iterator<Item = &'a [u8]> {
    raw.get(1..raw.len().saturating_sub(2))
        .unwrap_or_default()
        .iter()
        .map(|b| b.as_bytes())
}

fn header(line: &[u8]) -> (&[u8], &[u8]) {
    let mut parts = line.splitn(2, |b| *b == b':');
    (
        parts.next().unwrap_or_default(),
        parts.next().unwrap_or_default(),
    )
}

#[pyfunction]
pub fn broker_request(raw: Vec<Bound<'_, PyBytes>>) -> PyResult<(String, String, String)> {
    if raw.iter().any(|line| {
        line.as_bytes()
            .iter()
            .any(|c| matches!(c, b'\r' | b'\n' | 0))
    }) {
        return Err(PyValueError::new_err("header"));
    }
    for line in fields(&raw) {
        let (name, _) = header(line);
        if name.is_empty()
            || name.len() == line.len()
            || !name
                .iter()
                .all(|c| c.is_ascii_alphanumeric() || b"!#$%&'*+.^_\x60|~-".contains(c))
        {
            return Err(PyValueError::new_err("header"));
        }
    }
    let first = raw.first().ok_or_else(|| PyValueError::new_err("header"))?;
    let text = first.call_method1("decode", ("ascii",))?;
    let mut parts = text
        .extract::<&str>()?
        .split(space)
        .filter(|s| !s.is_empty());
    match (parts.next(), parts.next(), parts.next(), parts.next()) {
        (Some(method), Some(destination), Some(http), None) => {
            Ok((method.to_owned(), destination.to_owned(), http.to_owned()))
        }
        _ => Err(PyValueError::new_err("request")),
    }
}

#[pyfunction]
pub fn service_route(
    method: &str,
    parsed: &Bound<'_, PyAny>,
    version: &str,
    service: &Bound<'_, PyDict>,
) -> PyResult<(String, String, String)> {
    static ROUTE: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"^/studio-(asr|remote)/([0-9]{1,2})(/[^?#]*)$").unwrap());
    static REMOTE: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r"^/(?:capabilities|(?:uploads|jobs)(?:/[A-Za-z0-9_-]+(?:/(?:probe|complete|outputs|result)(?:/[A-Za-z0-9_-]+)?)?)?)$").unwrap()
    });
    let path = parsed.getattr("path")?;
    let found = ROUTE
        .captures(path.extract()?)
        .ok_or_else(|| PyValueError::new_err("service route"))?;
    if parsed.getattr("scheme")?.is_truthy()?
        || parsed.getattr("netloc")?.is_truthy()?
        || parsed.getattr("fragment")?.is_truthy()?
        || !matches!(version, "HTTP/1.0" | "HTTP/1.1")
    {
        return Err(PyValueError::new_err("service route"));
    }
    let kind = &found[1];
    let index = found[2].parse::<usize>().unwrap();
    let mut path = &found[3];
    let valid = if kind == "remote" {
        path = path
            .strip_prefix("/v1")
            .ok_or_else(|| PyValueError::new_err("service path"))?;
        REMOTE.is_match(path)
    } else {
        matches!(path, "/speech/limits" | "/speech/transcriptions")
    };
    if !valid || !matches!(method, "GET" | "HEAD" | "POST" | "PUT" | "PATCH" | "DELETE") {
        return Err(PyValueError::new_err("service path"));
    }
    let endpoints = service
        .get_item(kind)?
        .ok_or_else(|| PyValueError::new_err("service path"))?;
    let endpoint = endpoints
        .extract::<&str>()?
        .split(space)
        .filter(|s| !s.is_empty())
        .nth(index)
        .ok_or_else(|| PyValueError::new_err("service path"))?;
    Ok((kind.to_owned(), path.to_owned(), endpoint.to_owned()))
}

#[pyfunction]
pub fn service_headers(raw: Vec<Bound<'_, PyBytes>>) -> PyResult<(Vec<u8>, u64, bool)> {
    let mut seen = HashSet::new();
    let mut fields_out = Vec::new();
    let mut length: &[u8] = b"0";
    let mut expect = false;
    for line in fields(&raw) {
        let (name, value) = header(line);
        let key = name.to_ascii_lowercase();
        let mut value = value;
        // Python bytes.strip() includes vertical tab.
        let white = |b: &u8| b.is_ascii_whitespace() || *b == 11;
        while value.first().is_some_and(white) {
            value = &value[1..];
        }
        while value.last().is_some_and(white) {
            value = &value[..value.len() - 1];
        }
        if key == b"transfer-encoding" || !seen.insert(key.clone()) {
            return Err(PyValueError::new_err("service header"));
        }
        match key.as_slice() {
            b"expect" => {
                expect = value.eq_ignore_ascii_case(b"100-continue");
                continue;
            }
            b"content-length" => length = value,
            b"content-type" | b"content-range" | b"range" | b"accept" | b"upload-offset"
            | b"upload-length" | b"if-match" | b"idempotency-key" => (),
            _ => continue,
        }
        fields_out.extend_from_slice(&key);
        fields_out.extend_from_slice(b": ");
        fields_out.extend_from_slice(value);
        fields_out.extend_from_slice(b"\r\n");
    }
    let length = std::str::from_utf8(length)
        .ok()
        .filter(|s| s.len() <= 10 && s.bytes().all(|b| b.is_ascii_digit()))
        .and_then(|s| s.parse::<u64>().ok())
        .filter(|n| *n <= (2 << 30) + (1 << 20))
        .ok_or_else(|| PyValueError::new_err("service length"))?;
    Ok((fields_out, length, expect))
}

#[pyfunction]
pub fn proxy_headers(raw: Vec<Bound<'_, PyBytes>>) -> Vec<u8> {
    let mut out = Vec::new();
    for line in fields(&raw) {
        if !matches!(
            header(line).0.to_ascii_lowercase().as_slice(),
            b"host" | b"connection" | b"proxy-connection" | b"proxy-authorization"
        ) {
            out.extend_from_slice(line);
            out.extend_from_slice(b"\r\n");
        }
    }
    out.extend_from_slice(b"\r\n");
    out
}
