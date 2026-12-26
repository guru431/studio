//! Нормализация адресов до проверки списка сервером. DNS и выбор маршрута остаются у сервера.
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyString};
type Dict<'py> = Bound<'py, PyDict>;
type Value<'py> = Bound<'py, PyAny>;

use crate::text::trim;
use std::net::Ipv4Addr;

fn numeric(host: &str) -> bool {
    !host.is_empty() && host.bytes().all(|b| b.is_ascii_digit() || b == b'.')
}

fn valid_name(name: &str) -> bool {
    if name.len() > 253 {
        return false;
    }
    let Some((_, suffix)) = name.rsplit_once('.') else {
        return false;
    };
    if !suffix
        .as_bytes()
        .first()
        .is_some_and(u8::is_ascii_lowercase)
    {
        return false;
    }
    name.split('.').all(|label| {
        (1..=63).contains(&label.len())
            && !label.starts_with('-')
            && !label.ends_with('-')
            && label
                .bytes()
                .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'-')
    })
}

fn endpoint_host(py: Python<'_>, host: &str) -> PyResult<String> {
    if let Some(ip) = host.strip_prefix('[').and_then(|s| s.strip_suffix(']')) {
        // Сохраняем представление IPv4-mapped и идентификатора зоны ipaddress.
        let compressed = py
            .import("ipaddress")?
            .call_method1("IPv6Address", (ip,))?
            .getattr("compressed")?
            .extract::<String>()?;
        return Ok(format!("[{compressed}]"));
    }
    if numeric(host) {
        if let Ok(ip) = host.parse::<Ipv4Addr>() {
            return Ok(ip.to_string());
        }
        return py
            .import("ipaddress")?
            .call_method1("IPv4Address", (host,))?
            .str()?
            .extract();
    }
    let invalid = || PyValueError::new_err(host.to_owned());
    let name = if host.is_ascii() {
        host.to_ascii_lowercase()
    } else {
        // Та же версия IDNA, что при разборе прежних записей списка.
        PyString::new(py, host)
            .call_method1("encode", ("idna",))
            .map_err(|_| invalid())?
            .call_method1("decode", ("ascii",))?
            .extract::<String>()?
            .to_ascii_lowercase()
    };
    if !valid_name(&name) {
        return Err(invalid());
    }
    Ok(name)
}

#[pyfunction]
pub fn endpoint_entry(py: Python<'_>, text: &str) -> PyResult<String> {
    let raw = trim(text);
    let lower = if raw.is_ascii() {
        raw.to_ascii_lowercase()
    } else {
        PyString::new(py, raw)
            .call_method0("lower")?
            .extract::<String>()?
    };
    let invalid = || PyValueError::new_err(text.to_owned());
    let (host, port) = lower.rsplit_once(':').ok_or_else(invalid)?;
    let port = port
        .parse::<u16>()
        .ok()
        .filter(|n| *n > 0 && port.len() <= 5 && port.bytes().all(|b| b.is_ascii_digit()))
        .ok_or_else(invalid)?;
    Ok(format!("{}:{port}", endpoint_host(py, host)?))
}

fn literal(host: &str) -> String {
    if host.contains(':') {
        format!("[{host}]")
    } else {
        host.to_owned()
    }
}

#[pyfunction]
pub fn endpoint_key(url: &Value<'_>, ports: &Dict<'_>) -> PyResult<Option<String>> {
    let Some(default) = ports.get_item(url.getattr("scheme")?)? else {
        return Ok(None);
    };
    if url.getattr("userinfo")?.is_truthy()? {
        return Ok(None);
    }
    let host = url.getattr("host")?.extract::<String>()?;
    if host.is_empty() {
        return Ok(None);
    }
    let port = url.getattr("port")?;
    let port = if port.is_truthy()? { port } else { default };
    match endpoint_entry(url.py(), &format!("{}:{}", literal(&host), port.str()?)) {
        Ok(key) => Ok(Some(key)),
        Err(e) if e.is_instance_of::<PyValueError>(url.py()) => Ok(None),
        Err(e) => Err(e),
    }
}

#[pyfunction]
pub fn endpoint_named(host: &str) -> bool {
    !host.is_empty() && !host.contains(':') && !numeric(host)
}

#[pyfunction]
pub fn host_header(url: &Value<'_>, ports: &Value<'_>) -> PyResult<String> {
    let host = literal(
        &url.getattr("raw_host")?
            .call_method1("decode", ("ascii",))?
            .extract::<String>()?,
    );
    let port = url.getattr("port")?;
    if port.is_none() || port.eq(ports.get_item(url.getattr("scheme")?)?)? {
        Ok(host)
    } else {
        Ok(format!("{host}:{}", port.str()?))
    }
}

#[pyfunction]
pub fn upstream_words(
    name: &str,
    reason: &str,
    changed: bool,
    route: bool,
    deleted: bool,
) -> String {
    if changed {
        return if route {
            format!(
                "маршрут подключения «{name}» через Cleaner изменился — данные не отправлены, запустите заново"
            )
        } else if deleted {
            format!("подключение «{name}» удалено из профиля")
        } else {
            format!("подключение «{name}» изменено — запустите заново")
        };
    }
    match reason {
        "token" => {
            format!("токен подключения «{name}» не удалось расшифровать — введите его заново")
        }
        "cleaner" => format!(
            "подключение «{name}» идёт только через Cleaner — запрос провайдеру не отправлен"
        ),
        "internal" => format!(
            "имя адреса подключения «{name}» разрешается во внутренний адрес — сервер туда не ходит"
        ),
        _ => format!("адрес подключения «{name}» убран из списка администратора"),
    }
}

#[pyfunction]
pub fn cleaner_headers<'py>(
    fields: (&str, &str, &str, &str),
    key: &Value<'py>,
    token: &str,
    address: &str,
    remote: &Value<'py>,
    hold: &Value<'py>,
    maximum: usize,
) -> PyResult<Dict<'py>> {
    let py = key.py();
    let names = PyDict::new(py);
    for tool in hold.try_iter()? {
        names.set_item(tool?, py.None())?;
        if names.len() > maximum {
            return Err(PyValueError::new_err("hold_tools"));
        }
    }
    let result = PyDict::new(py);
    result.set_item(fields.0, key)?;
    result.set_item("Authorization", format!("Bearer {token}"))?;
    result.set_item(fields.1, address)?;
    if !remote.is_none() {
        result.set_item(fields.2, remote)?;
    }
    if !names.is_empty() {
        result.set_item(
            fields.3,
            PyString::new(py, ",").call_method1("join", (names.keys(),))?,
        )?;
    }
    Ok(result)
}

#[pyfunction]
pub fn api_root(conn: &Value<'_>) -> PyResult<String> {
    let mut root = conn.getattr("base_url")?.extract::<String>()?;
    if conn.getattr("cleaner")?.is_truthy()? {
        root.push_str("/api/v1");
    } else if conn.getattr("kind")?.eq("srvllm")? || conn.getattr("s06")?.is_truthy()? {
        root.push_str("/v1");
    }
    Ok(root)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn label_boundaries() {
        assert!(valid_name(&format!("{}.example", "a".repeat(63))));
        for name in [
            "localhost",
            "a..example",
            "a.example.",
            "x.123",
            "-a.example",
            "a-.example",
            "a.ex_ample",
        ] {
            assert!(!valid_name(name));
        }
        assert!(!valid_name(&format!("{}.test", "a".repeat(64))));
    }
}
