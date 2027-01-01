//! Почтовые коды и одноразовые ссылки. Сравнение и HMAC выполняет стандартная библиотека.
use crate::async_task::{Task, Value};
use crate::{
    agent_json::json_decode,
    delivery_rules::mail_public_fields,
    device_settings::mail_code_setting,
    identity_records::{
        mail_consume, mail_consume_bridge, mail_notice_account, mail_recipient,
        mail_recovery_account,
    },
    mail_forms::mail_login_notice,
    mail_store::mail_token_record,
    sqlite::Obj,
};
use pyo3::exceptions::PyOSError;
use pyo3::exceptions::{PyKeyError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyString};

type Four<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type Five<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type Pair<'py> = (Obj<'py>, Obj<'py>);
type UserAgent<'a> = (Option<&'a str>, Option<&'a str>, Option<&'a str>);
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
pub(super) fn mail_token_values<'py>(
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
pub(super) fn mail_token_lookup<'py>(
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
pub(super) fn mail_read_form<'py>(raw: &Obj<'py>, http: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = raw.py();
    if raw.is_none() {
        return Err(PyErr::from_value(http.call1((
            413,
            obj!(py,"code"=>"too_long","message"=>"Слишком длинный запрос"),
        ))?));
    }
    if let Some(data) = mail_public_data(raw)? {
        return Ok(data);
    }
    Err(PyErr::from_value(http.call1((
        422,
        obj!(py,"code"=>"invalid","message"=>"Неверные данные запроса"),
    ))?))
}

#[pyfunction]
pub(super) fn mail_verify_attempt<'py>(
    db: &Obj<'py>,
    row: &Obj<'py>,
    token: &Obj<'py>,
    code: &Obj<'py>,
    kind: (&str, Obj<'py>),
    hooks: Four<'py>,
    errors: Pair<'py>,
) -> PyResult<()> {
    if let Some(left) = mail_validate_code(db, row, token, code, kind.0, &kind.1, hooks)? {
        if left > 0 {
            let detail = obj!(db.py(),"code"=>"wrong_code","message"=>"Неверный код","left"=>left);
            return Err(PyErr::from_value(errors.0.call1((400, detail))?));
        }
        return Err(PyErr::from_value(errors.1.call0()?));
    }
    Ok(())
}

#[pyfunction]
pub(super) fn mail_toggle_codes<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    request: &Obj<'py>,
    enabled: bool,
    actions: Four<'py>,
) -> PyResult<Bound<'py, PyDict>> {
    let (has_email, record, ip, exception) = actions;
    if !has_email.call1((uid,))?.is_truthy()? {
        let detail = obj!(db.py(),"code"=>"email","message"=>"Сначала подтвердите почту");
        return Err(PyErr::from_value(exception.call1((409, detail))?));
    }
    mail_code_setting(db, uid, enabled)?;
    let kind = if enabled {
        "email_codes_on"
    } else {
        "email_codes_off"
    };
    let audit = obj!(db.py(),"digest"=>request.getattr("state")?.getattr("digest")?,"ip"=>ip.call1((request,))?);
    record.call((uid, kind), Some(&audit))?;
    Ok(obj!(db.py(),"enabled"=>enabled))
}

