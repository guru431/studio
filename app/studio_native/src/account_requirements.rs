//! Политика входа, видимость разделов и подтверждение второго фактора.
use crate::{
    agent_json::json_decode,
    directory_identity::ldap_login,
    history_queries::{lock_expired, lock_selection},
    http_views::forwarded_ip,
    record_access::section_protected,
    sqlite::Obj,
    user_settings::agent_choices,
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyDict;
use std::collections::HashSet;
type Dict<'py> = Bound<'py, PyDict>;
type Pair<'py> = (Obj<'py>, Obj<'py>);

/// Последний элемент X-Forwarded-For — его дописал Apache; начало мог прислать сам клиент.
#[pyfunction]
fn session_client_ip(request: &Obj<'_>) -> PyResult<Py<PyAny>> {
    let values = request
        .getattr("headers")?
        .call_method1("getlist", ("x-forwarded-for",))?;
    let client = request.getattr("client")?;
    let host = if client.is_truthy()? {
        client.getattr("host")?
    } else {
        "?".into_pyobject(request.py())?.into_any()
    };
    forwarded_ip(values.cast()?, &host)
}

#[pyfunction]
pub(super) fn session_foreign_origin(request: &Obj<'_>, origin_for: &Obj<'_>) -> PyResult<bool> {
    let origin = request
        .getattr("headers")?
        .call_method1("get", ("origin",))?;
    Ok(!origin.is_none() && origin.ne(origin_for.call1((request,))?)?)
}

#[pyfunction]
pub(super) fn session_login_paused(keys: &Obj<'_>, check: &Obj<'_>) -> PyResult<bool> {
    for key in keys.try_iter()? {
        if check.call1((key?,))?.is_truthy()? {
            return Ok(true);
        }
    }
    Ok(false)
}

#[pyfunction]
pub(super) fn session_login_page<'py>(
    request: &Obj<'py>,
    cookie: &Obj<'py>,
    oidc: &Obj<'py>,
    user: &Obj<'py>,
    redirect: &Obj<'py>,
    page: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = request.py();
    let sso = request
        .getattr("query_params")?
        .call_method1("get", ("continue",))?
        .eq("cleaner")?
        && !oidc.call_method1("pending", (request,))?.is_none();
    let value = request.getattr("cookies")?.call_method1("get", (cookie,))?;
    if user
        .call((value,), Some(&obj!(py,"renew"=>false)))?
        .is_truthy()?
    {
        let options = obj!(py,"status_code"=>303);
        if sso {
            options.set_item("headers", oidc.getattr("HEADERS")?)?;
            return redirect.call((oidc.getattr("RESUME_PATH")?,), Some(&options));
        }
        return redirect.call(("/",), Some(&options));
    }
    page.call((), Some(&obj!(py,"sso"=>sso)))
}

#[pyfunction]
fn owner_timezone<'py>(value: Obj<'py>, zone: &Obj<'py>, unknown: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = value.py();
    if !value.is_none() {
        if let Err(err) = zone.call1((&value,)) {
            if err.matches(py, unknown)? || err.is_instance_of::<PyValueError>(py) {
                return Err(PyValueError::new_err("unknown timezone"));
            }
            return Err(err);
        }
    }
    Ok(value)
}

#[pyfunction]
fn owner_agent_defaults<'py>(
    value: Option<&Dict<'py>>,
    bridge: &Obj<'py>,
    efforts: &Obj<'py>,
    access: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let models = PyDict::new(bridge.py());
    let pattern = bridge.getattr("OPENCODE_MODEL_ID")?;
    for engine in bridge.getattr("ACP_CATALOGS")?.try_iter()? {
        models.set_item(engine?, &pattern)?;
    }
    models.set_item("deepseek", bridge.getattr("DEEPSEEK_MODEL_ID")?)?;
    agent_choices(
        value,
        &models,
        &bridge.getattr("MODEL_ID")?,
        efforts,
        &bridge.getattr("CODEX_EFFORTS")?,
        access,
    )
}

#[pyfunction]
pub(super) fn owner_share_label<'py>(
    blob: &Obj<'py>,
    decrypt: &Obj<'py>,
    invalid: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    if blob.is_none() {
        return Ok(None);
    }
    match decrypt.call1((blob,)) {
        Ok(label) => Ok(Some(label)),
        Err(err) if err.matches(blob.py(), invalid)? => Ok(None),
        Err(err) => Err(err),
    }
}

#[pyfunction]
fn session_lock_timeout(value: Option<i64>) -> PyResult<i64> {
    value.ok_or_else(|| PyValueError::new_err("укажите время ожидания"))
}

#[pyfunction]
pub(super) fn session_lock_policy(
    row: &Obj<'_>,
    section: &Obj<'_>,
    now: f64,
    grace: f64,
) -> PyResult<bool> {
    Ok(lock_expired(row, now, grace)? && section_protected(row, section)?)
}

