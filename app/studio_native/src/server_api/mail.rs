//! Одноразовые ссылки, лимиты писем и коды входа.
use super::{Dict, db, http, now, reject, uid};
use crate::{
    async_task::{Task, Value},
    delivery_rules::mail_invite_links,
    identity_records::{
        mail_active_invitation, mail_cancel_invitations, mail_consume, mail_invitation_rows,
        mail_recipient, mail_refund, mail_set_notice,
    },
    mail_actions::mail_finish_challenge,
    mail_forms::{email_address, mail_invitation, mail_invitations},
    mail_invites::{invite_comment, invite_revoke, issue_token},
    mail_store::{mail_bridge_record, mail_code_attempt, mail_reserve, notice_due},
    mail_workflow::{mail_read_form, mail_token_lookup, mail_token_values, mail_verify_attempt},
    sqlite::Obj,
};
use pyo3::prelude::*;
use pyo3::types::PyDict;

fn accounts(py: Python<'_>) -> PyResult<Bound<'_, PyModule>> {
    py.import("email_accounts")
}
fn clock(py: Python<'_>) -> PyResult<Obj<'_>> {
    py.import("clock")?.getattr("NOW")
}
fn attempts(py: Python<'_>) -> PyResult<i64> {
    accounts(py)?.getattr("CODE_ATTEMPTS")?.extract()
}
fn digest<'py>(token: &Obj<'py>) -> PyResult<Obj<'py>> {
    token
        .py()
        .import("security")?
        .call_method1("digest", (token,))
}

#[pyfunction]
fn mail_checked_address(value: &Obj<'_>) -> PyResult<String> {
    if let Some(address) = email_address(value)? {
        return Ok(address);
    }
    let m = accounts(value.py())?;
    Err(PyErr::from_value(
        m.call_method1("BadEmail", (m.getattr("BAD_EMAIL")?,))?,
    ))
}

#[pyfunction]
fn mail_has_address(uid: &Obj<'_>) -> PyResult<bool> {
    let row = mail_recipient(&db(uid.py())?, uid)?;
    Ok(row.is_truthy()? && row.get_item(0)?.is_truthy()?)
}

fn bucket<'py>(py: Python<'py>, scope: &str, value: &str) -> PyResult<Obj<'py>> {
    py.import("security")?
        .call_method1("digest", (format!("{scope}:{value}"),))
}

#[pyfunction(signature=(scope,value,maximum,seconds,cost=1))]
fn mail_throttle(
    py: Python<'_>,
    scope: &str,
    value: &str,
    maximum: i64,
    seconds: f64,
    cost: i64,
) -> PyResult<()> {
    let m = accounts(py)?;
    let timestamp = now(py)?.extract()?;
    let key = bucket(py, scope, value)?;
    let (last, allowed) = mail_reserve(
        &db(py)?,
        timestamp,
        m.getattr("LIMITS_PRUNED_AT")?.extract()?,
        &key,
        cost,
        seconds,
        maximum,
    )?;
    m.setattr("LIMITS_PRUNED_AT", last)?;
    if !allowed {
        return reject(
            py,
            429,
            "locked",
            "Слишком много запросов. Попробуйте позже.",
        );
    }
    Ok(())
}

#[pyfunction]
fn mail_return_attempt(py: Python<'_>, scope: &str, value: &str) -> PyResult<()> {
    mail_refund(&db(py)?, &bucket(py, scope, value)?)
}

#[pyfunction(signature=(request,count=1))]
fn mail_recipient_limits(request: &Obj<'_>, count: i64) -> PyResult<()> {
    let py = request.py();
    let throttle = accounts(py)?.getattr("throttle")?;
    throttle.call1(("recipient-user", uid(request)?.str()?, 100, 900, count))?;
    throttle.call1((
        "recipient-ip",
        py.import("auth")?.call_method1("client_ip", (request,))?,
        300,
        900,
        count,
    ))?;
    Ok(())
}

fn configured(py: Python<'_>) -> PyResult<bool> {
    let mail = py.import("account_mail")?;
    mail.call_method1("configured", (mail.call_method0("settings")?,))?
        .is_truthy()
}

#[pyfunction]
fn mail_require_transport(py: Python<'_>) -> PyResult<()> {
    if !configured(py)? {
        return reject(
            py,
            503,
            "smtp_unset",
            py.import("account_mail")?
                .getattr("FAILED_MESSAGE")?
                .extract()?,
        );
    }
    Ok(())
}

fn required<T>(py: Python<'_>, result: Option<T>) -> PyResult<T> {
    match result {
        Some(value) => Ok(value),
        None => Err(PyErr::from_value(
            accounts(py)?.call_method0("invalid_token")?,
        )),
    }
}

