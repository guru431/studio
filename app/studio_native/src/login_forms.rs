//! Формы входа и обмена кодов Cleaner, выпуск сессий и одноразовые разрешения.
use pyo3::prelude::*;
use pyo3::types::{PyList, PyTuple};
type Value<'py> = Bound<'py, PyAny>;
type List<'py> = Bound<'py, PyList>;
type Tuple<'py> = Bound<'py, PyTuple>;
use crate::agent_json::json_decode;
use crate::http_views::page_field;
use crate::oidc_fields::{grant_issue, oidc_ticket};
use crate::text::space;
use std::collections::HashMap;

fn hex(b: u8) -> Option<u8> {
    match b {
        b'0'..=b'9' => Some(b - b'0'),
        b'a'..=b'f' => Some(b - b'a' + 10),
        b'A'..=b'F' => Some(b - b'A' + 10),
        _ => None,
    }
}

fn unquote(value: &str, strict: bool) -> Option<String> {
    let bytes = value.as_bytes();
    let mut out = Vec::with_capacity(bytes.len());
    let mut i = 0;
    while i < bytes.len() {
        if bytes[i] == b'%' && i + 2 < bytes.len() {
            if let (Some(a), Some(b)) = (hex(bytes[i + 1]), hex(bytes[i + 2])) {
                out.push((a << 4) | b);
                i += 3;
                continue;
            }
        }
        out.push(if bytes[i] == b'+' { b' ' } else { bytes[i] });
        i += 1;
    }
    match String::from_utf8(out) {
        Ok(s) => Some(s),
        Err(e) if !strict => Some(String::from_utf8_lossy(e.as_bytes()).into_owned()),
        Err(_) => None,
    }
}

#[pyfunction]
pub(super) fn login_fields(body: &[u8]) -> (String, String, String) {
    let mut values = [None, None, None];
    // Как parse_qs с умолчаниями: первое непустое значение, затем strip только у логина.
    for field in String::from_utf8_lossy(body).split('&') {
        if let Some((key, value)) = field.split_once('=') {
            if value.is_empty() {
                continue;
            }
            let i = match unquote(key, false).as_deref() {
                Some("login") => 0,
                Some("password") => 1,
                Some("next") => 2,
                _ => continue,
            };
            if values[i].is_none() {
                values[i] = unquote(value, false);
            }
        }
    }
    let [typed, password, next] = values;
    (
        typed.unwrap_or_default().trim_matches(space).to_owned(),
        password.unwrap_or_default(),
        next.unwrap_or_default(),
    )
}

#[pyfunction]
pub(super) fn login_html(template: &str, login: &str, target: &str) -> String {
    let login = login.chars().take(254).collect::<String>();
    page_field(template, "{{login}}", &login).replace("{{next}}", target)
}

fn strict_fields(body: &[u8]) -> Option<HashMap<String, Vec<String>>> {
    if !body.is_ascii() {
        return None;
    }
    let mut fields = HashMap::<String, Vec<String>>::new();
    if body.is_empty() {
        return Some(fields);
    }
    for (i, pair) in std::str::from_utf8(body).ok()?.split('&').enumerate() {
        if i >= 8 {
            return None;
        }
        let (key, value) = pair.split_once('=')?;
        if !value.is_empty() {
            fields
                .entry(unquote(key, true)?)
                .or_default()
                .push(unquote(value, true)?);
        }
    }
    Some(fields)
}

#[pyfunction]
pub(super) fn oidc_form(
    body: &[u8],
    client: &str,
    redirect: &str,
) -> (Option<&'static str>, Option<String>, Option<String>) {
    let Some(mut form) = strict_fields(body) else {
        return (Some("invalid_request"), None, None);
    };
    if let Some(issue) = grant_issue(&form, client, redirect) {
        return (Some(issue), None, None);
    }
    let mut take = |key: &str| form.remove(key).and_then(|mut items| items.pop());
    (None, take("code"), take("code_verifier"))
}

#[pyfunction]
pub(super) fn oidc_ticket_body(body: &Value<'_>, prefix: &str) -> PyResult<Option<String>> {
    if body.is_none() {
        return Ok(None);
    }
    Ok(oidc_ticket(&json_decode(body)?, prefix))
}

