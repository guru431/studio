//! Настройки каталога и ответы панели HTTPS. Пароли и закрытые ключи остаются в Python.
use crate::text::{space, trim};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyDict;

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;

const LDAP_FIELDS: [&str; 5] = ["url", "base", "group", "bind_dn", "ca_pem"];

#[pyfunction]
pub fn ldap_fields<'py>(data: &Dict<'py>) -> PyResult<Dict<'py>> {
    let config = data.copy()?;
    for key in LDAP_FIELDS {
        let value = data.as_any().get_item(key)?.extract::<String>()?;
        config.set_item(key, trim(&value))?;
    }
    Ok(config)
}

#[pyfunction]
pub fn ldap_public<'py>(
    config: &Dict<'py>,
    password_set: bool,
    reenter: bool,
) -> PyResult<Dict<'py>> {
    let out = PyDict::new(config.py());
    for key in LDAP_FIELDS {
        out.set_item(key, config.call_method1("get", (key, ""))?)?;
    }
    out.set_item(
        "enabled",
        config.call_method1("get", ("enabled",))?.is_truthy()?,
    )?;
    out.set_item("password_set", password_set && !reenter)?;
    out.set_item("reenter", reenter)?;
    Ok(out)
}

// Сохраняем правила urllib для IPv6, Unicode и ошибок номера порта.
fn split_url<'py>(py: Python<'py>, address: &str) -> PyResult<(Value<'py>, Option<u16>)> {
    let url = py
        .import("urllib.parse")?
        .call_method1("urlsplit", (address,))?;
    let port = url.getattr("port")?.extract()?;
    Ok((url, port))
}

#[pyfunction]
pub fn ldap_endpoint(
    py: Python<'_>,
    address: &str,
    base: &str,
    group: &str,
    dn: &str,
) -> PyResult<(String, u16, bool)> {
    let (url, port) = split_url(py, address)?;
    let ldaps = match url.getattr("scheme")?.extract::<String>()?.as_str() {
        "ldap" => false,
        "ldaps" => true,
        _ => return Err(PyValueError::new_err(())),
    };
    let host = url.getattr("hostname")?;
    if !host.is_truthy()?
        || !url.getattr("username")?.is_none()
        || port == Some(0)
        || !matches!(url.getattr("path")?.extract::<String>()?.as_str(), "" | "/")
        || url.getattr("query")?.is_truthy()?
        || url.getattr("fragment")?.is_truthy()?
        || address
            .chars()
            .any(|c| space(c) || c < ' ' || matches!(c, '\\' | '%'))
        || [base, group, dn]
            .iter()
            .any(|s| trim(s).is_empty() || s.bytes().any(|b| b.is_ascii_control()))
    {
        return Err(PyValueError::new_err(()));
    }
    Ok((
        host.extract()?,
        port.unwrap_or(if ldaps { 636 } else { 389 }),
        ldaps,
    ))
}

#[pyfunction]
pub fn https_public<'py>(origin: &str, status: &Dict<'py>) -> PyResult<Dict<'py>> {
    let (_, port) = split_url(status.py(), origin)?;
    let out = PyDict::new(status.py());
    out.set_item("port", port.filter(|p| *p != 0).unwrap_or(443))?;
    out.update(status.as_mapping())?;
    Ok(out)
}

#[pyfunction]
pub fn https_error<'py>(error: &Value<'py>, messages: &Dict<'py>) -> PyResult<(u16, Dict<'py>)> {
    let code = match error.extract::<&str>().ok() {
        Some("busy") => 409,
        Some("unavailable" | "apply") => 503,
        _ => 422,
    };
    let detail = PyDict::new(messages.py());
    detail.set_item("code", "https")?;
    detail.set_item(
        "message",
        messages.call_method1("get", (error, messages.as_any().get_item("unavailable")?))?,
    )?;
    Ok((code, detail))
}