#[pyfunction]
pub(super) fn session_hidden_sections(
    row: &Obj<'_>,
    now: f64,
    grace: f64,
    sections: &Obj<'_>,
) -> PyResult<HashSet<String>> {
    if !lock_expired(row, now, grace)? {
        return Ok(HashSet::new());
    }
    let selected = json_decode(&row.get_item("screen_lock_sections")?)?;
    Ok(lock_selection(selected.extract()?, sections.extract()?))
}

#[pyfunction]
pub(super) fn session_media_locked(
    uid: &Obj<'_>,
    media_id: &Obj<'_>,
    selected: &Obj<'_>,
    viewer: &Obj<'_>,
    sections: &Obj<'_>,
) -> PyResult<bool> {
    if !selected.is_truthy()? || !(viewer.is_none() || viewer.eq(uid)?) {
        return Ok(false);
    }
    let affected = sections.call1((uid, media_id))?;
    Ok(!affected
        .call_method1("isdisjoint", (selected,))?
        .is_truthy()?)
}

#[pyfunction]
pub(super) fn session_passkey_origin<'py>(
    request: &Obj<'py>,
    origin_for: &Obj<'py>,
    parse: &Obj<'py>,
) -> PyResult<Option<Pair<'py>>> {
    let origin = origin_for.call1((request,))?;
    if origin.is_none() {
        return Ok(None);
    }
    Ok(Some((
        parse.call1((&origin,))?.getattr("hostname")?,
        origin,
    )))
}

#[pyfunction]
pub(super) fn authenticator_available(status: &str, error: &Obj<'_>) -> PyResult<bool> {
    if status == "reenter" {
        let detail = obj!(error.py(),"code"=>"totp_unavailable","message"=>"Настройки аутентификатора недоступны. Обратитесь к администратору.");
        return Err(PyErr::from_value(error.call1((503, detail))?));
    }
    Ok(status == "on")
}

#[pyfunction]
pub(super) fn authenticator_passkey_login<'py>(
    request: &Obj<'py>,
    accounts: &Obj<'py>,
    enabled: &Obj<'py>,
) -> PyResult<Pair<'py>> {
    let token = request
        .getattr("cookies")?
        .call_method1("get", (accounts.getattr("CHALLENGE_COOKIE")?, ""))?;
    let row = accounts.call_method1("token_row", (&token, "totp"))?;
    if !enabled.call1((row.get_item("user_id")?,))?.is_truthy()? {
        return Err(PyErr::from_value(accounts.call_method0("invalid_token")?));
    }
    Ok((token, row))
}

#[pyfunction]
pub(super) fn directory_settings_active<'py>(
    configuration: (Obj<'py>, bool),
    connection: &Obj<'py>,
    unavailable: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let (config, reenter) = configuration;
    if reenter || !config.call_method1("get", ("enabled",))?.is_truthy()? {
        return Err(PyErr::from_value(unavailable.call0()?));
    }
    match connection.call1((config,)) {
        Err(err) if err.is_instance_of::<PyValueError>(connection.py()) => {
            Err(PyErr::from_value(unavailable.call0()?))
        }
        result => result,
    }
}

#[pyfunction]
pub(super) fn directory_identity_lookup<'py>(
    conn: &Obj<'py>,
    cfg: &Obj<'py>,
    login: &str,
    search: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let found = search.call1((conn, cfg, ldap_login(login), 2))?;
    if found.len()? != 1 {
        return Ok(None);
    }
    found.try_iter()?.next().transpose()
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(session_client_ip, m)?)?;
    m.add_function(wrap_pyfunction!(session_foreign_origin, m)?)?;
    m.add_function(wrap_pyfunction!(session_login_paused, m)?)?;
    m.add_function(wrap_pyfunction!(session_login_page, m)?)?;
    m.add_function(wrap_pyfunction!(owner_timezone, m)?)?;
    m.add_function(wrap_pyfunction!(owner_agent_defaults, m)?)?;
    m.add_function(wrap_pyfunction!(owner_share_label, m)?)?;
    m.add_function(wrap_pyfunction!(session_lock_timeout, m)?)?;
    m.add_function(wrap_pyfunction!(session_lock_policy, m)?)?;
    m.add_function(wrap_pyfunction!(session_hidden_sections, m)?)?;
    m.add_function(wrap_pyfunction!(session_media_locked, m)?)?;
    m.add_function(wrap_pyfunction!(session_passkey_origin, m)?)?;
    m.add_function(wrap_pyfunction!(authenticator_available, m)?)?;
    m.add_function(wrap_pyfunction!(authenticator_passkey_login, m)?)?;
    m.add_function(wrap_pyfunction!(directory_settings_active, m)?)?;
    m.add_function(wrap_pyfunction!(directory_identity_lookup, m)?)?;
    Ok(())
}