#[pyfunction]
fn mail_login_message<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    when: &Obj<'py>,
    user_agent: UserAgent<'_>,
    ip: &str,
    calendar: Pair<'py>,
) -> PyResult<Option<(Obj<'py>, String)>> {
    let row = mail_notice_account(db, uid)?;
    if row.is_none() || !row.get_item("email")?.is_truthy()? {
        return Ok(None);
    }
    let moment = mail_notice_moment(when, &row.get_item("timezone")?, &calendar.0, &calendar.1)?;
    let text = mail_login_notice(
        moment.extract()?,
        user_agent.0,
        user_agent.1,
        user_agent.2,
        ip,
    );
    Ok(Some((row.get_item("email")?, text)))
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
pub(super) fn mail_recovery_request<'py>(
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
pub(super) fn smtp_configured(config: &Obj<'_>, modes: &Obj<'_>) -> PyResult<bool> {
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
pub(super) fn smtp_message<'py>(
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

#[pyfunction]
fn mail_login_code(uid: Value, request: Value, target: Value, kind: String) -> Task {
    Task::new(move |io| async move {
        let (email, ip, code, token) = Python::attach(|py| -> PyResult<_> {
            let a = py.import("email_accounts")?;
            let (email, ip, code, token) = mail_prepare_challenge(
                &py.import("state")?.getattr("DB")?,
                uid.bind(py),
                request.bind(py),
                &kind,
                target.bind(py),
                a.getattr("CODE_SEC")?.extract()?,
                (
                    a.getattr("mail_ready")?,
                    a.getattr("auth")?.getattr("client_ip")?,
                    a.getattr("throttle")?,
                    a.getattr("secrets")?.getattr("randbelow")?,
                    a.getattr("new_token")?,
                ),
            )?;
            Ok((email.unbind(), ip.unbind(), code, token.unbind()))
        })?;
        let sent=io.wait(|py|{
            let text=format!("Код входа действует 10 минут. Никому его не сообщайте.\nThe sign-in code is valid for 10 minutes. Do not share it with anyone.\n\n{code}");
            py.import("account_mail")?.call_method1("send",(email,"Студия: код входа / Studio: sign-in code",text))
        }).await;
        Python::attach(|py| {
            let a = py.import("email_accounts")?;
            // При отказе SMTP возвращаем обе попытки. При отмене или устаревшем состоянии
            // учётки код тоже должен исчезнуть, но попытки остаются потраченными.
            let validate = || -> PyResult<()> {
                if let Err(e) = sent {
                    if e.is_instance(py, &a.getattr("HTTPException")?) {
                        a.call_method1("refund", ("code-user", uid.bind(py).str()?))?;
                        a.call_method1("refund", ("code-ip", &ip))?;
                    }
                    return Err(e);
                }
                a.call_method1("token_row", (&token, &kind))?;
                Ok(())
            };
            if let Err(e) = validate() {
                a.call_method1("delete_token", (&token,))?;
                return Err(e);
            }
            a.getattr("security_log")?.call_method(
                "record",
                (uid, "login_code_sent"),
                Some(&obj!(py,"detail"=>kind,"ip"=>ip)),
            )?;
            Ok(token)
        })
    })
}

#[pyfunction]
fn mail_deliver(recipient: Value, subject: Value, body: Value) -> Task {
    Task::new(move |io| async move {
        let (settings, ready) = Python::attach(|py| -> PyResult<_> {
            let mail = py.import("account_mail")?;
            let config = mail.call_method0("settings")?;
            let ready = mail.call_method1("configured", (&config,))?.is_truthy()?;
            Ok((config.unbind(), ready))
        })?;
        let sent = if ready {
            io.wait(|py| {
                py.import("asyncio")?.call_method1(
                    "to_thread",
                    (
                        py.import("account_mail")?.getattr("_send")?,
                        recipient,
                        subject,
                        body,
                        &settings,
                    ),
                )
            })
            .await
            .map(drop)
        } else {
            Ok(())
        };
        Python::attach(|py| {
            let mail = py.import("account_mail")?;
            let (code, message) = match sent {
                Ok(()) if !ready => ("smtp_unset", "account email: not configured"),
                Err(e)
                    if e.is_instance_of::<PyOSError>(py)
                        || e.is_instance_of::<PyValueError>(py) =>
                {
                    ("mail", "account email: delivery failed")
                }
                Err(e) => return Err(e),
                Ok(()) => {
                    mail.call_method1("_record_delivery", (settings, "ok"))?;
                    return Ok(py.None());
                }
            };
            mail.call_method1("_record_delivery", (settings, code))?;
            mail.getattr("log")?.call_method1("warning", (message,))?;
            let detail = obj!(py,"code"=>code,"message"=>mail.getattr("FAILED_MESSAGE")?);
            Err(PyErr::from_value(
                mail.call_method1("HTTPException", (503, detail))?,
            ))
        })
    })
}

#[pyfunction]
fn mail_login_notice_send(
    uid: Value,
    when: Value,
    agent: (Option<String>, Option<String>, Option<String>),
    ip: String,
) -> Task {
    Task::new(move |io| async move {
        let notice = Python::attach(|py| {
            let a = py.import("email_accounts")?;
            mail_login_message(
                &py.import("state")?.getattr("DB")?,
                uid.bind(py),
                when.bind(py),
                (agent.0.as_deref(), agent.1.as_deref(), agent.2.as_deref()),
                &ip,
                (
                    a.getattr("datetime")?.getattr("fromtimestamp")?,
                    a.getattr("ZoneInfo")?,
                ),
            )
            .map(|pair| pair.map(|(email, text)| (email.unbind(), text)))
        })?;
        if let Some((email, text)) = notice {
            let sent = io
                .wait(|py| {
                    py.import("account_mail")?.call_method1(
                        "send",
                        (email, "Студия: новый вход / Studio: new sign-in", text),
                    )
                })
                .await;
            if let Err(e) = sent {
                Python::attach(|py| {
                    let a = py.import("email_accounts")?;
                    if !e.is_instance(py, &a.getattr("HTTPException")?) {
                        return Err(e);
                    }
                    let code = e
                        .value(py)
                        .getattr("detail")?
                        .call_method1("get", ("code",))?;
                    a.getattr("log")?.call_method1(
                        "warning",
                        (
                            "account email: login notice for user %d failed (%s)",
                            uid,
                            code,
                        ),
                    )?;
                    Ok(())
                })?;
            }
        }
        Ok(Python::attach(|py| py.None()))
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(mail_login_code, m)?)?;
    m.add_function(wrap_pyfunction!(mail_deliver, m)?)?;
    m.add_function(wrap_pyfunction!(mail_login_notice_send, m)?)?;
    m.add_function(wrap_pyfunction!(mail_read_form, m)?)?;
    m.add_function(wrap_pyfunction!(mail_verify_attempt, m)?)?;
    m.add_function(wrap_pyfunction!(mail_toggle_codes, m)?)?;
    m.add_function(wrap_pyfunction!(mail_login_message, m)?)?;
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
