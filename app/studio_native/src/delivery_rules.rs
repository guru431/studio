//! Правила настройки почты и уведомлений. Здесь нет отправки, расшифровки и доступа к базе.
use crate::{
    account_view::account_sessions, mail_forms::smtp_port, notices::notice_screens, text::trim,
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};
use std::collections::BTreeSet;

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;

#[pyfunction]
pub(super) fn delivery_languages(rows: &Value<'_>) -> PyResult<Vec<String>> {
    let mut langs = BTreeSet::<String>::new();
    for row in rows.try_iter()? {
        langs.insert(row?.get_item("lang")?.extract()?);
    }
    Ok(langs.into_iter().collect())
}

#[pyfunction]
pub(super) fn ntfy_targets<'py>(rows: &List<'py>, skip: &Value<'py>) -> PyResult<List<'py>> {
    let targets = PyDict::new(rows.py());
    for row in rows {
        if !skip.contains(row.get_item("digest")?)? {
            targets.set_item((row.get_item("server")?, row.get_item("topic")?), row)?;
        }
    }
    Ok(targets.values())
}

#[pyfunction]
pub(super) fn ntfy_previous<'py>(old: &Value<'py>, server: &str) -> PyResult<Option<Value<'py>>> {
    if old.is_truthy()? && old.get_item("server")?.eq(server)? {
        return Ok(Some(old.get_item("token_enc")?));
    }
    Ok(None)
}

#[pyfunction]
pub(super) fn ntfy_issue(status: u16) -> Option<&'static str> {
    match status {
        200..=299 => None,
        401 | 403 => Some("ntfy не разрешил отправку — проверьте тему и токен"),
        _ => Some("ntfy отклонил уведомление"),
    }
}

#[pyfunction]
pub(super) fn push_headers<'py>(
    py: Python<'py>,
    ttl: u64,
    authorization: &str,
) -> PyResult<Dict<'py>> {
    Ok(
        obj!(py,"TTL"=>ttl.to_string(),"Urgency"=>"high","Content-Encoding"=>"aes128gcm",
            "Content-Type"=>"application/octet-stream","Authorization"=>authorization),
    )
}

#[pyfunction]
pub(super) fn notice_visible(
    screens: &Dict<'_>,
    now: &Value<'_>,
    lifetime: f64,
    digest: &str,
    visible: bool,
) -> PyResult<()> {
    for key in notice_screens(screens, now.extract()?, lifetime, true)? {
        screens.del_item(key)?;
    }
    if visible {
        screens.set_item(digest, now)?;
    } else if screens.contains(digest)? {
        screens.del_item(digest)?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn smtp_environment<'py>(
    env: &Value<'py>,
    mode: &Value<'py>,
    port: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let field = |key: &str| env.call_method1("get", (key, ""));
    let ip = field("STUDIO_SMTP_CONNECT_IP")?;
    Ok(
        obj!(env.py(),"host"=>field("STUDIO_SMTP_HOST")?,"sender"=>field("STUDIO_MAIL_FROM")?,
        "tls"=>mode,"port"=>smtp_port(mode.extract()?,port),"username"=>field("STUDIO_SMTP_USER")?,
        "password"=>field("STUDIO_SMTP_PASSWORD")?,"connect_ip"=>trim(ip.extract()?)),
    )
}

#[pyfunction]
pub(super) fn smtp_control(password: Option<&str>) -> bool {
    password.is_some_and(|s| s.bytes().any(|b| b.is_ascii_control()))
}

type Destination<'py> = (String, Value<'py>, Value<'py>, Value<'py>);

#[pyfunction]
fn smtp_destination<'py>(config: &Dict<'py>) -> PyResult<Destination<'py>> {
    let d = config.as_any();
    let host = d
        .get_item("host")?
        .call_method0("strip")?
        .call_method0("lower")?
        .extract()?;
    Ok((
        host,
        d.get_item("port")?,
        d.call_method1("get", ("connect_ip", ""))?,
        d.get_item("tls")?,
    ))
}

