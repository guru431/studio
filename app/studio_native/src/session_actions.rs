//! Завершение входа, регистрация второго фактора и переходы блокировки.
use crate::async_task::{Io, Task, Value};
use crate::device_updates::{
    screen_mobile, screen_reset_failures, screen_set_pin, screen_upgrade_pin,
};
use crate::mail_store::authenticator_enable;
use crate::screen_store::screen_pin_attempt;
use crate::screen_store::{screen_alive, screen_change};
use crate::server_fields::{authenticator_input, backup_labels};
use crate::session_checks::login_device;
use crate::session_entry::{session_login_response, session_unlocked};
use crate::session_rules::session_protect_change;
use crate::session_rules::{authenticator_recovery_codes, authenticator_ticket};
use crate::sqlite::{Obj, write};
use pyo3::exceptions::{PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict};

type Two<'py> = (Obj<'py>, Obj<'py>);
type Three<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Four<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type Six<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type Dict<'py> = Bound<'py, PyDict>;

#[pyfunction]
pub(super) fn session_complete<'py>(
    uid: &Obj<'py>,
    request: &Obj<'py>,
    destination: (Obj<'py>, bool),
    identity: Three<'py>,
    device: Four<'py>,
    response: Six<'py>,
    notice: Three<'py>,
) -> PyResult<Obj<'py>> {
    let (target, as_json) = destination;
    let (cookie, ip, mail) = identity;
    let (digest, end, create, remember) = device;
    let (redirect, json, location, set_cookie, clear_file, background) = response;
    let (record, log, now) = notice;
    let replaced = request.getattr("cookies")?.call_method1("get", (cookie,))?;
    let agent = request
        .getattr("headers")?
        .call_method1("get", ("user-agent",))?
        .extract::<Option<String>>()?;
    let (value, kind, browser, system, due) = login_device(
        uid,
        &replaced,
        agent.as_deref(),
        &ip,
        (
            digest,
            end,
            create,
            remember,
            mail.getattr("notice_due")?,
            record,
        ),
    )?;
    log.call_method1("info", ("вход с %s: успешно", &ip))?;
    let reply = session_login_response(
        uid.extract()?,
        &target,
        as_json,
        &value,
        (mail.getattr("has_email")?, location),
        (json, redirect),
        (set_cookie, clear_file),
    )?;
    if due {
        reply.setattr(
            "background",
            background.call1((
                mail.getattr("login_notice")?,
                uid,
                now.call0()?,
                kind,
                browser,
                system,
                ip,
            ))?,
        )?;
    }
    Ok(reply)
}

fn truncate(mac: &[u8], digits: u32) -> PyResult<String> {
    if mac.len() != 20 || !(1..=9).contains(&digits) {
        return Err(PyValueError::new_err("invalid HOTP parameters"));
    }
    let i = usize::from(mac[19] & 15);
    let value = u32::from_be_bytes([mac[i], mac[i + 1], mac[i + 2], mac[i + 3]]) & 0x7fff_ffff;
    Ok(format!(
        "{:0width$}",
        value % 10_u32.pow(digits),
        width = digits as usize
    ))
}

#[pyfunction]
pub(super) fn authenticator_code(
    secret: &Obj<'_>,
    counter: u64,
    digits: u32,
    digest: &Obj<'_>,
) -> PyResult<String> {
    let mac = digest.call1((
        secret,
        PyBytes::new(secret.py(), &counter.to_be_bytes()),
        "sha1",
    ))?;
    truncate(mac.cast::<PyBytes>()?.as_bytes(), digits)
}

