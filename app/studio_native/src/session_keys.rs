//! Одноразовые вызовы, привязка ключей и вход с дополнительным фактором.
//! Проверку ответа устройства выполняет webauthn. Детали её ошибок
//! содержат данные запроса, поэтому журнал получает только имя типа.
use crate::{
    async_task::{Task, Value},
    session_actions::authenticator_enroll,
    session_checks::passkey_assert,
    session_entry::{
        authenticator_passkey, authenticator_setup, authenticator_verify_challenge,
        passkey_save_registration, passkey_verify_registration, session_unlocked,
    },
    sqlite::Obj,
};
use pyo3::exceptions::PyException;
use pyo3::prelude::*;
use pyo3::types::PyDict;

fn screen(py: Python<'_>) -> PyResult<Bound<'_, PyModule>> {
    py.import("screenlock")
}
fn db(py: Python<'_>) -> PyResult<Obj<'_>> {
    py.import("state")?.getattr("DB")
}
fn uid<'py>(request: &Obj<'py>) -> PyResult<Obj<'py>> {
    request.getattr("state")?.getattr("user")?.getattr("id")
}
fn digest<'py>(request: &Obj<'py>) -> PyResult<Obj<'py>> {
    request.getattr("state")?.getattr("digest")
}
fn failure(py: Python<'_>, status: u16, code: &str, message: &str) -> PyResult<PyErr> {
    Ok(PyErr::from_value(py.import("fastapi")?.call_method1(
        "HTTPException",
        (status, obj!(py,"code"=>code,"message"=>message)),
    )?))
}

#[pyfunction]
fn screen_lock_now(request: &Obj<'_>) -> PyResult<()> {
    let py = request.py();
    let m = screen(py)?;
    m.call_method1("_seen", (request, py.None()))?;
    crate::device_updates::screen_clear_presence(&db(py)?, &digest(request)?)?;
    m.call_method1("_forget_code", (request,))?;
    m.getattr("log")?
        .call_method1("info", ("пользователь %d: заперто", uid(request)?))?;
    Ok(())
}

#[pyfunction]
fn screen_remove_credential(request: &Obj<'_>, key_id: Option<&Obj<'_>>) -> PyResult<()> {
    let py = request.py();
    let m = screen(py)?;
    let owner = uid(request)?;
    let (changed, event, message) = if let Some(id) = key_id {
        if !crate::screen_store::screen_remove_key(
            &db(py)?,
            owner.extract()?,
            id,
            &m.getattr("_handle")?,
        )? {
            return Err(failure(py, 404, "not_found", "такого ключа нет")?);
        }
        (true, "passkey_delete", "пользователь %d: ключ удалён")
    } else {
        (
            crate::device_updates::screen_delete_pin(&db(py)?, &owner)?.is_truthy()?,
            "pin_delete",
            "пользователь %d: PIN убран",
        )
    };
    if changed {
        m.call_method1("_journal", (request, event))?;
    }
    m.getattr("log")?.call_method1("info", (message, owner))?;
    Ok(())
}

#[pyfunction]
fn screen_add_key<'py>(request: &Obj<'py>, body: &Obj<'py>) -> PyResult<Bound<'py, PyDict>> {
    let py = request.py();
    let m = screen(py)?;
    let owner = uid(request)?;
    if !m.getattr("NAMES")?.contains(body.getattr("name")?)? {
        return Err(failure(py, 422, "name", "название ключа — по устройству")?);
    }
    let (rp, origin): (Obj<'_>, Obj<'_>) = m.call_method1("_rp", (request,))?.extract()?;
    let challenge = m.call_method1("_take", (digest(request)?, "register", &origin))?;
    let verified = match passkey_verify_registration(
        &body.getattr("credential")?,
        &challenge,
        &rp,
        &origin,
        &m.getattr("webauthn")?
            .getattr("verify_registration_response")?,
    ) {
        Err(e) if e.is_instance_of::<PyException>(py) => {
            m.getattr("log")?.call_method1(
                "warning",
                (
                    "пользователь %d: ключ не добавлен (%s)",
                    owner,
                    e.get_type(py).name()?,
                ),
            )?;
            return Err(PyErr::from_value(
                m.call_method1("HTTPException", (400, m.getattr("REFUSED_KEY")?))?,
            ));
        }
        result => result?,
    };
    let saved = passkey_save_registration(
        &db(py)?,
        &owner,
        &verified,
        body,
        &m.getattr("TRANSPORTS")?,
        &rp,
        (
            m.getattr("bytes_to_base64url")?,
            m.getattr("clock")?.getattr("NOW")?,
            m.getattr("_handle")?,
        ),
    );
    let view = match saved {
        Err(e) if e.is_instance(py, &py.import("sqlite3")?.getattr("IntegrityError")?) => {
            return Err(failure(py, 409, "exists", "этот ключ уже добавлен")?);
        }
        result => result?,
    };
    m.call_method1("_journal", (request, "passkey_add"))?;
    m.getattr("log")?
        .call_method1("info", ("пользователь %d: ключ добавлен", owner))?;
    Ok(view)
}

