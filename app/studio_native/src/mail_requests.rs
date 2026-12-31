//! Публичные формы почты и защищённые операции владельца.
//! Запрос восстановления не подтверждает существование учётной записи.
use crate::{
    async_task::{Io, Task, Value},
    mail_actions::{
        mail_challenge_row, mail_confirm_address, mail_reset_input, mail_rotate_invite,
        mail_test_recipient,
    },
    mail_workflow::{mail_recovery_request, mail_toggle_codes},
    sqlite::Obj,
};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PySlice};

fn accounts(py: Python<'_>) -> PyResult<Bound<'_, PyModule>> {
    py.import("email_accounts")
}
fn db(py: Python<'_>) -> PyResult<Obj<'_>> {
    py.import("state")?.getattr("DB")
}
async fn public(io: &Io, request: &Value) -> PyResult<Value> {
    io.wait(|py| accounts(py)?.call_method1("public_data", (request,)))
        .await
}

#[pyfunction]
fn mail_check_link(request: Value, invitation: bool) -> Task {
    Task::new(move |io| async move {
        let data = public(&io, &request).await?;
        Python::attach(|py| {
            let m = accounts(py)?;
            let auth = m.getattr("auth")?;
            if invitation {
                let ip = auth.call_method1("client_ip", (request,))?;
                m.call_method1("throttle", ("link-ip", ip, 60, 900))?;
                let row = m.call_method1(
                    "invite_row",
                    (data.bind(py).call_method1("get", ("token", ""))?,),
                )?;
                return Ok(obj!(py,"email"=>row.get_item("email")?).into_any().unbind());
            }
            mail_reset_input(
                request.bind(py),
                data.bind(py),
                true,
                (auth, m.getattr("throttle")?, m.getattr("token_row")?),
            )?;
            Ok(obj!(py,"ok"=>true).into_any().unbind())
        })
    })
}

#[pyfunction]
fn mail_forgot_password(request: Value, tasks: Value) -> Task {
    Task::new(move |io| async move {
        let data = public(&io, &request).await?;
        Python::attach(|py| {
            let m = accounts(py)?;
            let auth = m.getattr("auth")?;
            let ip = auth.call_method1("client_ip", (&request,))?;
            let actions = (
                m.getattr("throttle")?,
                m.getattr("HTTPException")?,
                m.getattr("new_token")?,
            );
            if let Some((token, address)) = mail_recovery_request(
                &db(py)?,
                data.bind(py),
                &ip,
                m.getattr("RESET_SEC")?.extract()?,
                actions,
            )? {
                tasks.call_method1(
                    py,
                    "add_task",
                    (
                        m.getattr("recovery_mail")?,
                        token,
                        address,
                        auth.call_method1("request_origin", (request,))?,
                    ),
                )?;
            }
            Ok(obj!(py,"message"=>"Если учётная запись найдена, на её почту отправлена ссылка восстановления.").into_any().unbind())
        })
    })
}

#[pyfunction]
fn mail_send_recovery(token: Value, email: Value, origin: Value, admin: bool) -> Task {
    Task::new(move |io| async move {
        let sent=io.wait(|py|{
            let m=accounts(py)?;
            let link=m.call_method1("mail_link",("reset",&token,origin))?;
            let content=concat!("Чтобы задать новый пароль, откройте одноразовую ссылку, она действует 30 минут.",
                " Если вы не запрашивали её, проигнорируйте письмо.\n",
                "To set a new password, open this one-time link, valid for 30 minutes.",
                " If you did not request it, ignore this email.\n\n");
            let body=content.into_pyobject(py)?.as_any().add(link)?;
            m.getattr("account_mail")?.call_method1(if admin{"send_admin"}else{"send"},(email,"Студия: восстановление пароля / Studio: password recovery",body))
        }).await;
        Python::attach(|py| {
            if let Err(e) = sent {
                let m = accounts(py)?;
                if !e.is_instance(py, &m.getattr("HTTPException")?) {
                    return Err(e);
                }
                m.call_method1("delete_token", (token,))?;
                if admin {
                    return Err(e);
                }
            }
            Ok(py.None())
        })
    })
}

#[pyfunction]
fn mail_complete_login(request: Value) -> Task {
    Task::new(move |io| async move {
        let data = public(&io, &request).await?;
        Python::attach(|py| {
            let m = accounts(py)?;
            let row = mail_challenge_row(
                request.bind(py),
                data.bind(py),
                &m.getattr("CHALLENGE_COOKIE")?,
                (
                    m.getattr("auth")?.getattr("client_ip")?,
                    m.getattr("throttle")?,
                    py.import("totp")?.into_any(),
                    m.getattr("check_code")?,
                ),
            )?;
            Ok(m.call_method1("finish_challenge", (request, row))?.unbind())
        })
    })
}

#[pyfunction]
fn mail_resend_code(request: Value) -> Task {
    Task::new(move |io| async move {
        public(&io, &request).await?;
        let (old, uid, next) = Python::attach(|py| -> PyResult<_> {
            let m = accounts(py)?;
            let ip = m.getattr("auth")?.call_method1("client_ip", (&request,))?;
            m.call_method1("throttle", ("verify-code-ip", ip, 30, 900))?;
            let old = request
                .bind(py)
                .getattr("cookies")?
                .call_method1("get", (m.getattr("CHALLENGE_COOKIE")?, ""))?;
            let row = m.call_method1("token_row", (&old, "login"))?;
            let next = row
                .get_item("next")?
                .get_item(PySlice::new(py, 1, isize::MAX, 1))?;
            Ok((
                old.unbind(),
                row.get_item("user_id")?.unbind(),
                next.unbind(),
            ))
        })?;
        let new = io
            .wait(|py| accounts(py)?.call_method1("login_code", (uid, request, next)))
            .await?;
        Python::attach(|py| {
            let m = accounts(py)?;
            m.call_method1("delete_token", (old,))?;
            let response = m.call_method(
                "Response",
                (),
                Some(&obj!(py,"status_code"=>204,"headers"=>obj!(py,"Cache-Control"=>"no-store"))),
            )?;
            m.call_method1("challenge_cookie", (&response, new))?;
            Ok(response.unbind())
        })
    })
}

#[pyfunction]
fn mail_confirm_request(request: Value, tasks: Value) -> Task {
    Task::new(move |io| async move {
        let data = public(&io, &request).await?;
        Python::attach(|py| {
            let m = accounts(py)?;
            let hooks = (
                m.getattr("token_row")?,
                m.getattr("invalid_token")?,
                m.getattr("security_log")?.getattr("record")?,
                m.getattr("HTTPException")?,
            );
            if let Some((uid, old)) = mail_confirm_address(
                &db(py)?,
                request.bind(py),
                data.bind(py),
                &m.getattr("auth")?,
                hooks,
            )? {
                tasks.call_method1(py, "add_task", (m.getattr("change_notice")?, uid, old))?;
            }
            Ok(obj!(py,"ok"=>true).into_any().unbind())
        })
    })
}

async fn confirm(
    io: &Io,
    request: &Value,
    uid: &Value,
    body: &Value,
    action: &str,
) -> PyResult<()> {
    io.wait(|py| {
        let digest = request.bind(py).getattr("state")?.getattr("digest")?;
        accounts(py)?.getattr("auth")?.call_method(
            "confirm_password",
            (uid, body.getattr(py, "password")?, action),
            Some(&obj!(py,"digest"=>digest)),
        )
    })
    .await?;
    Ok(())
}

#[pyfunction]
fn mail_show_invitation(request: Value, admin: Value, iid: Value, body: Value) -> Task {
    Task::new(move |io| async move {
        confirm(&io, &request, &admin, &body, "ссылка приглашения").await?;
        Python::attach(|py| {
            let m = accounts(py)?;
            let hooks = (
                m.getattr("auth")?,
                m.getattr("security")?,
                m.getattr("clock")?.getattr("NOW")?,
                m.getattr("security_log")?.getattr("record")?,
                m.getattr("invite_links")?,
            );
            let result = mail_rotate_invite(
                &db(py)?,
                admin.extract(py)?,
                iid.bind(py),
                request.bind(py),
                m.getattr("INVITE_SEC")?.extract()?,
                hooks,
            )?;
            if let Some(link) = result {
                return Ok(link.into_any().unbind());
            }
            let detail = obj!(py,"code"=>"state","message"=>"Ссылку можно показать только у непринятого и неотозванного приглашения");
            Err(PyErr::from_value(
                m.call_method1("HTTPException", (409, detail))?,
            ))
        })
    })
}

#[pyfunction]
fn mail_codes_request(request: Value, body: Value) -> Task {
    Task::new(move |io| async move {
        let uid = Python::attach(|py| {
            request
                .getattr(py, "state")?
                .getattr(py, "user")?
                .getattr(py, "id")
        })?;
        confirm(&io, &request, &uid, &body, "коды входа").await?;
        Python::attach(|py| {
            let m = accounts(py)?;
            let hooks = (
                m.getattr("has_email")?,
                m.getattr("security_log")?.getattr("record")?,
                m.getattr("auth")?.getattr("client_ip")?,
                m.getattr("HTTPException")?,
            );
            let result = mail_toggle_codes(
                &db(py)?,
                uid.bind(py),
                request.bind(py),
                body.getattr(py, "enabled")?.extract(py)?,
                hooks,
            )?;
            Ok(result.into_any().unbind())
        })
    })
}

#[pyfunction]
fn mail_test_smtp(admin: Value) -> Task {
    Task::new(move |io| async move {
        io.wait(|py|{
            let m=accounts(py)?;
            let mail=m.getattr("account_mail")?;
            let address=mail_test_recipient(&db(py)?,admin.bind(py),m.getattr("SMTP_TEST_SEC")?.extract()?,&mail,
                &m.getattr("throttle")?,&m.getattr("HTTPException")?)?;
            mail.call_method1("send_admin",(address,"Студия: тестовое письмо / Studio: test email",
                "Это тестовое письмо: почта Студии настроена.\nThis is a test email: Studio mail is set up."))
        }).await?;
        Python::attach(|py| Ok(obj!(py,"ok"=>true).into_any().unbind()))
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(mail_check_link, m)?)?;
    m.add_function(wrap_pyfunction!(mail_forgot_password, m)?)?;
    m.add_function(wrap_pyfunction!(mail_send_recovery, m)?)?;
    m.add_function(wrap_pyfunction!(mail_complete_login, m)?)?;
    m.add_function(wrap_pyfunction!(mail_resend_code, m)?)?;
    m.add_function(wrap_pyfunction!(mail_confirm_request, m)?)?;
    m.add_function(wrap_pyfunction!(mail_show_invitation, m)?)?;
    m.add_function(wrap_pyfunction!(mail_codes_request, m)?)?;
    m.add_function(wrap_pyfunction!(mail_test_smtp, m)?)?;
    Ok(())
}