#[pyfunction]
pub(super) fn authenticator_enroll<'py>(
    db: &Obj<'py>,
    uid: i64,
    body: &Obj<'py>,
    digest: &Obj<'py>,
    policy: (f64, usize, Obj<'py>, usize),
    ticket_hooks: Four<'py>,
    hooks: Six<'py>,
) -> PyResult<Vec<String>> {
    let py = db.py();
    let (lifetime, digits, alphabet, count) = policy;
    let (now, decrypt, decode, invalid) = ticket_hooks;
    let (matching, choose, status, encrypt, hash, http) = hooks;
    let ticket = authenticator_ticket(
        &body.getattr("ticket")?,
        digest,
        lifetime,
        &now,
        &decrypt,
        &decode,
    );
    let (encoded, secret) = match ticket {
        Err(e)
            if e.is_instance(py, &invalid)
                || e.is_instance_of::<PyTypeError>(py)
                || e.is_instance_of::<PyValueError>(py) =>
        {
            return Err(PyErr::from_value(http.call1((
                400,
                obj!(py,"code"=>"expired","message"=>"Настройка устарела. Начните заново."),
            ))?));
        }
        other => other?,
    };
    let (code, numeric) = authenticator_input(
        &body.getattr("code")?.extract::<String>()?,
        digits,
        &alphabet.extract::<String>()?,
    );
    let step = if numeric {
        matching
            .call1((secret, code, now.call0()?))?
            .extract::<Option<i64>>()?
    } else {
        None
    };
    let Some(step) = step else {
        return Err(PyErr::from_value(http.call1((
            400,
            obj!(py,"code"=>"wrong_code","message"=>"Неверный код"),
        ))?));
    };
    let codes = authenticator_recovery_codes(&alphabet, count, &choose)?;
    write(db, true, || {
        if status.call1((uid,))?.eq("on")? {
            return Err(PyErr::from_value(http.call1((409,obj!(py,"code"=>"totp_on","message"=>"Приложение уже подключено. Сначала отключите его.")))?));
        }
        let encrypted = encrypt.call1((encoded,))?;
        let digests = codes
            .iter()
            .map(|code| hash.call1((uid, code)))
            .collect::<PyResult<_>>()?;
        authenticator_enable(db, uid, &encrypted, step, digests)
    })?;
    Ok(backup_labels(codes))
}

#[pyfunction]
pub(super) fn session_heartbeat<'py>(
    db: &Obj<'py>,
    request: &Obj<'py>,
    body: &Obj<'py>,
    policy: &Obj<'py>,
    services: Four<'py>,
) -> PyResult<Option<Dict<'py>>> {
    let (remember, ip, device, now) = services;
    let state = request.getattr("state")?;
    let digest = state.getattr("digest")?;
    if body.getattr("touch")?.is_truthy()? {
        screen_mobile(db, &digest)?;
    }
    let row = policy.call_method1("session", (&digest,))?;
    if row.is_none() {
        return Ok(None);
    }
    let agent = request
        .getattr("headers")?
        .call_method1("get", ("user-agent",))?;
    remember.call1((
        &digest,
        &agent,
        ip.call1((request,))?,
        device.call1((&agent,))?,
    ))?;
    screen_alive(
        db,
        state.getattr("user")?.getattr("id")?.extract()?,
        &digest,
        now.call0()?.extract()?,
        &row,
        body,
        policy.getattr("HEARTBEAT_GRACE")?.extract()?,
    )
    .map(Some)
}

#[pyfunction]
fn session_apply_protection<'py>(
    db: &Obj<'py>,
    request: &Obj<'py>,
    current: &Obj<'py>,
    body: &Obj<'py>,
    hooks: Three<'py>,
) -> PyResult<Dict<'py>> {
    let (journal, unlocked, now) = hooks;
    let uid = request
        .getattr("state")?
        .getattr("user")?
        .getattr("id")?
        .extract()?;
    let (result, event) = screen_change(db, uid, current, body)?;
    if let Some(event) = event {
        journal.call1((request, event))?;
    }
    if body.getattr("enabled")?.is_truthy()? {
        unlocked.call1((request, now.call0()?))?;
    }
    Ok(result)
}

#[pyfunction]
fn session_replace_pin<'py>(
    db: &Obj<'py>,
    request: &Obj<'py>,
    uid: &Obj<'py>,
    hash: &Obj<'py>,
    confirmed: &Obj<'py>,
    hooks: Two<'py>,
) -> PyResult<bool> {
    let (recheck, journal) = hooks;
    recheck.call1((request,))?;
    let changed = screen_set_pin(db, hash, uid, confirmed)?.is_truthy()?;
    if changed {
        journal.call1((request, "pin_set"))?;
    }
    Ok(changed)
}

#[pyfunction]
fn session_finish_pin<'py>(
    db: &Obj<'py>,
    request: &Obj<'py>,
    uid: &Obj<'py>,
    hashes: Two<'py>,
    counts: (i64, i64),
    hooks: Four<'py>,
    log: &Obj<'py>,
) -> PyResult<Option<i64>> {
    let (stored, updated) = hashes;
    let (fails, limit) = counts;
    let (now, unlocked, forget, journal) = hooks;
    if !updated.is_none() && screen_upgrade_pin(db, &updated, uid, &stored)?.eq(1)? {
        session_unlocked(request, "pin", &now, &unlocked, &forget, &journal)?;
        log.call_method1("info", ("пользователь %d: открыто (PIN)", uid))?;
        return Ok(None);
    }
    log.call_method1("warning", ("пользователь %d: PIN неверен", uid))?;
    journal.call1((request, "unlock_fail", "pin"))?;
    if fails >= limit {
        journal.call1((request, "pin_exhausted"))?;
        log.call_method1("warning", ("пользователь %d: PIN исчерпан", uid))?;
    }
    Ok(Some(limit - fails))
}

