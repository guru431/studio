//! Формы SMTP, приглашения и письмо о новом входе. Пароли и ссылки остаются у вызывающей стороны.
use crate::gallery::fields;
use crate::text::{space, trim};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;

#[pyfunction]
pub fn email_address(value: &Value<'_>) -> PyResult<Option<String>> {
    // Учитываем правила Unicode именно той версии Python, которая обслуживает запрос.
    let normalized = value.call_method0("strip")?.call_method0("lower")?;
    let Ok(value) = normalized.extract::<String>() else {
        return Ok(None);
    };
    let Some((local, domain)) = value.split_once('@') else {
        return Ok(None);
    };
    let Some((_, suffix)) = domain.rsplit_once('.') else {
        return Ok(None);
    };
    if value.len() > 254
        || !(1..=64).contains(&local.len())
        || local.starts_with('.')
        || local.ends_with('.')
        || local.contains("..")
        || !local
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || b"!#$%&'*+/=?^_`{|}~.-".contains(&c))
        || !(2..=63).contains(&suffix.len())
        || !suffix.bytes().all(|c| c.is_ascii_alphabetic())
        || domain.split('.').any(|label| {
            !(1..=63).contains(&label.len())
                || label.starts_with('-')
                || label.ends_with('-')
                || !label
                    .bytes()
                    .all(|c| c.is_ascii_alphanumeric() || c == b'-')
        })
    {
        return Ok(None);
    }
    Ok(Some(value))
}

#[pyfunction]
pub fn smtp_port(mode: &str, port: &Value<'_>) -> u16 {
    port.extract::<u16>()
        .ok()
        .filter(|p| *p != 0)
        .unwrap_or(match mode {
            "ssl" => 465,
            "plain" => 25,
            _ => 587,
        })
}

#[pyfunction]
pub fn smtp_public<'py>(
    config: &Dict<'py>,
    password_set: bool,
    delivery: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let result = config.copy()?;
    result.call_method1("pop", ("password", result.py().None()))?;
    let reenter = result
        .call_method1("pop", ("reenter", false))?
        .is_truthy()?;
    result.set_item("password_set", password_set)?;
    result.set_item("reenter", reenter)?;
    result.set_item("delivery", delivery)?;
    Ok(result)
}

#[pyfunction]
pub fn smtp_fields<'py>(data: &Dict<'py>) -> PyResult<Dict<'py>> {
    let py = data.py();
    let config = data.copy()?;
    for key in ["host", "sender", "connect_ip"] {
        let value = data.as_any().get_item(key)?.extract::<String>()?;
        config.set_item(key, trim(&value))?;
    }
    for value in config.values() {
        if value
            .extract::<String>()
            .is_ok_and(|s| s.bytes().any(|b| b.is_ascii_control()))
        {
            return Err(PyValueError::new_err("control"));
        }
    }
    let host = config.as_any().get_item("host")?.extract::<String>()?;
    if host.is_empty() || host.contains(['/', '\\', '@', '?', '#', ' ']) {
        return Err(PyValueError::new_err("host"));
    }
    let ip = config.as_any().get_item("connect_ip")?;
    if ip.is_truthy()? {
        config.set_item(
            "connect_ip",
            py.import("ipaddress")?
                .call_method1("ip_address", (ip,))?
                .str()?,
        )?;
    }
    let kwargs = PyDict::new(py);
    kwargs.set_item("strict", true)?;
    let sender = config.as_any().get_item("sender")?;
    let parsed = py
        .import("email.utils")?
        .call_method("parseaddr", (sender,), Some(&kwargs))?;
    let address = parsed.get_item(1)?.extract::<String>()?;
    if !address.contains('@') || address.chars().any(space) {
        return Err(PyValueError::new_err("sender"));
    }
    Ok(config)
}

#[pyfunction]
pub fn mail_invitation<'py>(row: &Value<'py>, now: &Value<'py>) -> PyResult<Dict<'py>> {
    let item = fields(
        row,
        &[
            "id", "email", "comment", "is_admin", "created", "expires", "user_id",
        ],
    )?;
    item.set_item("is_admin", row.get_item("is_admin")?.is_truthy()?)?;
    let status = if !row.get_item("accepted")?.is_none() {
        if row.get_item("user_id")?.is_none() {
            "deleted"
        } else {
            "accepted"
        }
    } else if !row.get_item("revoked")?.is_none() {
        "revoked"
    } else if !row.get_item("sent")?.is_truthy()? {
        "failed"
    } else if row.get_item("expires")?.le(now.call0()?)? {
        "expired"
    } else {
        "pending"
    };
    item.set_item("status", status)?;
    Ok(item)
}

#[pyfunction]
pub fn mail_invitations<'py>(rows: &Value<'py>, now: &Value<'py>) -> PyResult<Bound<'py, PyList>> {
    let out = PyList::empty(rows.py());
    for row in rows.try_iter()? {
        out.append(mail_invitation(&row?, now)?)?;
    }
    Ok(out)
}

#[pyfunction]
pub fn mail_login_notice(
    moment: &str,
    device: Option<&str>,
    browser: Option<&str>,
    system: Option<&str>,
    ip: &str,
) -> String {
    let (ru, en) = match device {
        Some("phone") => ("телефон", "phone"),
        Some("computer") => ("компьютер", "computer"),
        _ => ("неизвестно", "unknown"),
    };
    let os = system
        .filter(|s| !s.is_empty())
        .map(|s| format!(", {s}"))
        .unwrap_or_default();
    let browser = browser.filter(|s| !s.is_empty());
    let ru_browser = browser.unwrap_or("неизвестен");
    let en_browser = browser.unwrap_or("unknown");
    format!(
        "В вашу учётную запись Студии вошли с нового устройства, браузера или адреса.\n\
         Время: {moment}\nУстройство: {ru}{os}\nБраузер: {ru_browser}\nАдрес: {ip}\n\
         Если это были не вы, завершите эту сессию в «Настройки → Защита» и смените пароль.\n\n\
         Someone signed in to your Studio account from a new device, browser or address.\n\
         Time: {moment}\nDevice: {en}{os}\nBrowser: {en_browser}\nAddress: {ip}\n\
         If it was not you, end this session in Settings → Security and change your password."
    )
}
