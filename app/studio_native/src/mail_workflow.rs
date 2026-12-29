//! Почтовые коды и одноразовые ссылки. Сравнение и HMAC выполняет стандартная библиотека.
use crate::{
    agent_json::json_decode,
    delivery_rules::mail_public_fields,
    identity_records::{mail_consume, mail_consume_bridge, mail_recipient, mail_recovery_account},
    mail_store::mail_token_record,
    sqlite::Obj,
};
use pyo3::exceptions::{PyKeyError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyString};

type Four<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type Five<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type Challenge<'py> = (Obj<'py>, Obj<'py>, String, Obj<'py>);
type Transport<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>, String);

fn bridge_secret<'py>(
    digest: &Obj<'py>,
    code: &Obj<'py>,
    security: &Obj<'py>,
    hmac: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let key = security
        .call_method0("derivation_seed")?
        .call_method0("encode")?;
    let payload = digest.add(":")?.add(code)?.call_method0("encode")?;
    hmac.call_method1("digest", (key, payload, "sha256"))?
        .call_method0("hex")
}

#[pyfunction]
fn mail_token_values<'py>(
    password: &Obj<'py>,
    kind: &str,
    code: &Obj<'py>,
    security: &Obj<'py>,
    hmac: &Obj<'py>,
) -> PyResult<Four<'py>> {
    let token = security.call_method0("new_token")?;
    let digest = security.call_method1("digest", (&token,))?;
    let secret = if !code.is_truthy()? {
        code.py().None().into_bound(code.py())
    } else if kind == "bridge" {
        bridge_secret(&digest, code, security, hmac)?
    } else {
        security.call_method1("digest", (token.add(":")?.add(code)?,))?
    };
    Ok((
        token,
        digest,
        security.call_method1("digest", (password,))?,
        secret,
    ))
}

#[pyfunction]
fn mail_token_lookup<'py>(
    db: &Obj<'py>,
    token: &Obj<'py>,
    kind: &str,
    now: &Obj<'py>,
    attempts: i64,
    digest: &Obj<'py>,
    enabled: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let row = mail_token_record(db, &digest.call1((token,))?, kind, now, attempts, digest)?;
    if let Some(ref record) = row {
        if matches!(kind, "login" | "bridge")
            && enabled.call1((record.get_item("user_id")?,))?.is_truthy()?
        {
            return Ok(None);
        }
    }
    Ok(row)
}

#[pyfunction]
fn mail_public_data<'py>(raw: &Obj<'py>) -> PyResult<Option<Obj<'py>>> {
    match json_decode(raw) {
        Ok(data) => Ok(mail_public_fields(&data).then_some(data)),
        Err(err) if err.is_instance_of::<PyValueError>(raw.py()) => Ok(None),
        Err(err) => Err(err),
    }
}

#[pyfunction]
fn mail_prepare_challenge<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    request: &Obj<'py>,
    kind: &str,
    target: &Obj<'py>,
    lifetime: i64,
    actions: Five<'py>,
) -> PyResult<Challenge<'py>> {
    let (ready, client_ip, throttle, randbelow, new) = actions;
    let row = mail_recipient(db, uid)?;
    ready.call0()?;
    let ip = client_ip.call1((request,))?;
    throttle.call1(("code-user", uid.str()?, 5, 900))?;
    throttle.call1(("code-ip", &ip, 20, 900))?;
    let code = format!("{:06}", randbelow.call1((1000000,))?.extract::<u32>()?);
    let email = row.get_item("email")?;
    let token = new.call(
        (uid, kind, &email, lifetime),
        Some(&obj!(db.py(),"code"=>&code,"next_"=>target)),
    )?;
    Ok((email, ip, code, token))
}

#[pyfunction]
fn mail_validate_code<'py>(
    db: &Obj<'py>,
    row: &Obj<'py>,
    token: &Obj<'py>,
    code: &Obj<'py>,
    kind: &str,
    ip: &Obj<'py>,
    hooks: Four<'py>,
) -> PyResult<Option<i64>> {
    let (reserve, security, hmac, record) = hooks;
    let digest = row.get_item("digest")?;
    let left = reserve.call1((&digest,))?;
    let supplied = if token.is_none() {
        bridge_secret(&digest, code, &security, &hmac)?
    } else {
        security.call_method1("digest", (token.add(":")?.add(code)?,))?
    };
    if !hmac
        .call_method1("compare_digest", (supplied, row.get_item("secret_hash")?))?
        .is_truthy()?
    {
        record.call(
            (row.get_item("user_id")?, "login_code_fail"),
            Some(&obj!(db.py(),"detail"=>kind,"ip"=>ip)),
        )?;
        return Ok(Some(left.extract()?));
    }
    let consumed = if token.is_none() {
        mail_consume_bridge(db, &row.get_item("user_id")?, &digest)?
    } else {
        mail_consume(db, &digest)?
    };
    Ok((!consumed.is_truthy()?).then_some(0))
}