fn valid_pin(pin: &Obj<'_>) -> PyResult<bool> {
    let value = pin.extract::<&str>()?;
    Ok((4..=8).contains(&value.len()) && value.bytes().all(|b| b.is_ascii_digit()))
}

fn refuse<T>(screen: &Obj<'_>, status: u16, code: &str, message: &str) -> PyResult<T> {
    let detail = obj!(screen.py(),"code"=>code,"message"=>message);
    Err(PyErr::from_value(
        screen.call_method1("HTTPException", (status, detail))?,
    ))
}

async fn confirm(
    io: &Io,
    request: &Value,
    uid: &Value,
    body: &Value,
    reason: &str,
) -> PyResult<Value> {
    io.wait(|py| {
        let digest = request.bind(py).getattr("state")?.getattr("digest")?;
        let password = body.bind(py).getattr("password")?;
        py.import("auth")?.call_method(
            "confirm_password",
            (
                uid,
                password.extract::<Option<&str>>()?.unwrap_or(""),
                reason,
            ),
            Some(&obj!(py,"digest"=>digest)),
        )
    })
    .await
}

#[pyfunction]
fn screen_password(request: Value, uid: Value, body: Value) -> Task {
    Task::new(move |io| async move {
        let done = confirm(&io, &request, &uid, &body, "отпирание").await;
        Python::attach(|py| {
            let s = py.import("screenlock")?;
            if let Err(e) = done {
                if e.is_instance(py, &s.getattr("HTTPException")?)
                    && e.value(py).getattr("status_code")?.eq(403)?
                {
                    s.call_method1("_journal", (&request, "unlock_fail", "password"))?;
                }
                return Err(e);
            }
            screen_reset_failures(&py.import("state")?.getattr("DB")?, uid.bind(py))?;
            session_unlocked(
                request.bind(py),
                "password",
                &py.import("clock")?.getattr("NOW")?,
                &s.getattr("_unlocked")?,
                &s.getattr("_forget_code")?,
                &s.getattr("_journal")?,
            )?;
            s.getattr("log")?
                .call_method1("info", ("пользователь %d: открыто (пароль)", uid))?;
            Ok(py.None())
        })
    })
}

async fn hash_pin(io: &Io, pin: &Value) -> PyResult<Value> {
    io.wait(|py| {
        py.import("asyncio")?.call_method1(
            "to_thread",
            (py.import("security")?.getattr("hash_password")?, pin),
        )
    })
    .await
}

#[pyfunction]
fn screen_save_pin(request: Value, uid: Value, body: Value) -> Task {
    Task::new(move |io| async move {
        let pin = Python::attach(|py| {
            let s = py.import("screenlock")?;
            let pin = body.getattr(py, "pin")?;
            if !valid_pin(pin.bind(py))? {
                return refuse(&s, 422, "pin_format", "PIN — от 4 до 8 цифр");
            }
            Ok(pin)
        })?;
        let confirmed = confirm(&io, &request, &uid, &body, "PIN").await?;
        let hash = hash_pin(&io, &pin).await?;
        Python::attach(|py| {
            let s = py.import("screenlock")?;
            if !session_replace_pin(
                &py.import("state")?.getattr("DB")?,
                request.bind(py),
                uid.bind(py),
                hash.bind(py),
                confirmed.bind(py),
                (
                    py.import("auth")?.getattr("recheck")?,
                    s.getattr("_journal")?,
                ),
            )? {
                return refuse(&s, 403, "password", "пароль неверен");
            }
            s.getattr("log")?
                .call_method1("info", ("пользователь %d: PIN задан", uid))?;
            Ok(obj!(py,"pin"=>true).into_any().unbind())
        })
    })
}

