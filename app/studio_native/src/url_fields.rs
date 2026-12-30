//! Параметры Base64url и фильтр адреса службы Web Push.
use base64::{Engine, engine::general_purpose::URL_SAFE_NO_PAD};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyString};

#[pyfunction]
pub fn url64(data: &[u8]) -> String {
    URL_SAFE_NO_PAD.encode(data)
}

/// base64url без `=` (с ними — тоже); не base64 — ValueError.
#[pyfunction]
pub fn unurl64<'py>(py: Python<'py>, text: &str) -> PyResult<Bound<'py, PyBytes>> {
    let raw = text.trim_end_matches('=');
    if let Ok(bytes) = URL_SAFE_NO_PAD.decode(raw) {
        return Ok(PyBytes::new(py, &bytes));
    }
    // Сохраняем приём обычного алфавита и ошибки строгого декодирования.
    let mut normalized = raw.replace('-', "+").replace('_', "/");
    normalized.push_str(&"=".repeat((4 - raw.chars().count() % 4) % 4));
    crate::binary::base64_data(&PyString::new(py, &normalized))
}

#[pyfunction]
pub fn push_target(
    endpoint: &Bound<'_, PyAny>,
    maximum: usize,
    hosts: Vec<String>,
) -> PyResult<bool> {
    let Ok(text) = endpoint.extract::<&str>() else {
        return Ok(false);
    };
    if endpoint.len()? > maximum || text.chars().any(|c| c <= ' ' || c == '\u{7f}') {
        return Ok(false);
    }
    let py = endpoint.py();
    let parse = || {
        let parts = py
            .import("urllib.parse")?
            .call_method1("urlsplit", (endpoint,))?;
        let port = parts.getattr("port")?;
        Ok((parts, port))
    };
    let (parts, port) = match parse() {
        Ok(result) => result,
        Err(e) if PyErr::is_instance_of::<PyValueError>(&e, py) => return Ok(false),
        Err(e) => return Err(e),
    };
    if !parts.getattr("scheme")?.eq("https")? || !port.is_none() {
        return Ok(false);
    }
    let Some(host) = parts.getattr("hostname")?.extract::<Option<String>>()? else {
        return Ok(false);
    };
    if !parts.getattr("netloc")?.call_method0("lower")?.eq(&host)? {
        return Ok(false);
    }
    Ok(hosts.iter().any(|record| {
        if record.starts_with('.') {
            host.len() > record.len() && host.ends_with(record)
        } else {
            host == *record
        }
    }))
}
