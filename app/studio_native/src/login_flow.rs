//! Порядок проверок для входа с сайта, привязки моста и подтверждения
//! действий в сессии. Проверку самого пароля выполняют LDAP или security.
use crate::{
    async_task::{Io, Task, Value},
    login_store::{login_prepare, login_refund},
    session_entry::{PasswordConfirmation, session_checked_login, session_rehash},
    session_rules::{session_factor_response, session_password_step, session_second_step},
    sqlite::Obj,
};
use pyo3::prelude::*;
use pyo3::types::PyDict;

// Возвращаем именно зарезервированные попытки и только при недоступности каталога.
async fn verify(
    io: &Io,
    db: &Value,
    row: &Value,
    password: &Value,
    attempts: Value,
) -> PyResult<bool> {
    let checked = io
        .wait(|py| {
            py.import("auth")?
                .call_method1("_verify_password", (row, password))
        })
        .await;
    Python::attach(|py| match checked {
        Ok(value) => value.extract(py),
        Err(error) if error.is_instance(py, &py.import("ldap_auth")?.getattr("Unavailable")?) => {
            login_refund(db.bind(py), attempts.bind(py))?;
            let detail =
                obj!(py, "code"=>"ldap_unavailable", "message"=>"Каталог LDAP временно недоступен");
            Err(PyErr::from_value(
                py.import("auth")?
                    .call_method1("HTTPException", (503, detail))?,
            ))
        }
        Err(error) => Err(error),
    })
}

#[pyfunction]
fn login_confirm<'py>(
    py: Python<'py>,
    db: Value,
    uid: i64,
    password: Value,
    context: (Obj<'py>, Obj<'py>),
    message: Value,
) -> PyResult<Task> {
    let auth = py.import("auth")?;
    let confirmation = PasswordConfirmation::new(
        db.bind(py),
        uid,
        password.bind(py),
        context,
        (
            auth.getattr("PASSWORD_ACCOUNT_FAILS")?.extract()?,
            auth.getattr("security")?.getattr("DUMMY_HASH")?,
        ),
        (
            auth.getattr("locked_key")?,
            auth.getattr("_password_fails")?,
            auth.getattr("_bucket")?,
            auth.getattr("clock")?.getattr("NOW")?,
        ),
        (auth.getattr("log")?, auth.getattr("HTTPException")?),
    )?;
    let attempts = (confirmation.attempt,)
        .into_pyobject(py)?
        .into_any()
        .unbind();
    Ok(Task::new(move |io| async move {
        let ok = verify(&io, &db, &confirmation.row, &password, attempts).await?;
        Python::attach(|py| {
            let auth = py.import("auth")?;
            Ok(confirmation
                .finish(
                    db.bind(py),
                    ok,
                    message.bind(py),
                    (
                        auth.getattr("still_valid")?,
                        auth.getattr("clock")?.getattr("NOW")?,
                        auth.getattr("_bucket")?,
                    ),
                    (auth.getattr("log")?, auth.getattr("HTTPException")?),
                )?
                .unbind())
        })
    }))
}