#[pyfunction]
pub(super) fn smtp_apply<'py>(config: &Dict<'py>, previous: &Dict<'py>) -> PyResult<bool> {
    if config.as_any().get_item("password")?.is_none() {
        let saved = previous.call_method1("get", ("password", ""))?;
        if saved.is_truthy()? {
            let target = smtp_destination(config)?.into_pyobject(config.py())?;
            if !target.eq(smtp_destination(previous)?)? {
                return Ok(false);
            }
        }
        config.set_item("password", saved)?;
    }
    Ok(true)
}

#[pyfunction]
pub(super) fn mail_invite_links(
    token: &str,
    configured: Option<&str>,
    origin: &str,
    alternate: Option<&str>,
) -> Vec<String> {
    let link = |base: &str| format!("{base}/account/invite#{token}");
    if let Some(base) = configured.filter(|s| !s.is_empty()) {
        return vec![link(base)];
    }
    let mut links = vec![link(origin.trim_end_matches('/'))];
    if let Some(base) = alternate.filter(|s| !s.is_empty()) {
        links.push(link(base));
    }
    links
}

#[pyfunction]
pub(super) fn mail_invite_body(links: Vec<String>) -> String {
    let mut body = String::from(concat!(
        "Вы приглашены в Студию. Выберите логин и пароль по одноразовой ссылке, она действует 48 часов.\n",
        "You are invited to Studio. Choose a login and password with this one-time link, valid for 48 hours.\n\n"
    ));
    body.push_str(&links.join("\n\nДругой адрес / Alternate address\n"));
    body
}

#[pyfunction]
pub(super) fn mail_public_fields(data: &Value<'_>) -> bool {
    data.cast::<PyDict>()
        .is_ok_and(|d| d.iter().all(|(_, v)| v.is_instance_of::<PyString>()))
}

#[pyfunction]
pub(super) fn session_cards<'py>(
    rows: &List<'py>,
    current: &Value<'py>,
    handle: &Value<'py>,
) -> PyResult<Vec<Dict<'py>>> {
    let items = PyList::empty(rows.py());
    for row in rows {
        let item = PyDict::new(rows.py());
        for key in [
            "created", "active", "device", "mobile", "browser", "os", "model", "label", "ip",
            "push", "ntfy",
        ] {
            item.set_item(key, row.get_item(key)?)?;
        }
        let digest = row.get_item("digest")?;
        item.set_item("id", handle.call1((&digest,))?)?;
        item.set_item("current", digest.eq(current)?)?;
        items.append(item)?;
    }
    account_sessions(&items)
}

#[pyfunction]
pub(super) fn profile_exa_key(raw: &str, maximum: usize) -> PyResult<&str> {
    let key = trim(raw);
    if !(1..=maximum).contains(&key.chars().count()) {
        return Err(PyValueError::new_err(format!(
            "ключ Exa — от 1 до {maximum} знаков"
        )));
    }
    if !key.bytes().all(|b| (b' '..=b'~').contains(&b)) {
        return Err(PyValueError::new_err(
            "ключ Exa — только латиница, цифры и знаки ASCII: проверьте, не попали ли кириллица или особый пробел",
        ));
    }
    Ok(key)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(delivery_languages, m)?)?;
    m.add_function(wrap_pyfunction!(ntfy_targets, m)?)?;
    m.add_function(wrap_pyfunction!(ntfy_previous, m)?)?;
    m.add_function(wrap_pyfunction!(ntfy_issue, m)?)?;
    m.add_function(wrap_pyfunction!(push_headers, m)?)?;
    m.add_function(wrap_pyfunction!(notice_visible, m)?)?;
    m.add_function(wrap_pyfunction!(smtp_environment, m)?)?;
    m.add_function(wrap_pyfunction!(smtp_control, m)?)?;
    m.add_function(wrap_pyfunction!(smtp_destination, m)?)?;
    m.add_function(wrap_pyfunction!(smtp_apply, m)?)?;
    m.add_function(wrap_pyfunction!(mail_invite_links, m)?)?;
    m.add_function(wrap_pyfunction!(mail_invite_body, m)?)?;
    m.add_function(wrap_pyfunction!(mail_public_fields, m)?)?;
    m.add_function(wrap_pyfunction!(session_cards, m)?)?;
    m.add_function(wrap_pyfunction!(profile_exa_key, m)?)?;
    Ok(())
}