#[pyfunction(signature=(uid,kind,email,seconds,*,code=None,next_=""))]
fn mail_new_token<'py>(
    uid: i64,
    kind: &str,
    email: &Obj<'py>,
    seconds: f64,
    code: Option<Value>,
    next_: &str,
) -> PyResult<Obj<'py>> {
    let py = email.py();
    let token = issue_token(
        &db(py)?,
        uid,
        kind,
        email,
        (now(py)?.extract()?, seconds),
        |password| {
            Ok(mail_token_values(
                &password,
                kind,
                code.unwrap_or_else(|| py.None()).bind(py),
                py.import("security")?.as_any(),
                py.import("hmac")?.as_any(),
            )?
            .into_pyobject(py)?
            .into_any())
        },
        || py.import("auth")?.call_method1("login_target", (next_,)),
    )?;
    required(py, token)
}

#[pyfunction]
fn mail_token_row<'py>(token: &Obj<'py>, kind: &str) -> PyResult<Obj<'py>> {
    let py = token.py();
    required(
        py,
        mail_token_lookup(
            &db(py)?,
            token,
            kind,
            &clock(py)?,
            attempts(py)?,
            &py.import("security")?.getattr("digest")?,
            &py.import("totp")?.getattr("enabled")?,
        )?,
    )
}

#[pyfunction]
fn mail_delete_token(token: &Obj<'_>) -> PyResult<()> {
    mail_consume(&db(token.py())?, &digest(token)?)?;
    Ok(())
}

#[pyfunction]
fn mail_use_attempt(digest: &Obj<'_>) -> PyResult<i64> {
    let py = digest.py();
    required(
        py,
        mail_code_attempt(&db(py)?, digest, attempts(py)?, now(py)?.extract()?)?,
    )
}

#[pyfunction]
fn mail_public_form(request: Value) -> Task {
    Task::new(move |io| async move {
        let body = io
            .wait(|py| {
                let auth = py.import("auth")?;
                if auth
                    .call_method1("foreign_origin", (&request,))?
                    .is_truthy()?
                {
                    return reject(py, 403, "origin", "Запрос пришёл с чужого сайта");
                }
                auth.call_method1("small_body", (request, auth.getattr("LOGIN_BODY_MAX")?))
            })
            .await?;
        Python::attach(|py| mail_read_form(body.bind(py), &http(py)?).map(Bound::unbind))
    })
}

#[pyfunction(signature=(kind,token,origin=None))]
fn mail_account_link(
    py: Python<'_>,
    kind: &str,
    token: &str,
    origin: Option<&str>,
) -> PyResult<String> {
    let base = match origin {
        Some(s) if !s.is_empty() => s.to_owned(),
        _ => py
            .import("state")?
            .getattr("CFG")?
            .getattr("origin")?
            .extract::<&str>()?
            .trim_end_matches('/')
            .to_owned(),
    };
    Ok(format!("{base}/account/{kind}#{token}"))
}

#[pyfunction]
fn mail_current_link(
    py: Python<'_>,
    kind: &str,
    token: &str,
    requested_origin: Option<&str>,
) -> PyResult<String> {
    let site = py.import("site_https")?.call_method0("origin")?;
    let base = site
        .extract::<Option<&str>>()?
        .filter(|s| !s.is_empty())
        .or(requested_origin);
    mail_account_link(py, kind, token, base)
}

#[pyfunction]
fn mail_confirm_code<'py>(
    row: &Obj<'py>,
    token: &Obj<'py>,
    code: &Obj<'py>,
    kind: &str,
    ip: Obj<'py>,
) -> PyResult<()> {
    let py = row.py();
    let m = accounts(py)?;
    mail_verify_attempt(
        &db(py)?,
        row,
        token,
        code,
        (kind, ip),
        (
            m.getattr("reserve_code_attempt")?,
            py.import("security")?.into_any(),
            py.import("hmac")?.into_any(),
            py.import("security_log")?.getattr("record")?,
        ),
        (http(py)?, m.getattr("invalid_token")?),
    )
}

#[pyfunction(signature=(token,code,kind="login",*,ip=None))]
fn mail_check_login_code<'py>(
    token: &Obj<'py>,
    code: &Obj<'py>,
    kind: &str,
    ip: Option<Value>,
) -> PyResult<Obj<'py>> {
    let py = token.py();
    let row = mail_token_row(token, kind)?;
    mail_confirm_code(
        &row,
        token,
        code,
        kind,
        ip.unwrap_or_else(|| py.None()).into_bound(py),
    )?;
    Ok(row)
}

#[pyfunction(signature=(uid,code,*,ip=None))]
fn mail_check_bridge_code(uid: i64, code: &Obj<'_>, ip: Option<Value>) -> PyResult<()> {
    let py = code.py();
    let row = required(
        py,
        mail_bridge_record(
            &db(py)?,
            uid,
            &clock(py)?,
            attempts(py)?,
            &py.import("security")?.getattr("digest")?,
        )?,
    )?;
    mail_confirm_code(
        &row,
        py.None().bind(py),
        code,
        "bridge",
        ip.unwrap_or_else(|| py.None()).into_bound(py),
    )
}