#[pyfunction]
fn login_check(
    py: Python<'_>,
    db: Value,
    name: Value,
    password: Value,
    ip: Value,
    source: Value,
    keys: Value,
) -> PyResult<Task> {
    let auth = py.import("auth")?;
    let valid = py
        .import("re")?
        .call_method1("fullmatch", (auth.getattr("LOGIN_RE")?, &name))?
        .is_truthy()?;
    // Параллельные входы видят все уже начатые проверки до передачи в пул.
    let (attempts, row) = login_prepare(
        db.bind(py),
        name.bind(py),
        keys.bind(py),
        valid,
        &auth.getattr("_bucket")?,
        &auth.getattr("clock")?.getattr("NOW")?,
    )?;
    let refund = attempts.call_method0("values")?.unbind();
    let (attempts, row) = (attempts.unbind(), row.unbind());
    Ok(Task::new(move |io| async move {
        let ok = verify(&io, &db, &row, &password, refund).await?;
        let refresh = Python::attach(|py| {
            session_rehash(
                row.bind(py),
                ok,
                &py.import("security")?.getattr("needs_rehash")?,
            )
        })?;
        let updated = if refresh {
            io.wait(|py| {
                let hash = py.import("security")?.getattr("hash_password")?;
                py.import("asyncio")?
                    .call_method1("to_thread", (hash, password))
            })
            .await?
        } else {
            Python::attach(|py| py.None())
        };
        let (uid, delay) = Python::attach(|py| -> PyResult<_> {
            let auth = py.import("auth")?;
            let (uid, delay) = session_checked_login(
                db.bind(py),
                row.bind(py),
                attempts.bind(py),
                (ok, updated.into_bound(py)),
                (
                    name.into_bound(py),
                    ip.into_bound(py),
                    source.into_bound(py),
                ),
                (
                    auth.getattr("LOCK_FAILS")?.extract()?,
                    auth.getattr("DELAY_MAX")?.extract()?,
                ),
                (
                    auth.getattr("_bucket")?,
                    auth.getattr("security_log")?.getattr("record")?,
                    auth.getattr("_login_fails")?,
                ),
            )?;
            Ok((uid.map_or_else(|| py.None(), Bound::unbind), delay))
        })?;
        if delay > 0 {
            io.wait(|py| py.import("clock")?.call_method1("SLEEP", (delay,)))
                .await?;
        }
        Ok(uid)
    }))
}

enum Next {
    Page(Value),
    Session(Value),
}

#[pyfunction]
pub(super) fn login_submit(
    request: &Obj<'_>,
    ip: &Obj<'_>,
    foreign: bool,
    body: Option<&[u8]>,
) -> PyResult<Task> {
    let (page, attempt) = session_password_step(request, ip, foreign, body)?;
    if let Some(page) = page {
        let response = page.unbind();
        return Ok(Task::new(move |_| async move { Ok(response) }));
    }
    let (verify, typed, target, sso) = attempt.expect("login page or credentials");
    let (verify, request, ip) = (
        verify.unbind(),
        request.clone().unbind(),
        ip.clone().unbind(),
    );
    Ok(Task::new(move |io| async move {
        let result: PyResult<Next> = async {
            let uid = io.wait(|py| Ok(verify.into_bound(py))).await?;
            let (page, challenge) = Python::attach(|py| -> PyResult<_> {
                let db = py.import("state")?.getattr("DB")?;
                let (page, challenge) = session_second_step(
                    &db,
                    uid.bind(py),
                    request.bind(py),
                    ip.bind(py),
                    (&typed, &target, sso),
                )?;
                Ok((page.map(Bound::unbind), challenge.map(Bound::unbind)))
            })?;
            if let Some(page) = page {
                return Ok(Next::Page(page));
            }
            let Some(challenge) = challenge else {
                return Ok(Next::Session(uid));
            };
            let token = io.wait(|py| Ok(challenge.into_bound(py))).await?;
            Python::attach(|py| {
                let redirect = py.import("auth")?.getattr("RedirectResponse")?;
                let cookie = py.import("email_accounts")?.getattr("challenge_cookie")?;
                Ok(Next::Page(
                    session_factor_response("/account/code", token.bind(py), &redirect, &cookie)?
                        .unbind(),
                ))
            })
        }
        .await;
        Python::attach(|py| {
            let auth = py.import("auth")?;
            match result {
                Ok(Next::Page(page)) => Ok(page),
                Ok(Next::Session(uid)) => Ok(auth
                    .call_method1("finish_login", (uid, request, target))?
                    .unbind()),
                Err(error) if error.is_instance(py, &auth.getattr("HTTPException")?) => {
                    let err = error.value(py);
                    let message = err.getattr("detail")?.get_item("message")?;
                    Ok(auth
                        .call_method(
                            "_login_page",
                            (message, err.getattr("status_code")?, typed),
                            Some(&obj!(py,"sso"=>sso)),
                        )?
                        .unbind())
                }
                Err(error) => Err(error),
            }
        })
    }))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(login_confirm, m)?)?;
    m.add_function(wrap_pyfunction!(login_check, m)?)?;
    m.add_function(wrap_pyfunction!(login_submit, m)?)?;
    Ok(())
}
