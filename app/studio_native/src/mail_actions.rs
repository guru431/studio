//! Одноразовые ссылки: повторная сверка после SMTP и хеширования пароля.
use crate::async_task::{Io, Task, Value};
use crate::delivery_rules::mail_invite_body;
use crate::identity_records::{
    mail_current_address, mail_display_link, mail_recipient, mail_registered,
};
use crate::mail_invites::{Previous, invite_prepare, invite_publish};
use crate::mail_store::{mail_change, mail_invite_accept, mail_recover};
use crate::operator_input::login_ok;
use crate::sqlite::{Obj, write};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PySlice};

type Two<'py> = (Obj<'py>, Obj<'py>);
type Three<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Four<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type Five<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type Dict<'py> = Bound<'py, PyDict>;

fn error(http: &Obj<'_>, status: u16, code: &str, message: &str) -> PyResult<PyErr> {
    Ok(PyErr::from_value(http.call1((
        status,
        obj!(http.py(),"code"=>code,"message"=>message),
    ))?))
}

fn record_link(admin: i64, request: &Obj<'_>, auth: &Obj<'_>, record: &Obj<'_>) -> PyResult<()> {
    let details = obj!(request.py(),"digest"=>request.getattr("state")?.getattr("digest")?,"ip"=>auth.call_method1("client_ip",(request,))?);
    record.call((admin, "invite_link"), Some(&details))?;
    Ok(())
}

fn require_smtp(mail: &Obj<'_>) -> PyResult<()> {
    if !mail
        .call_method1("configured", (mail.call_method0("settings")?,))?
        .is_truthy()?
    {
        return Err(PyErr::from_value(mail.call_method0("unset")?));
    }
    Ok(())
}

#[pyfunction]
fn mail_invitation_mode<'py>(
    db: &Obj<'py>,
    body: &Obj<'py>,
    mail: &Obj<'py>,
    http: &Obj<'py>,
) -> PyResult<bool> {
    if mail_registered(db, &body.getattr("email")?)?.is_truthy()? {
        return Err(error(
            http,
            409,
            "email",
            "Пользователь с этой почтой уже есть",
        )?);
    }
    let manual = !body.getattr("password")?.is_none();
    if !manual {
        require_smtp(mail)?;
    }
    Ok(manual)
}

#[pyfunction]
pub(super) fn mail_test_recipient<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    seconds: u64,
    mail: &Obj<'py>,
    throttle: &Obj<'py>,
    http: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let email = mail_recipient(db, uid)?.get_item("email")?;
    if !email.is_truthy()? {
        return Err(error(http, 409, "email", "Сначала подтвердите почту")?);
    }
    require_smtp(mail)?;
    throttle.call1(("smtp-test", uid.str()?, 1, seconds))?;
    Ok(email)
}

#[pyfunction]
pub(super) fn mail_reset_input<'py>(
    request: &Obj<'py>,
    data: &Obj<'py>,
    check_only: bool,
    actions: Three<'py>,
) -> PyResult<Two<'py>> {
    let (auth, throttle, lookup) = actions;
    throttle.call1((
        "reset-ip",
        auth.call_method1("client_ip", (request,))?,
        20,
        900,
    ))?;
    let token = data.call_method1("get", ("token", ""))?;
    lookup.call1((&token, "reset"))?;
    let password = if check_only {
        request.py().None().into_bound(request.py())
    } else {
        let value = data.call_method1("get", ("password", ""))?;
        auth.call_method1("validate_new_password", (&value,))?;
        value
    };
    Ok((token, password))
}

#[pyfunction]
pub(super) fn mail_challenge_row<'py>(
    request: &Obj<'py>,
    data: &Obj<'py>,
    cookie: &Obj<'py>,
    actions: Four<'py>,
) -> PyResult<Obj<'py>> {
    let (ip, throttle, totp, check) = actions;
    let ip = ip.call1((request,))?;
    throttle.call1(("verify-code-ip", &ip, 30, 900))?;
    let token = request
        .getattr("cookies")?
        .call_method1("get", (cookie, ""))?;
    let code = data.call_method1("get", ("code", ""))?;
    if totp.call_method1("is_challenge", (&token,))?.is_truthy()? {
        totp.call_method1("check_challenge", (token, code, ip))
    } else {
        check.call((token, code), Some(&obj!(request.py(),"ip"=>ip)))
    }
}