#[pyfunction]
fn screen_check_pin(request: Value, uid: Value, pin: Value) -> Task {
    Task::new(move |io| async move {
        let (valid, stored, count, limit) = Python::attach(|py| {
            let s = py.import("screenlock")?;
            let limit = s.getattr("PIN_FAILS")?.extract()?;
            // Попытка занята до проверки формата и до обращения к рабочему потоку.
            let (count, hash) =
                screen_pin_attempt(&py.import("state")?.getattr("DB")?, uid.extract(py)?, limit)?;
            match (count, hash) {
                (Some(count), Some(hash)) => {
                    Ok((valid_pin(pin.bind(py))?, hash.unbind(), count, limit))
                }
                (None, _) => refuse(&s, 409, "no_pin", "PIN не задан — откройте паролем"),
                _ => {
                    s.getattr("log")?
                        .call_method1("warning", ("пользователь %d: PIN исчерпан", &uid))?;
                    refuse(
                        &s,
                        403,
                        "pin_exhausted",
                        &format!(
                            "PIN не принимается после {limit} ошибок — откройте паролем учётки"
                        ),
                    )
                }
            }
        })?;
        let right = if valid {
            let checked = io
                .wait(|py| {
                    py.import("asyncio")?.call_method1(
                        "to_thread",
                        (
                            py.import("security")?.getattr("verify_password")?,
                            &pin,
                            &stored,
                        ),
                    )
                })
                .await?;
            Python::attach(|py| checked.is_truthy(py))?
        } else {
            false
        };
        let updated = if !right {
            Python::attach(|py| py.None())
        } else if Python::attach(|py| {
            py.import("security")?
                .call_method1("needs_rehash", (&stored,))?
                .is_truthy()
        })? {
            hash_pin(&io, &pin).await?
        } else {
            Python::attach(|py| stored.clone_ref(py))
        };
        Python::attach(|py| {
            let s = py.import("screenlock")?;
            let left = session_finish_pin(
                &py.import("state")?.getattr("DB")?,
                request.bind(py),
                uid.bind(py),
                (stored.into_bound(py), updated.into_bound(py)),
                (count, limit),
                (
                    py.import("clock")?.getattr("NOW")?,
                    s.getattr("_unlocked")?,
                    s.getattr("_forget_code")?,
                    s.getattr("_journal")?,
                ),
                &s.getattr("log")?,
            )?;
            if let Some(left) = left {
                let detail = obj!(py,"code"=>"pin","message"=>"неверный PIN","left"=>left);
                return Err(PyErr::from_value(
                    s.call_method1("HTTPException", (403, detail))?,
                ));
            }
            Ok(py.None())
        })
    })
}

#[pyfunction]
fn screen_protect(request: Value, uid: Value, body: Value) -> Task {
    Task::new(move |io| async move {
        let (current, password) = Python::attach(|py| {
            let digest = request.bind(py).getattr("state")?.getattr("digest")?;
            let current = py
                .import("lock_policy")?
                .call_method1("session", (digest,))?;
            if current.is_none() {
                return refuse(
                    py.import("screenlock")?.as_any(),
                    401,
                    "login",
                    "нужен вход",
                );
            }
            let password = session_protect_change(&current, body.bind(py))?;
            Ok((current.unbind(), password))
        })?;
        if password {
            confirm(&io, &request, &uid, &body, "настройка блокировки").await?;
        }
        Python::attach(|py| {
            let s = py.import("screenlock")?;
            let result = session_apply_protection(
                &py.import("state")?.getattr("DB")?,
                request.bind(py),
                current.bind(py),
                body.bind(py),
                (
                    s.getattr("_journal")?,
                    s.getattr("_unlocked")?,
                    py.import("clock")?.getattr("NOW")?,
                ),
            )?;
            let state = if body.bind(py).getattr("enabled")?.is_truthy()? {
                "включена"
            } else {
                "выключена"
            };
            s.getattr("log")?
                .call_method1("info", ("пользователь %d: блокировка %s", uid, state))?;
            Ok(result.into_any().unbind())
        })
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(screen_password, m)?)?;
    m.add_function(wrap_pyfunction!(screen_check_pin, m)?)?;
    m.add_function(wrap_pyfunction!(screen_save_pin, m)?)?;
    m.add_function(wrap_pyfunction!(screen_protect, m)?)?;
    m.add_function(wrap_pyfunction!(session_complete, m)?)?;
    m.add_function(wrap_pyfunction!(authenticator_code, m)?)?;
    m.add_function(wrap_pyfunction!(authenticator_enroll, m)?)?;
    m.add_function(wrap_pyfunction!(session_heartbeat, m)?)?;
    m.add_function(wrap_pyfunction!(session_apply_protection, m)?)?;
    m.add_function(wrap_pyfunction!(session_replace_pin, m)?)?;
    m.add_function(wrap_pyfunction!(session_finish_pin, m)?)?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn hotp_rfc4226_dynamic_offset_and_leading_zeroes() {
        let mac = [
            0xcc, 0x93, 0xcf, 0x18, 0x50, 0x8d, 0x94, 0x93, 0x4c, 0x64, 0xb6, 0x5d, 0x8b, 0xa7,
            0x66, 0x7f, 0xb7, 0xcd, 0xe4, 0xb0,
        ];
        assert_eq!(truncate(&mac, 6).unwrap(), "755224");
        let mut last = [0xff; 20];
        last[15..19].copy_from_slice(&0x80000007_u32.to_be_bytes());
        assert_eq!(truncate(&last, 6).unwrap(), "000007");
    }
}