#[pyfunction]
fn screen_key_challenge<'py>(
    request: &Obj<'py>,
    login: Option<(Obj<'py>, Obj<'py>)>,
) -> PyResult<Option<Obj<'py>>> {
    let py = request.py();
    let m = screen(py)?;
    let (rp, origin, allowed, session, kind) = if let Some((id, digest)) = login {
        let (rp, origin): (Obj<'_>, Obj<'_>) = m.call_method1("_rp", (request,))?.extract()?;
        let allowed = m.call_method("_descriptors", (id,), Some(&obj!(py,"sign_in_rp"=>&rp)))?;
        if !allowed.is_truthy()? {
            return Ok(None);
        }
        (rp, origin, allowed, digest, "sign_in")
    } else {
        let allowed = m.call_method1("_descriptors", (uid(request)?,))?;
        if !allowed.is_truthy()? {
            return Err(failure(
                py,
                409,
                "no_keys",
                "у учётки нет ключей — откройте паролем",
            )?);
        }
        let (rp, origin): (Obj<'_>, Obj<'_>) = m.call_method1("_rp", (request,))?.extract()?;
        (rp, origin, allowed, digest(request)?, "open")
    };
    let challenge = m.call_method1("_issue", (session, kind, origin))?;
    m.call_method1("_assertion_options", (rp, challenge, allowed))
        .map(Some)
}

#[pyfunction]
fn screen_answer_key<'py>(
    request: &Obj<'py>,
    credential: &Obj<'py>,
    login: Option<(Obj<'py>, Obj<'py>)>,
) -> PyResult<()> {
    let py = request.py();
    let m = screen(py)?;
    let sign_in = login.is_some();
    let (owner, session) = match login {
        Some(fields) => fields,
        None => (uid(request)?, digest(request)?),
    };
    let (rp, origin) = m
        .call_method1("_rp", (request,))?
        .extract::<(Obj<'_>, Obj<'_>)>()?;
    let challenge = m.call_method1(
        "_take",
        (session, if sign_in { "sign_in" } else { "open" }, &origin),
    )?;
    let now = m.getattr("clock")?.getattr("NOW")?;
    let log = m.getattr("log")?;
    if let Err(e) = passkey_assert(
        &db(py)?,
        &owner,
        credential,
        &challenge,
        (rp, origin, sign_in),
        &m.getattr("webauthn")?
            .getattr("verify_authentication_response")?,
        &now,
    ) {
        if !e.is_instance_of::<PyException>(py) {
            return Err(e);
        }
        let warning = if sign_in {
            "пользователь %d: ключ входа не подошёл (%s)"
        } else {
            "пользователь %d: ключ не подошёл (%s)"
        };
        log.call_method1("warning", (warning, owner, e.get_type(py).name()?))?;
        if sign_in {
            return Err(failure(py, 403, "passkey", "Ключ не подтвердил вход")?);
        }
        m.call_method1("_journal", (request, "unlock_fail", "passkey"))?;
        return Err(PyErr::from_value(m.call_method1(
            "HTTPException",
            (403, m.getattr("REFUSED_OPEN")?),
        )?));
    }
    if !sign_in {
        session_unlocked(
            request,
            "passkey",
            &now,
            &m.getattr("_unlocked")?,
            &m.getattr("_forget_code")?,
            &m.getattr("_journal")?,
        )?;
        log.call_method1("info", ("пользователь %d: открыто (passkey)", owner))?;
    }
    Ok(())
}

#[pyfunction]
fn totp_check_challenge<'py>(
    token: &Obj<'py>,
    code: &Obj<'py>,
    ip: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = token.py();
    let m = py.import("totp")?;
    let accounts = m.getattr("email_accounts")?;
    match authenticator_verify_challenge(token, code, ip, &accounts, &m.getattr("verify")?)? {
        (Some(row), _) => Ok(row),
        (_, Some(left)) if left > 0 => {
            let detail = obj!(py,"code"=>"wrong_code","message"=>"Неверный код","left"=>left);
            Err(PyErr::from_value(
                m.call_method1("HTTPException", (400, detail))?,
            ))
        }
        _ => Err(PyErr::from_value(accounts.call_method0("invalid_token")?)),
    }
}

