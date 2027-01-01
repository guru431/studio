//! Проверки полей без чтения окружения. Ключи и одноразовые коды создаёт сервер.
use crate::{
    digests::hex,
    text::{space, trim},
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyDict;
use sha2::{Digest, Sha256};
use std::fmt::Write;

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;

#[pyfunction]
pub(super) fn studio_revision(value: &str) -> &str {
    if value.len() == 40
        && value
            .bytes()
            .all(|b| b.is_ascii_digit() || matches!(b, b'a'..=b'f'))
    {
        value
    } else {
        "development"
    }
}

#[pyfunction]
pub(super) fn studio_instance(origin: &str) -> String {
    let base = origin.trim_end_matches('/').to_lowercase();
    hex(Sha256::digest(base.as_bytes()).into())[..16].to_owned()
}

#[pyfunction]
pub(super) fn service_origins<'a>(alternate: &'a str, spark: &'a str) -> (&'a str, &'a str) {
    (
        alternate.trim_end_matches('/'),
        trim(spark).trim_end_matches('/'),
    )
}

#[pyfunction]
pub(super) fn oidc_endpoint(value: &str, path: &str) -> bool {
    value.is_ascii()
        && value
            .strip_prefix("https://")
            .and_then(|s| s.strip_suffix(path))
            .is_some_and(|host| {
                !host.is_empty()
                    && host
                        .bytes()
                        .all(|b| b.is_ascii_alphanumeric() || b".-:[]".contains(&b))
            })
}

#[pyfunction]
pub(super) fn oidc_settings(secret: &str, length: usize) -> bool {
    length <= 8192
        && (43..=128).contains(&secret.len())
        && secret
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || matches!(c, b'-' | b'_'))
}

#[pyfunction]
pub(crate) fn service_proxy(parts: &Value<'_>) -> PyResult<bool> {
    Ok(matches!(
        parts.getattr("scheme")?.extract::<&str>()?,
        "http" | "https"
    ) && parts.getattr("hostname")?.is_truthy()?
        && parts.getattr("username")?.is_none()
        && !parts.getattr("query")?.is_truthy()?
        && !parts.getattr("fragment")?.is_truthy()?
        && matches!(parts.getattr("path")?.extract::<&str>()?, "" | "/"))
}

#[pyfunction]
pub(crate) fn lookup_route(mode: &str) -> PyResult<(bool, bool)> {
    match mode {
        "direct" => Ok((true, false)),
        "fallback" => Ok((true, true)),
        "proxy" => Ok((false, false)),
        _ => Err(PyValueError::new_err("service route")),
    }
}

#[pyfunction]
pub(super) fn authenticator_input(value: &str, digits: usize, alphabet: &str) -> (String, bool) {
    let code = value
        .chars()
        .filter(|&ch| ch != '-' && !space(ch))
        .collect::<String>()
        .to_lowercase();
    if code.len() == digits && code.bytes().all(|b| b.is_ascii_digit()) {
        return (code, true);
    }
    if code.len() == 10 && code.is_ascii() && code.chars().all(|ch| alphabet.contains(ch)) {
        return (code, false);
    }
    (String::new(), false)
}

pub(super) fn quoted(text: &str, label: bool) -> String {
    let mut out = String::new();
    for b in text.bytes() {
        if b.is_ascii_alphanumeric() || b"-._~".contains(&b) || (label && b"@:".contains(&b)) {
            out.push(b as char);
        } else if b == b' ' && !label {
            out.push('+');
        } else {
            write!(out, "%{b:02X}").unwrap();
        }
    }
    out
}

#[pyfunction]
pub(super) fn authenticator_uri(
    secret: &str,
    login: &str,
    host: &str,
    issuer: &str,
    digits: usize,
    period: usize,
) -> String {
    let mut label = format!("{issuer}:{login}");
    if !host.is_empty() {
        label.push('@');
        label.push_str(host);
    }
    format!(
        "otpauth://totp/{}?secret={}&issuer={}&algorithm=SHA1&digits={digits}&period={period}",
        quoted(&label, true),
        quoted(secret, false),
        quoted(issuer, false)
    )
}

#[pyfunction]
pub(super) fn backup_labels(codes: Vec<String>) -> Vec<String> {
    codes
        .into_iter()
        .map(|mut c| {
            let i = c.char_indices().nth(5).map_or(c.len(), |(i, _)| i);
            c.insert(i, '-');
            c
        })
        .collect()
}

#[pyfunction]
pub(super) fn preview_size(text: &Value<'_>, limit: usize) -> Option<usize> {
    let s = text.extract::<&str>().ok()?;
    (s.len() <= limit).then_some(s.len())
}

#[pyfunction]
pub(super) fn preview_hold(
    views: &Dict<'_>,
    uid: i64,
    token: &str,
    session: &str,
    chat: &str,
    document: &Value<'_>,
    timing: (f64, f64),
) -> PyResult<()> {
    let (now, ttl) = timing;
    let mut expired = Vec::new();
    for (owner, kept) in views {
        if kept.get_item(4)?.le(now)? {
            expired.push(owner);
        }
    }
    for key in expired {
        views.del_item(key)?;
    }
    views.set_item(uid, (token, session, chat, document, now + ttl))
}

#[pyfunction]
pub(super) fn preview_owner<'py>(
    views: &Dict<'py>,
    uid: i64,
    token: &str,
    session: &str,
) -> PyResult<Option<Value<'py>>> {
    let Some(kept) = views.get_item(uid)? else {
        return Ok(None);
    };
    if kept.get_item(0)?.eq(token)? && kept.get_item(1)?.eq(session)? {
        return Ok(Some(kept));
    }
    Ok(None)
}

#[pyfunction]
pub(super) fn preview_check(
    views: &Dict<'_>,
    uid: i64,
    kept: &Value<'_>,
    row: &Value<'_>,
    now: f64,
) -> PyResult<bool> {
    if kept.get_item(4)?.le(now)? || row.is_none() || row.get_item("protected_used")?.is_truthy()? {
        views.del_item(uid)?;
        return Ok(false);
    }
    Ok(true)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(studio_revision, m)?)?;
    m.add_function(wrap_pyfunction!(studio_instance, m)?)?;
    m.add_function(wrap_pyfunction!(service_origins, m)?)?;
    m.add_function(wrap_pyfunction!(oidc_endpoint, m)?)?;
    m.add_function(wrap_pyfunction!(oidc_settings, m)?)?;
    m.add_function(wrap_pyfunction!(service_proxy, m)?)?;
    m.add_function(wrap_pyfunction!(lookup_route, m)?)?;
    m.add_function(wrap_pyfunction!(authenticator_input, m)?)?;
    m.add_function(wrap_pyfunction!(authenticator_uri, m)?)?;
    m.add_function(wrap_pyfunction!(backup_labels, m)?)?;
    m.add_function(wrap_pyfunction!(preview_size, m)?)?;
    m.add_function(wrap_pyfunction!(preview_hold, m)?)?;
    m.add_function(wrap_pyfunction!(preview_owner, m)?)?;
    m.add_function(wrap_pyfunction!(preview_check, m)?)?;
    Ok(())
}
