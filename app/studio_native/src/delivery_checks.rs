//! Проверка SMTP и привязанной записи LDAP. Храним только коды отказов.
//! Сетевые контексты открывает адаптер, настройки читаются в потоке владельца.
use crate::async_task::{Task, Value};
use crate::sqlite::Obj;
use pyo3::exceptions::{PyOSError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PySet};

type Transport<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);

const CHANGED_SUBJECT: &str = "Студия: почта изменена / Studio: email changed";
const CHANGED_MESSAGE: &str = concat!(
    "Почта вашей учётной записи Студии изменена. Если это сделали не вы,",
    " срочно сообщите администратору Студии.\n",
    "The email address of your Studio account was changed. If it was not you,",
    " contact your Studio administrator right away."
);

#[pyfunction]
fn smtp_open<'py>(plan: Transport<'py>, routed: &Obj<'py>, tls: &Obj<'py>) -> PyResult<Obj<'py>> {
    let (host, port, mode, transport, address) = plan;
    let py = host.py();
    let transport = if address.is_truthy()? {
        routed.call1((transport, address))?
    } else {
        transport
    };
    let options = obj!(py, "timeout"=>10);
    if mode.eq("ssl")? {
        options.set_item("context", tls.call0()?)?;
    }
    transport.call((host, port), Some(&options))
}

#[pyfunction]
fn smtp_login(smtp: &Obj<'_>, config: &Obj<'_>, tls: &Obj<'_>) -> PyResult<()> {
    let py = smtp.py();
    if config.get_item("tls")?.eq("starttls")? {
        smtp.call_method("starttls", (), Some(&obj!(py, "context"=>tls.call0()?)))?;
    }
    let username = config.call_method1("get", ("username",))?;
    if username.is_truthy()? {
        smtp.call_method1(
            "login",
            (username, config.call_method1("get", ("password", ""))?),
        )?;
    }
    Ok(())
}

#[pyfunction]
fn smtp_check() -> Task {
    Task::new(move |io| async move {
        let config = Python::attach(|py| {
            let mail = py.import("account_mail")?;
            let config = mail.call_method0("settings")?;
            if !mail.call_method1("configured", (&config,))?.is_truthy()? {
                return Err(PyErr::from_value(mail.call_method0("unset")?));
            }
            Ok(config.unbind())
        })?;
        let probe = io
            .wait(|py| {
                let connect = py.import("account_mail")?.getattr("_probe")?;
                py.import("asyncio")?
                    .call_method1("to_thread", (connect, config))
            })
            .await;
        Python::attach(|py| match probe {
            Err(e) if e.is_instance_of::<PyOSError>(py) || e.is_instance_of::<PyValueError>(py) => {
                let detail = obj!(py,"code"=>"smtp","message"=>"Не удалось подключиться к SMTP. Проверьте настройки.");
                Err(PyErr::from_value(
                    py.import("account_mail")?
                        .call_method1("HTTPException", (503, detail))?,
                ))
            }
            Err(e) => Err(e),
            Ok(_) => Ok(obj!(py, "ok"=>true).into_any().unbind()),
        })
    })
}

#[pyfunction]
fn mail_send_admin(recipient: Value, subject: Value, body: Value) -> Task {
    Task::new(move |io| async move {
        let result = io
            .wait(|py| {
                py.import("account_mail")?
                    .call_method1("send", (recipient, subject, body))
            })
            .await;
        Python::attach(|py| {
            if let Err(error) = result {
                let mail = py.import("account_mail")?;
                if error.matches(py, &mail.getattr("HTTPException")?)?
                    && error
                        .value(py)
                        .getattr("detail")?
                        .get_item("code")?
                        .eq("smtp_unset")?
                {
                    return Err(PyErr::from_value(mail.call_method0("unset")?));
                }
                return Err(error);
            }
            Ok(py.None())
        })
    })
}

enum Notice {
    Change,
    Authenticator,
}