#[pyfunction]
fn mail_account_page<'py>(py: Python<'py>, screen: &str) -> PyResult<Obj<'py>> {
    if !matches!(
        screen,
        "invite" | "forgot" | "reset" | "code" | "totp" | "email" | "verify"
    ) {
        return Err(PyErr::from_value(http(py)?.call1((404,))?));
    }
    let m = accounts(py)?;
    m.call_method(
        "HTMLResponse",
        (py.import("auth")?.call_method1("page", ("account.html",))?,),
        Some(&obj!(py,"headers"=>m.getattr("PUBLIC_HEADERS")?)),
    )
}

#[pyfunction]
fn mail_invitation_info<'py>(row: &Obj<'py>) -> PyResult<Dict<'py>> {
    mail_invitation(row, &clock(row.py())?)
}

#[pyfunction]
fn mail_list_invites(py: Python<'_>) -> PyResult<Dict<'_>> {
    let rows = mail_invitation_rows(&db(py)?)?;
    Ok(obj!(py,"items"=>mail_invitations(&rows,&clock(py)?)?))
}

#[pyfunction]
fn mail_invitation_links(py: Python<'_>, token: &str) -> PyResult<Vec<String>> {
    let cfg = py.import("state")?.getattr("CFG")?;
    Ok(mail_invite_links(
        token,
        py.import("site_https")?.call_method0("origin")?.extract()?,
        cfg.getattr("origin")?.extract()?,
        cfg.getattr("alternate_origin")?.extract()?,
    ))
}

#[pyfunction]
fn mail_edit_invite<'py>(iid: &Obj<'py>, body: &Obj<'py>) -> PyResult<Dict<'py>> {
    let py = iid.py();
    match invite_comment(&db(py)?, iid, &body.getattr("comment")?)? {
        Some(row) => mail_invitation_info(&row),
        None => Err(PyErr::from_value(http(py)?.call1((404,))?)),
    }
}

#[pyfunction]
fn mail_revoke_invite(iid: &Obj<'_>) -> PyResult<()> {
    let py = iid.py();
    if !invite_revoke(&db(py)?, iid, now(py)?.extract()?)? {
        return reject(py, 409, "accepted", "Приглашение уже принято или удалено");
    }
    Ok(())
}

#[pyfunction]
fn mail_revoke_by(uid: &Obj<'_>) -> PyResult<()> {
    mail_cancel_invitations(&db(uid.py())?, &now(uid.py())?, uid)
}

#[pyfunction]
fn mail_invitation_row<'py>(token: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = token.py();
    let row = mail_active_invitation(&db(py)?, &digest(token)?, &now(py)?)?;
    required(py, (!row.is_none()).then_some(row))
}

#[pyfunction]
fn mail_end_challenge<'py>(request: &Obj<'py>, row: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = request.py();
    mail_finish_challenge(
        request,
        row,
        &accounts(py)?.getattr("CHALLENGE_COOKIE")?,
        &py.import("auth")?.getattr("finish_login")?,
    )
}

#[pyfunction]
fn mail_update_notice<'py>(request: &Obj<'py>, enabled: bool) -> PyResult<Dict<'py>> {
    let py = request.py();
    mail_set_notice(
        &db(py)?,
        i32::from(enabled).into_pyobject(py)?.as_any(),
        &uid(request)?,
    )?;
    Ok(obj!(py,"enabled"=>enabled))
}

#[pyfunction]
fn mail_should_notify(
    uid: &Obj<'_>,
    device: &Obj<'_>,
    browser: &Obj<'_>,
    ip: &Obj<'_>,
) -> PyResult<bool> {
    let py = uid.py();
    notice_due(
        &db(py)?,
        uid,
        device,
        browser,
        ip,
        || configured(py),
        || now(py)?.sub(accounts(py)?.getattr("LOGIN_NOTICE_SEC")?),
    )
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    functions!(
        m,
        mail_checked_address,
        mail_has_address,
        mail_throttle,
        mail_return_attempt,
        mail_recipient_limits,
        mail_require_transport,
        mail_new_token,
        mail_token_row,
        mail_delete_token,
        mail_use_attempt,
        mail_public_form,
        mail_account_link,
        mail_current_link,
        mail_confirm_code,
        mail_check_login_code,
        mail_check_bridge_code,
        mail_account_page,
        mail_invitation_info,
        mail_list_invites,
        mail_invitation_links,
        mail_edit_invite,
        mail_revoke_invite,
        mail_revoke_by,
        mail_invitation_row,
        mail_end_challenge,
        mail_update_notice,
        mail_should_notify
    )
}