#[pyfunction]
pub(super) fn oidc_issue_code<'py>(
    digest: &Value<'py>,
    session: &Value<'py>,
    binding: &Value<'py>,
    flow: &Value<'py>,
    now: f64,
    lifetime: f64,
) -> PyResult<List<'py>> {
    let writes = PyList::empty(flow.py());
    writes.append(("DELETE FROM cleaner_oidc_codes WHERE expires <= ?", (now,)))?;
    writes.append(("INSERT INTO cleaner_oidc_codes(digest, session_digest, client_binding, challenge, nonce, expires) VALUES(?, ?, ?, ?, ?, ?)",
        (digest,session,binding,flow.getattr("challenge")?,flow.getattr("nonce")?,now+lifetime)))?;
    Ok(writes)
}

#[pyfunction]
pub(super) fn oidc_token_write<'py>(
    token: &Value<'py>,
    session: &Value<'py>,
    binding: &Value<'py>,
    source: &Value<'py>,
    now: f64,
    lifetime: f64,
    renew: bool,
) -> PyResult<(String, Tuple<'py>)> {
    let mut sql = String::from(
        "INSERT INTO cleaner_oidc_tokens(digest,session_digest,client_binding,expires) VALUES (?, ?, ?, ?)",
    );
    if renew {
        sql.push_str(" ON CONFLICT(digest) DO UPDATE SET expires=excluded.expires");
    }
    let expires = (now + lifetime).min(source.get_item("expires")?.extract()?);
    Ok((
        sql,
        (token, session, binding, expires).into_pyobject(source.py())?,
    ))
}

type Query<'py> = (&'static str, Tuple<'py>);

#[pyfunction]
pub(super) fn oidc_redeem<'py>(
    digest: &Value<'py>,
    binding: &Value<'py>,
    now: f64,
) -> PyResult<Query<'py>> {
    Ok((
        "DELETE FROM cleaner_oidc_tokens WHERE digest = ? AND client_binding = ? AND expires > ? RETURNING session_digest",
        (digest, binding, now).into_pyobject(digest.py())?,
    ))
}

#[pyfunction]
pub(super) fn session_create<'py>(
    uid: i64,
    digest: &Value<'py>,
    csrf: &Value<'py>,
    now: f64,
    lifetime: f64,
    device: &Value<'py>,
) -> PyResult<List<'py>> {
    let writes = PyList::empty(digest.py());
    writes.append(("DELETE FROM sessions WHERE expires <= ?", (now,)))?;
    writes.append(("INSERT INTO sessions(digest, user_id, csrf, expires, renewed, seen, created, device, active) \
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",(digest,uid,csrf,now+lifetime,now,now,now,device,now)))?;
    Ok(writes)
}

#[pyfunction]
pub(super) fn session_change<'py>(
    session: &Value<'py>,
    digest: &Value<'py>,
    now: f64,
    lifetime: f64,
) -> PyResult<Option<Query<'py>>> {
    let py = digest.py();
    if session.is_none() {
        return Ok(Some((
            "DELETE FROM sessions WHERE digest = ?",
            (digest,).into_pyobject(py)?,
        )));
    }
    if session.get_item(2)?.is_truthy()? {
        return Ok(Some((
            "UPDATE sessions SET expires = ?, renewed = ? WHERE digest = ?",
            (now + lifetime, now, digest).into_pyobject(py)?,
        )));
    }
    Ok(None)
}

#[pyfunction]
pub(super) fn session_drop<'py>(uid: i64, keep: &Value<'py>) -> PyResult<Query<'py>> {
    let py = keep.py();
    if keep.is_none() {
        Ok((
            "DELETE FROM sessions WHERE user_id = ? RETURNING digest",
            (uid,).into_pyobject(py)?,
        ))
    } else {
        Ok((
            "DELETE FROM sessions WHERE user_id = ? AND digest != ? RETURNING digest",
            (uid, keep).into_pyobject(py)?,
        ))
    }
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(login_fields, m)?)?;
    m.add_function(wrap_pyfunction!(login_html, m)?)?;
    m.add_function(wrap_pyfunction!(oidc_form, m)?)?;
    m.add_function(wrap_pyfunction!(oidc_ticket_body, m)?)?;
    m.add_function(wrap_pyfunction!(oidc_issue_code, m)?)?;
    m.add_function(wrap_pyfunction!(oidc_token_write, m)?)?;
    m.add_function(wrap_pyfunction!(oidc_redeem, m)?)?;
    m.add_function(wrap_pyfunction!(session_create, m)?)?;
    m.add_function(wrap_pyfunction!(session_change, m)?)?;
    m.add_function(wrap_pyfunction!(session_drop, m)?)?;
    Ok(())
}