fn notify(uid: i64, recipient: Value, notice: Notice) -> Task {
    Task::new(move |io| async move {
        let result = io
            .wait(|py| {
                let send = py.import("account_mail")?.getattr("send")?;
                match notice {
                    Notice::Change => send.call1((recipient, CHANGED_SUBJECT, CHANGED_MESSAGE)),
                    Notice::Authenticator => {
                        let content = py.import("totp")?.getattr("FAIL_MAIL")?;
                        send.call1((recipient, content.get_item(0)?, content.get_item(1)?))
                    }
                }
            })
            .await;
        Python::attach(|py| {
            if let Err(error) = result {
                let (module, message) = match notice {
                    Notice::Change => (
                        "email_accounts",
                        "account email: change notice for user %d failed (%s)",
                    ),
                    Notice::Authenticator => ("totp", "totp: fail notice for user %d failed (%s)"),
                };
                let app = py.import(module)?;
                if !error.matches(py, &app.getattr("HTTPException")?)? {
                    return Err(error);
                }
                // В журнал попадают только коды штатного отправителя, никогда текст ответа SMTP.
                let detail = error.value(py).getattr("detail")?;
                let code = if let Ok(fields) = detail.cast::<PyDict>() {
                    match fields.get_item("code")? {
                        Some(v) if v.eq("smtp_unset")? => "smtp_unset",
                        Some(v) if v.eq("mail")? => "mail",
                        _ => "unknown",
                    }
                } else {
                    "unknown"
                };
                app.getattr("log")?
                    .call_method1("warning", (message, uid, code))?;
            }
            Ok(py.None())
        })
    })
}

#[pyfunction]
fn mail_change_notice(uid: i64, recipient: Value) -> Task {
    notify(uid, recipient, Notice::Change)
}

#[pyfunction]
pub(super) fn mail_authenticator_notice(
    uid: i64,
    recipient: Value,
    tasks: &Bound<'_, PySet>,
) -> PyResult<()> {
    let py = tasks.py();
    if recipient.is_none(py) {
        return Ok(());
    }
    let event_loop = py.import("asyncio")?.call_method0("get_running_loop")?;
    let operation = notify(uid, recipient, Notice::Authenticator);
    let send = py
        .import("studio_native")?
        .call_method1("execute", (operation,))?;
    let task = event_loop.call_method1("create_task", (send,))?;
    tasks.add(&task)?;
    task.call_method1("add_done_callback", (tasks.getattr("discard")?,))?;
    Ok(())
}

#[pyfunction]
fn directory_verify(cfg: &Obj<'_>, guid: &str, password: &Obj<'_>) -> PyResult<bool> {
    // Пустой пароль в SIMPLE bind может означать анонимный вход.
    if !password.is_truthy()? {
        return Ok(false);
    }
    let py = cfg.py();
    let app = py.import("ldap_auth")?;
    let found = app.call_method1("_find_guid", (cfg, guid))?;
    if !found.contains(guid)? {
        return Ok(false);
    }
    // AD разрешает bind по objectGUID в скобках. DN может быть переиспользован.
    match app.call_method1("_verify_bind", (cfg, format!("{{{guid}}}"), password)) {
        Ok(_) => Ok(true),
        Err(e) if e.matches(py, &app.getattr("LDAPInvalidCredentialsResult")?)? => Ok(false),
        Err(e)
            if e.matches(py, &app.getattr("LDAPException")?)?
                || e.is_instance_of::<PyOSError>(py)
                || e.is_instance_of::<PyValueError>(py) =>
        {
            Err(PyErr::from_value(app.call_method0("Unavailable")?))
        }
        Err(e) => Err(e),
    }
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(smtp_open, m)?)?;
    m.add_function(wrap_pyfunction!(smtp_login, m)?)?;
    m.add_function(wrap_pyfunction!(smtp_check, m)?)?;
    m.add_function(wrap_pyfunction!(mail_send_admin, m)?)?;
    m.add_function(wrap_pyfunction!(mail_change_notice, m)?)?;
    m.add_function(wrap_pyfunction!(mail_authenticator_notice, m)?)?;
    m.add_function(wrap_pyfunction!(directory_verify, m)?)
}