#[pyfunction]
pub(super) fn mail_finish_challenge<'py>(
    request: &Obj<'py>,
    row: &Obj<'py>,
    cookie: &Obj<'py>,
    login: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = request.py();
    let target = row
        .get_item("next")?
        .get_item(PySlice::new(py, 1, isize::MAX, 1))?;
    let response = login.call(
        (row.get_item("user_id")?, request, target),
        Some(&obj!(py,"as_json"=>true)),
    )?;
    let policy = obj!(py,"path"=>"/","secure"=>true,"httponly"=>true,"samesite"=>"lax");
    response.call_method("delete_cookie", (cookie,), Some(&policy))?;
    Ok(response)
}

#[pyfunction]
fn mail_start_invitation<'py>(
    db: &Obj<'py>,
    body: &Obj<'py>,
    admin: i64,
    lifetime: f64,
    hooks: Five<'py>,
) -> PyResult<(Previous<'py>, Obj<'py>, Obj<'py>)> {
    let (throttle, security, now, random, links) = hooks;
    throttle.call1(("invite-admin", admin.to_string(), 30, 900))?;
    throttle.call1(("invite-email", body.getattr("email")?, 3, 900))?;
    let (token, previous) = invite_prepare(
        db,
        body,
        admin,
        &security.getattr("new_token")?,
        &now,
        &random,
        lifetime,
    )?;
    let urls = links.call1((&token,))?;
    Ok((previous, security.call_method1("digest", (token,))?, urls))
}

#[pyfunction]
fn mail_publish_invitation<'py>(
    db: &Obj<'py>,
    body: &Obj<'py>,
    admin: i64,
    request: &Obj<'py>,
    prepared: (Previous<'py>, Obj<'py>, Obj<'py>),
    limits: (bool, f64),
    hooks: Four<'py>,
) -> PyResult<Obj<'py>> {
    let (previous, digest, urls) = prepared;
    let (manual, lifetime) = limits;
    let (auth, invalid, invitation, record) = hooks;
    auth.call_method1("recheck", (request,))?;
    let Some(row) = invite_publish(db, body, admin, previous, &digest, manual, lifetime)? else {
        return Err(PyErr::from_value(invalid.call0()?));
    };
    let item = invitation.call1((row,))?;
    if manual {
        record_link(admin, request, &auth, &record)?;
        item.set_item("links", urls)?;
    }
    Ok(item)
}

#[pyfunction]
pub(super) fn mail_rotate_invite<'py>(
    db: &Obj<'py>,
    admin: i64,
    iid: &Obj<'py>,
    request: &Obj<'py>,
    lifetime: f64,
    hooks: Five<'py>,
) -> PyResult<Option<Dict<'py>>> {
    let (auth, security, clock, record, links) = hooks;
    auth.call_method1("recheck", (request,))?;
    let token = security.call_method0("new_token")?;
    let now = clock.call0()?;
    let expires = now.add(lifetime)?;
    if !mail_display_link(
        db,
        admin.into_pyobject(db.py())?.as_any(),
        &now,
        &expires,
        &security.call_method1("digest", (&token,))?,
        iid,
    )?
    .is_truthy()?
    {
        return Ok(None);
    }
    record_link(admin, request, &auth, &record)?;
    Ok(Some(
        obj!(db.py(),"links"=>links.call1((token,))?,"expires"=>expires),
    ))
}

#[pyfunction]
fn mail_accept_input<'py>(
    data: &Obj<'py>,
    request: &Obj<'py>,
    auth: &Obj<'py>,
    hooks: Three<'py>,
) -> PyResult<(Obj<'py>, String, Obj<'py>)> {
    let (throttle, lookup, http) = hooks;
    throttle.call1((
        "accept-ip",
        auth.call_method1("client_ip", (request,))?,
        20,
        900,
    ))?;
    let token = data.call_method1("get", ("token", ""))?;
    lookup.call1((&token,))?;
    let login = data
        .call_method1("get", ("login", ""))?
        .call_method0("strip")?
        .call_method0("lower")?
        .extract::<String>()?;
    let password = data.call_method1("get", ("password", ""))?;
    if !login_ok(&auth.getattr("LOGIN_RE")?.extract::<String>()?, &login)? {
        return Err(error(
            &http,
            422,
            "login",
            "Логин — 2–32 знака: латиница, цифры, . _ -",
        )?);
    }
    auth.call_method1("validate_new_password", (&password,))?;
    Ok((token, login, password))
}