#[pyfunction]
fn totp_login_key(request: Value, answer: bool) -> Task {
    Task::new(move |io| async move {
        let data = io
            .wait(|py| {
                py.import("totp")?
                    .getattr("email_accounts")?
                    .call_method1("public_data", (&request,))
            })
            .await?;
        Python::attach(|py| {
            let request = request.bind(py);
            let m = py.import("totp")?;
            let accounts = m.getattr("email_accounts")?;
            if answer {
                let ip = m.getattr("auth")?.call_method1("client_ip", (request,))?;
                accounts.call_method1("throttle", ("verify-code-ip", ip, 30, 900))?;
            }
            let (token, row): (Obj<'_>, Obj<'_>) =
                m.call_method1("_passkey_login", (request,))?.extract()?;
            if !answer {
                let options = screen(py)?.call_method1(
                    "sign_in_options",
                    (request, row.get_item("user_id")?, row.get_item("digest")?),
                )?;
                let fields = obj!(py,"headers"=>obj!(py,"Cache-Control"=>"no-store"));
                return Ok(m
                    .call_method(
                        "JSONResponse",
                        (obj!(py,"options"=>options),),
                        Some(&fields),
                    )?
                    .unbind());
            }
            if !authenticator_passkey(
                request,
                data.bind(py),
                &token,
                &row,
                &accounts,
                &screen(py)?.getattr("verify_sign_in")?,
            )? {
                return Err(failure(py, 422, "passkey", "Неверный ответ ключа")?);
            }
            Ok(accounts
                .call_method1("finish_challenge", (request, row))?
                .unbind())
        })
    })
}

fn notify(request: &Obj<'_>, event: &str, message: &str) -> PyResult<()> {
    let py = request.py();
    let m = py.import("totp")?;
    let owner = uid(request)?;
    let fields = obj!(py,"digest"=>digest(request)?,"ip"=>m.getattr("auth")?.call_method1("client_ip",(request,))?);
    m.getattr("security_log")?
        .call_method("record", (&owner, event), Some(&fields))?;
    m.getattr("log")?.call_method1("info", (message, owner))?;
    Ok(())
}

#[pyfunction]
fn totp_change(request: Value, body: Value, setup: bool) -> Task {
    Task::new(move |io| async move {
        let owner = Python::attach(|py| uid(request.bind(py)).map(Bound::unbind))?;
        io.wait(|py| {
            py.import("auth")?.call_method(
                "confirm_password",
                (
                    &owner,
                    body.getattr(py, "password")?,
                    "приложение-аутентификатор",
                ),
                Some(&obj!(py,"digest"=>digest(request.bind(py))?)),
            )
        })
        .await?;
        Python::attach(|py| {
            let m = py.import("totp")?;
            if !setup {
                m.call_method1("_clear", (owner,))?;
                notify(
                    request.bind(py),
                    "totp_off",
                    "пользователь %d: приложение-аутентификатор отключено",
                )?;
                return Ok(obj!(py,"status"=>"off").into_any().unbind());
            }
            if m.call_method1("status", (&owner,))?.eq("on")? {
                return Err(failure(
                    py,
                    409,
                    "totp_on",
                    "Приложение уже подключено. Сначала отключите его.",
                )?);
            }
            let result = authenticator_setup(
                &db(py)?,
                owner.bind(py),
                &digest(request.bind(py))?,
                m.getattr("SECRET_BYTES")?.extract()?,
                (
                    m.getattr("secrets")?.getattr("token_bytes")?,
                    m.getattr("base64")?.getattr("b32encode")?,
                    m.getattr("security")?.getattr("encrypt")?,
                    m.getattr("clock")?.getattr("NOW")?,
                    m.getattr("_uri")?,
                ),
            )?;
            Ok(result.unbind())
        })
    })
}

#[pyfunction]
fn totp_enable<'py>(request: &Obj<'py>, body: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = request.py();
    let m = py.import("totp")?;
    let security = m.getattr("security")?;
    let codes = authenticator_enroll(
        &db(py)?,
        uid(request)?.extract()?,
        body,
        &digest(request)?,
        (
            m.getattr("SETUP_SEC")?.extract()?,
            m.getattr("DIGITS")?.extract()?,
            m.getattr("BACKUP_ALPHABET")?,
            m.getattr("BACKUP_COUNT")?.extract()?,
        ),
        (
            m.getattr("clock")?.getattr("NOW")?,
            security.getattr("decrypt")?,
            m.getattr("base64")?.getattr("b32decode")?,
            m.getattr("InvalidToken")?,
        ),
        (
            m.getattr("matching_step")?,
            m.getattr("secrets")?.getattr("choice")?,
            m.getattr("status")?,
            security.getattr("encrypt")?,
            m.getattr("_backup_digest")?,
            m.getattr("HTTPException")?,
        ),
    )?;
    notify(
        request,
        "totp_on",
        "пользователь %d: приложение-аутентификатор подключено",
    )?;
    m.getattr("core")?
        .call_method1("json_encode", (obj!(py,"status"=>"on","codes"=>codes),))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(screen_lock_now, m)?)?;
    m.add_function(wrap_pyfunction!(screen_remove_credential, m)?)?;
    m.add_function(wrap_pyfunction!(screen_add_key, m)?)?;
    m.add_function(wrap_pyfunction!(screen_key_challenge, m)?)?;
    m.add_function(wrap_pyfunction!(screen_answer_key, m)?)?;
    m.add_function(wrap_pyfunction!(totp_check_challenge, m)?)?;
    m.add_function(wrap_pyfunction!(totp_login_key, m)?)?;
    m.add_function(wrap_pyfunction!(totp_change, m)?)?;
    m.add_function(wrap_pyfunction!(totp_enable, m)?)?;
    Ok(())
}