#[pyfunction]
fn mail_recovery_request<'py>(
    db: &Obj<'py>,
    data: &Obj<'py>,
    ip: &Obj<'py>,
    seconds: i64,
    hooks: (Obj<'py>, Obj<'py>, Obj<'py>),
) -> PyResult<Option<(Obj<'py>, Obj<'py>)>> {
    let (throttle, error, new) = hooks;
    throttle.call1(("forgot-ip", ip, 20, 900))?;
    let identity = data
        .call_method1("get", ("login", ""))?
        .call_method0("strip")?
        .call_method0("lower")?;
    throttle.call1(("forgot-identity", &identity, 3, 900))?;
    let row = mail_recovery_account(db, &identity)?;
    if !row.is_truthy()? {
        return Ok(None);
    }
    let uid = row.get_item("id")?;
    if let Err(err) = throttle.call1(("forgot-user", uid.str()?, 5, 900)) {
        if err.matches(db.py(), error)? {
            return Ok(None);
        }
        return Err(err);
    }
    let email = row.get_item("email")?;
    Ok(Some((new.call1((uid, "reset", &email, seconds))?, email)))
}

#[pyfunction]
fn mail_notice_moment<'py>(
    when: &Obj<'py>,
    timezone: &Obj<'py>,
    timestamp: &Obj<'py>,
    zone: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = when.py();
    let format = |tz: &Obj<'py>| -> PyResult<Obj<'py>> {
        let date = timestamp.call1((when, zone.call1((tz,))?))?;
        date.call_method1("strftime", ("%Y-%m-%d %H:%M ",))?.add(tz)
    };
    match format(timezone) {
        Err(err)
            if err.is_instance_of::<PyValueError>(py) || err.is_instance_of::<PyKeyError>(py) =>
        {
            format(&PyString::new(py, "UTC"))
        }
        result => result,
    }
}

#[pyfunction]
fn smtp_configured(config: &Obj<'_>, modes: &Obj<'_>) -> PyResult<bool> {
    Ok(config.call_method1("get", ("host",))?.is_truthy()?
        && config.call_method1("get", ("sender",))?.is_truthy()?
        && modes.contains(config.call_method1("get", ("tls",))?)?)
}

#[pyfunction]
fn smtp_transport<'py>(
    config: &Obj<'py>,
    modes: &Obj<'py>,
    smtp: &Obj<'py>,
    parse_ip: &Obj<'py>,
) -> PyResult<Transport<'py>> {
    let host = config.get_item("host")?;
    let mode = config.get_item("tls")?;
    if !host.is_truthy()? || !modes.contains(&mode)? {
        return Err(PyValueError::new_err("mail configuration"));
    }
    let transport = if mode.eq(modes.getattr("SSL")?)? {
        "SMTP_SSL"
    } else {
        "SMTP"
    };
    let address = config.call_method1("get", ("connect_ip", ""))?;
    let ip = if address.is_truthy()? {
        parse_ip.call1((address,))?.str()?.to_string()
    } else {
        String::new()
    };
    Ok((
        host,
        config.get_item("port")?,
        mode,
        smtp.getattr(transport)?,
        ip,
    ))
}

#[pyfunction]
fn smtp_message<'py>(
    config: &Obj<'py>,
    modes: &Obj<'py>,
    make: &Obj<'py>,
    recipient: &Obj<'py>,
    subject: &Obj<'py>,
    body: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    if !smtp_configured(config, modes)? {
        return Err(PyValueError::new_err("mail configuration"));
    }
    let message = make.call0()?;
    message.set_item("From", config.get_item("sender")?)?;
    message.set_item("To", recipient)?;
    message.set_item("Subject", subject)?;
    message.call_method1("set_content", (body,))?;
    Ok(message)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(mail_token_values, m)?)?;
    m.add_function(wrap_pyfunction!(mail_token_lookup, m)?)?;
    m.add_function(wrap_pyfunction!(mail_public_data, m)?)?;
    m.add_function(wrap_pyfunction!(mail_prepare_challenge, m)?)?;
    m.add_function(wrap_pyfunction!(mail_validate_code, m)?)?;
    m.add_function(wrap_pyfunction!(mail_recovery_request, m)?)?;
    m.add_function(wrap_pyfunction!(mail_notice_moment, m)?)?;
    m.add_function(wrap_pyfunction!(smtp_configured, m)?)?;
    m.add_function(wrap_pyfunction!(smtp_transport, m)?)?;
    m.add_function(wrap_pyfunction!(smtp_message, m)?)?;
    Ok(())
}