#[pyfunction]
fn mail_accept_account<'py>(
    conn: &Obj<'py>,
    request: &Obj<'py>,
    input: Three<'py>,
    db: &Obj<'py>,
    hooks: Five<'py>,
) -> PyResult<()> {
    let (token, login, hashed) = input;
    let (lookup, now, record, ip, http) = hooks;
    let py = conn.py();
    let result = write(conn, false, || {
        let row = lookup.call1((token,))?;
        let uid = db.call_method1("next_user_id", (conn,))?.extract()?;
        let uid = mail_invite_accept(
            conn,
            &row,
            uid,
            &login,
            &hashed,
            &now,
            &db.getattr("DEFAULT_THEME")?,
        )?;
        let detail = if row.get_item("manual")?.is_truthy()? {
            "admin"
        } else {
            "mail"
        };
        record.call(
            (uid, "invite_accept"),
            Some(&obj!(py,"detail"=>detail,"ip"=>ip.call1((request,))?)),
        )?;
        Ok(())
    });
    match result {
        Err(e) if e.is_instance(py, &py.import("sqlite3")?.getattr("IntegrityError")?) => {
            Err(error(&http, 409, "taken", "Логин или почта уже заняты")?)
        }
        other => other,
    }
}

#[pyfunction]
fn mail_complete_reset<'py>(
    db: &Obj<'py>,
    request: &Obj<'py>,
    token: &Obj<'py>,
    hashed: &Obj<'py>,
    auth: &Obj<'py>,
    hooks: Four<'py>,
) -> PyResult<()> {
    let (lookup, now, invalid, record) = hooks;
    let (uid, digests) = write(db, true, || {
        let row = lookup.call1((token, "reset"))?;
        let Some(digests) = mail_recover(db, &row, now.call0()?.extract()?, hashed)? else {
            return Err(PyErr::from_value(invalid.call0()?));
        };
        let uid = row.get_item("user_id")?;
        record.call(
            (&uid, "password_recovery"),
            Some(&obj!(db.py(),"ip"=>auth.call_method1("client_ip",(request,))?)),
        )?;
        Ok((uid, digests))
    })?;
    auth.call_method1("forget_sessions", (uid, digests))?;
    Ok(())
}

#[pyfunction]
pub(super) fn mail_confirm_address<'py>(
    db: &Obj<'py>,
    request: &Obj<'py>,
    data: &Obj<'py>,
    auth: &Obj<'py>,
    hooks: Four<'py>,
) -> PyResult<Option<Two<'py>>> {
    let (lookup, invalid, record, http) = hooks;
    let py = db.py();
    let result = write(db, false, || {
        let row = lookup.call1((data.call_method1("get", ("token", ""))?, "email"))?;
        let uid = row.get_item("user_id")?;
        let state = request.getattr("state")?;
        if uid.ne(state.getattr("user")?.getattr("id")?)? {
            return Err(PyErr::from_value(invalid.call0()?));
        }
        let digest = state.getattr("digest")?;
        let digests = mail_change(db, uid.extract()?, &row.get_item("email")?, &digest)?;
        record.call(
            (&uid, "email_change"),
            Some(&obj!(py,"digest"=>digest,"ip"=>auth.call_method1("client_ip",(request,))?)),
        )?;
        Ok((row, uid, digests))
    });
    let (row, uid, digests) = match result {
        Err(e) if e.is_instance(py, &py.import("sqlite3")?.getattr("IntegrityError")?) => {
            return Err(error(&http, 409, "email", "Эта почта уже используется")?);
        }
        other => other?,
    };
    auth.call_method1("forget_sessions", (&uid, digests))?;
    let old = row.get_item("current_email")?;
    Ok((old.is_truthy()? && old.ne(row.get_item("email")?)?).then_some((uid, old)))
}

#[pyfunction]
fn mail_request_address<'py>(
    db: &Obj<'py>,
    uid: i64,
    email: &Obj<'py>,
    lifetime: f64,
    hooks: Four<'py>,
) -> PyResult<Obj<'py>> {
    let (ready, throttle, token, http) = hooks;
    ready.call0()?;
    // Занятость адреса проверяется только после списания попытки.
    throttle.call1(("email-user", uid.to_string(), 3, 900))?;
    if mail_registered(db, email)?.is_truthy()? {
        return Err(error(&http, 409, "email", "Эта почта уже используется")?);
    }
    token.call1((uid, "email", email, lifetime))
}

async fn confirm(io: &Io, request: &Value, uid: i64, body: &Value, reason: &str) -> PyResult<()> {
    io.wait(|py| {
        let digest = request.bind(py).getattr("state")?.getattr("digest")?;
        py.import("auth")?.call_method(
            "confirm_password",
            (uid, body.getattr(py, "password")?, reason),
            Some(&obj!(py,"digest"=>digest)),
        )
    })
    .await?;
    Ok(())
}

#[pyfunction]
fn mail_invite(request: Value, body: Value, admin: i64) -> Task {
    Task::new(move |io| async move {
        let manual = Python::attach(|py| {
            mail_invitation_mode(
                &py.import("state")?.getattr("DB")?,
                body.bind(py),
                py.import("account_mail")?.as_any(),
                &py.import("email_accounts")?.getattr("HTTPException")?,
            )
        })?;
        if manual {
            confirm(&io, &request, admin, &body, "ссылка приглашения").await?;
        }
        let (previous, digest, urls, lifetime) = Python::attach(|py| -> PyResult<_> {
            let a = py.import("email_accounts")?;
            if manual {
                a.getattr("auth")?.call_method1("recheck", (&request,))?;
            }
            let lifetime = a.getattr("INVITE_SEC")?.extract()?;
            let (previous, digest, urls) = mail_start_invitation(
                &py.import("state")?.getattr("DB")?,
                body.bind(py),
                admin,
                lifetime,
                (
                    a.getattr("throttle")?,
                    a.getattr("security")?,
                    a.getattr("clock")?.getattr("NOW")?,
                    a.getattr("secrets")?.getattr("token_hex")?,
                    a.getattr("invite_links")?,
                ),
            )?;
            Ok((
                previous.into_pyobject(py)?.unbind(),
                digest.unbind(),
                urls.unbind(),
                lifetime,
            ))
        })?;
        // Прежняя ссылка действует до успешной отправки и повторной проверки администратора.
        if !manual {
            io.wait(|py| {
                py.import("account_mail")?.call_method1(
                    "send_admin",
                    (
                        body.getattr(py, "email")?,
                        "Приглашение в Студию / Invitation to Studio",
                        mail_invite_body(urls.extract(py)?),
                    ),
                )
            })
            .await?;
        }
        Python::attach(|py| {
            let a = py.import("email_accounts")?;
            let item = mail_publish_invitation(
                &py.import("state")?.getattr("DB")?,
                body.bind(py),
                admin,
                request.bind(py),
                (
                    previous.bind(py).extract()?,
                    digest.into_bound(py),
                    urls.into_bound(py),
                ),
                (manual, lifetime),
                (
                    a.getattr("auth")?,
                    a.getattr("invalid_token")?,
                    a.getattr("invitation")?,
                    a.getattr("security_log")?.getattr("record")?,
                ),
            )?;
            Ok((manual, item).into_pyobject(py)?.into_any().unbind())
        })
    })
}

#[pyfunction]
fn mail_new_address(request: Value, uid: i64, body: Value) -> Task {
    Task::new(move |io| async move {
        Python::attach(|py| -> PyResult<()> {
            if mail_current_address(
                &py.import("state")?.getattr("DB")?,
                uid.into_pyobject(py)?.as_any(),
                &body.bind(py).getattr("email")?,
            )?
            .is_truthy()?
            {
                return Err(error(
                    &py.import("email_accounts")?.getattr("HTTPException")?,
                    409,
                    "same",
                    "Это и есть почта вашей учётки",
                )?);
            }
            Ok(())
        })?;
        confirm(&io, &request, uid, &body, "подтверждение почты").await?;
        let token = Python::attach(|py| {
            let a = py.import("email_accounts")?;
            mail_request_address(
                &py.import("state")?.getattr("DB")?,
                uid,
                &body.bind(py).getattr("email")?,
                a.getattr("RESET_SEC")?.extract()?,
                (
                    a.getattr("mail_ready")?,
                    a.getattr("throttle")?,
                    a.getattr("new_token")?,
                    a.getattr("HTTPException")?,
                ),
            )
            .map(Bound::unbind)
        })?;
        let sent=io.wait(|py|{
            let a=py.import("email_accounts")?;
            let origin=a.getattr("auth")?.call_method1("request_origin",(request,))?;
            let url=a.call_method1("mail_link",("verify",&token,origin))?;
            let text=format!("Подтвердите адрес почты для своей учётной записи. Ссылка действует 30 минут; откройте её в браузере, где вошли в Студию.\nConfirm the email address of your account. The link is valid for 30 minutes; open it in the browser where you are signed in to Studio.\n\n{url}");
            a.getattr("account_mail")?.call_method1("send",(body.getattr(py,"email")?,"Студия: подтвердите почту / Studio: confirm your email",text))
        }).await;
        Python::attach(|py| {
            if let Err(e) = sent {
                let a = py.import("email_accounts")?;
                a.call_method1("delete_token", (token,))?;
                if e.is_instance(py, &a.getattr("HTTPException")?) {
                    a.call_method1("refund", ("email-user", uid.to_string()))?;
                }
                return Err(e);
            }
            Ok(
                obj!(py,"message"=>"Письмо отправлено. Откройте ссылку в этом браузере.")
                    .into_any()
                    .unbind(),
            )
        })
    })
}

#[pyfunction]
fn mail_set_password(request: Value, invite: bool) -> Task {
    Task::new(move |io| async move {
        let data = io
            .wait(|py| {
                py.import("email_accounts")?
                    .call_method1("public_data", (&request,))
            })
            .await?;
        let (token, login, password) = Python::attach(|py| -> PyResult<_> {
            let a = py.import("email_accounts")?;
            let auth = a.getattr("auth")?;
            let throttle = a.getattr("throttle")?;
            let data = data.into_bound(py);
            if invite {
                let (token, login, password) = mail_accept_input(
                    &data,
                    request.bind(py),
                    &auth,
                    (
                        throttle,
                        a.getattr("invite_row")?,
                        a.getattr("HTTPException")?,
                    ),
                )?;
                Ok((token.unbind(), Some(login), password.unbind()))
            } else {
                let (token, password) = mail_reset_input(
                    request.bind(py),
                    &data,
                    false,
                    (auth, throttle, a.getattr("token_row")?),
                )?;
                Ok((token.unbind(), None, password.unbind()))
            }
        })?;
        let hash = io
            .wait(|py| {
                py.import("asyncio")?.call_method1(
                    "to_thread",
                    (py.import("security")?.getattr("hash_password")?, password),
                )
            })
            .await?;
        Python::attach(|py| {
            let a = py.import("email_accounts")?;
            let db = py.import("state")?.getattr("DB")?;
            let now = py.import("clock")?.getattr("NOW")?;
            let record = py.import("security_log")?.getattr("record")?;
            let auth = py.import("auth")?;
            if let Some(name) = login {
                mail_accept_account(
                    &db,
                    request.bind(py),
                    (
                        token.into_bound(py),
                        name.into_pyobject(py)?.into_any(),
                        hash.into_bound(py),
                    ),
                    py.import("db")?.as_any(),
                    (
                        a.getattr("invite_row")?,
                        now,
                        record,
                        auth.getattr("client_ip")?,
                        a.getattr("HTTPException")?,
                    ),
                )?;
            } else {
                mail_complete_reset(
                    &db,
                    request.bind(py),
                    token.bind(py),
                    hash.bind(py),
                    &auth,
                    (
                        a.getattr("token_row")?,
                        now,
                        a.getattr("invalid_token")?,
                        record,
                    ),
                )?;
            }
            Ok(obj!(py,"ok"=>true).into_any().unbind())
        })
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(mail_invite, m)?)?;
    m.add_function(wrap_pyfunction!(mail_new_address, m)?)?;
    m.add_function(wrap_pyfunction!(mail_set_password, m)?)?;
    m.add_function(wrap_pyfunction!(mail_invitation_mode, m)?)?;
    m.add_function(wrap_pyfunction!(mail_test_recipient, m)?)?;
    m.add_function(wrap_pyfunction!(mail_reset_input, m)?)?;
    m.add_function(wrap_pyfunction!(mail_challenge_row, m)?)?;
    m.add_function(wrap_pyfunction!(mail_finish_challenge, m)?)?;
    m.add_function(wrap_pyfunction!(mail_start_invitation, m)?)?;
    m.add_function(wrap_pyfunction!(mail_publish_invitation, m)?)?;
    m.add_function(wrap_pyfunction!(mail_rotate_invite, m)?)?;
    m.add_function(wrap_pyfunction!(mail_accept_input, m)?)?;
    m.add_function(wrap_pyfunction!(mail_accept_account, m)?)?;
    m.add_function(wrap_pyfunction!(mail_complete_reset, m)?)?;
    m.add_function(wrap_pyfunction!(mail_confirm_address, m)?)?;
    m.add_function(wrap_pyfunction!(mail_request_address, m)?)?;
    Ok(())
}
