//! Изменение учёток, привязка каталога и операция администратора на хосте.
//! До ожидания проверяем допустимость действия, после ожидания повторно читаем полномочия.
use crate::{
    account_actions::account_directory_guid,
    admin_actions::{
        admin_check_settings, admin_finish_probe, admin_password_link, admin_prepare_change,
    },
    admin_store::admin_revoke_ldap,
    admin_transactions::{admin_authorize_change, admin_commit_change, admin_link_directory},
    async_task::{Io, Task, Value},
    identity_records::mail_consume,
    service_inputs::https_admin_submission,
    service_security::{service_https_failure, service_https_message},
    sqlite::{Obj, write},
};
use pyo3::exceptions::{PyException, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

fn db(py: Python<'_>) -> PyResult<Obj<'_>> {
    py.import("state")?.getattr("DB")
}

fn reject<T>(py: Python<'_>, status: u16, code: &str, message: &str) -> PyResult<T> {
    let detail = obj!(py,"code"=>code,"message"=>message);
    Err(PyErr::from_value(
        py.import("fastapi")?
            .call_method1("HTTPException", (status, detail))?,
    ))
}

pub(super) async fn confirm(
    io: &Io,
    request: &Value,
    id: i64,
    password: Value,
    purpose: &str,
) -> PyResult<()> {
    io.wait(|py| {
        let digest = request.bind(py).getattr("state")?.getattr("digest")?;
        py.import("auth")?.call_method(
            "confirm_password",
            (id, password, purpose),
            Some(&obj!(py,"digest"=>digest)),
        )
    })
    .await?;
    Ok(())
}

async fn lookup(io: &Io, op: &str, arg: Value) -> PyResult<Value> {
    let result = io
        .wait(|py| {
            let ldap = py.import("ldap_auth")?;
            ldap.call_method1("query", (ldap.getattr(op)?, arg))
        })
        .await;
    Python::attach(|py| match result {
        Err(e) if e.is_instance(py, &py.import("ldap_auth")?.getattr("Unavailable")?) => reject(
            py,
            503,
            "ldap_unavailable",
            "Каталог LDAP временно недоступен",
        ),
        other => other,
    })
}

#[pyfunction]
fn admin_validate_patch(uid: Value, body: Value, actor: Value, request: Value) -> Task {
    Task::new(move |io| async move {
        let (changes, verify, password) = Python::attach(|py| {
            let admin = py.import("admin")?;
            let auth = py.import("auth")?;
            let user = admin.call_method1("_user_out", (&uid,))?;
            let prepared = admin_prepare_change(
                uid.bind(py),
                &user,
                actor.bind(py),
                body.bind(py),
                auth.getattr("LOGIN_RE")?.extract()?,
                &admin.getattr("_self")?,
                &auth.getattr("validate_new_password")?,
            );
            match prepared {
                Ok((changes, verify)) => {
                    Ok((changes.unbind(), verify, body.getattr(py, "password")?))
                }
                Err(e) if e.is_instance_of::<PyValueError>(py) => {
                    let args = e.value(py).getattr("args")?;
                    reject(
                        py,
                        args.get_item(0)?.extract()?,
                        args.get_item(1)?.extract()?,
                        args.get_item(2)?.extract()?,
                    )
                }
                Err(e) => Err(e),
            }
        })?;
        if !Python::attach(|py| password.is_none(py)) {
            let hash = io
                .wait(|py| {
                    py.import("asyncio")?.call_method1(
                        "to_thread",
                        (py.import("security")?.getattr("hash_password")?, password),
                    )
                })
                .await?;
            Python::attach(|py| {
                let updates = changes.bind(py);
                updates.set_item("pw_hash", hash)?;
                updates.set_item("password_reset", py.import("clock")?.call_method0("NOW")?)
            })?;
        }
        let directory = if verify {
            let (guid, ids) = Python::attach(|py| -> PyResult<_> {
                let guid = account_directory_guid(&db(py)?, uid.bind(py))?;
                let ids = PyList::new(py, [&guid])?;
                Ok((guid.unbind(), ids.into_any().unbind()))
            })?;
            Some((guid, lookup(&io, "eligible", ids).await?))
        } else {
            None
        };
        Python::attach(|py| {
            let check =
                directory.map(|(guid, allowed)| (guid.into_bound(py), allowed.into_bound(py)));
            let active = admin_authorize_change(
                uid.bind(py),
                actor.bind(py),
                request.bind(py),
                check,
                (
                    py.import("operations")?.getattr("check")?,
                    py.import("auth")?.into_any(),
                    py.import("admin")?.getattr("HTTPException")?,
                ),
            )?;
            Ok((active, changes).into_pyobject(py)?.into_any().unbind())
        })
    })
}

#[pyfunction]
fn admin_apply_patch(uid: Value, body: Value, actor: Value, changes: Py<PyDict>) -> Task {
    Task::new(move |io| async move {
        let disabled = Python::attach(|py| {
            let a = py.import("admin")?;
            admin_commit_change(
                &db(py)?,
                uid.bind(py),
                body.bind(py),
                actor.bind(py),
                changes.bind(py),
                (
                    a.getattr("account")?.getattr("keep_active_admin")?,
                    a.getattr("security_log")?.getattr("record")?,
                    a.getattr("email_accounts")?.getattr("revoke_invited_by")?,
                ),
                (
                    a.getattr("auth")?.getattr("forget_sessions")?,
                    a.getattr("log")?,
                    a.getattr("HTTPException")?,
                ),
            )?;
            body.bind(py).getattr("disabled")?.is_truthy()
        })?;
        if disabled {
            io.wait(|py| {
                py.import("account")?
                    .call_method1("stop_disabled_user", (&uid,))
            })
            .await?;
        }
        Python::attach(|py| {
            py.import("admin")?
                .call_method1("_user_out", (uid,))
                .map(Bound::unbind)
        })
    })
}

#[pyfunction]
fn admin_send_password_link(request: Value, uid: Value) -> Task {
    Task::new(move |io| async move {
        let (token, user) = Python::attach(|py| {
            let a = py.import("admin")?;
            let user = a.call_method1("_user_out", (&uid,))?;
            let id = request
                .bind(py)
                .getattr("state")?
                .getattr("user")?
                .getattr("id")?;
            match admin_password_link(
                &user,
                uid.bind(py),
                &id,
                &a.getattr("account_mail")?,
                &a.getattr("email_accounts")?,
            ) {
                Ok(token) => Ok((token.unbind(), user.unbind())),
                Err(e) if e.is_instance_of::<PyValueError>(py) => {
                    let args = e.value(py).getattr("args")?;
                    reject(
                        py,
                        409,
                        args.get_item(0)?.extract()?,
                        args.get_item(1)?.extract()?,
                    )
                }
                Err(e) => Err(e),
            }
        })?;
        let sent = io
            .wait(|py| {
                let origin = py
                    .import("auth")?
                    .call_method1("request_origin", (&request,))?;
                py.import("email_accounts")?.call_method(
                    "recovery_mail",
                    (&token, user.bind(py).get_item("email")?, origin),
                    Some(&obj!(py,"admin"=>true)),
                )
            })
            .await;
        Python::attach(|py| {
            let a = py.import("admin")?;
            if let Err(e) = sent.and_then(|_| {
                py.import("auth")?
                    .call_method1("recheck", (request,))
                    .map(drop)
            }) {
                if e.is_instance(py, &a.getattr("HTTPException")?) {
                    mail_consume(
                        &db(py)?,
                        &py.import("security")?.call_method1("digest", (token,))?,
                    )?;
                    py.import("email_accounts")?
                        .call_method1("refund", ("forgot-user", uid.bind(py).str()?))?;
                }
                return Err(e);
            }
            a.getattr("log")?.call_method1(
                "info",
                ("пользователь %d: отправлена ссылка для нового пароля", uid),
            )?;
            Ok(py.None())
        })
    })
}

#[pyfunction]
fn admin_bind_directory(request: Value, uid: i64, body: Value, actor: i64) -> Task {
    Task::new(move |io| async move {
        let password = Python::attach(|py| {
            if py
                .import("admin")?
                .call_method1("_user_out", (uid,))?
                .get_item("ldap")?
                .is_truthy()?
            {
                return reject(py, 409, "ldap_linked", "Учётная запись уже связана с LDAP");
            }
            py.import("account")?
                .call_method1("keep_active_admin", (uid,))?;
            body.getattr(py, "password")
        })?;
        confirm(&io, &request, actor, password, "привязка LDAP").await?;
        let login = Python::attach(|py| {
            body.bind(py)
                .getattr("login")?
                .call_method0("strip")
                .map(Bound::unbind)
        })?;
        let guid = lookup(&io, "find_user", login).await?;
        Python::attach(|py| {
            let a = py.import("admin")?;
            admin_link_directory(
                &db(py)?,
                uid,
                guid.bind(py),
                request.bind(py),
                &a.getattr("auth")?,
                (
                    a.getattr("account")?.getattr("keep_active_admin")?,
                    a.getattr("security")?.getattr("new_token")?,
                    a.getattr("security_log")?.getattr("record")?,
                    a.getattr("HTTPException")?,
                ),
            )?;
            Ok(py.None())
        })
    })
}

#[pyfunction]
fn admin_directory_candidate(request: Value, body: Value, check: bool) -> Task {
    Task::new(move |io| async move {
        let (actor, password) = Python::attach(|py| -> PyResult<_> {
            let admin = py
                .import("admin")?
                .call_method1("require_local_admin", (&request,))?;
            Ok((
                admin.getattr("id")?.extract()?,
                body.getattr(py, "admin_password")?,
            ))
        })?;
        confirm(&io, &request, actor, password, "настройка LDAP").await?;
        let (previous, candidate, verify) = Python::attach(|py| -> PyResult<_> {
            let ldap = py.import("ldap_auth")?;
            let previous = ldap.call_method0("configuration")?;
            let candidate = ldap.call_method1("prepare", (&body, &previous))?;
            Ok((
                previous.unbind(),
                candidate.unbind(),
                check || body.bind(py).getattr("enabled")?.is_truthy()?,
            ))
        })?;
        if verify {
            let result = io
                .wait(|py| {
                    py.import("asyncio")?.call_method1(
                        "to_thread",
                        (py.import("ldap_auth")?.getattr("check")?, &candidate),
                    )
                })
                .await;
            Python::attach(|py| match result {
                Err(e) if e.is_instance_of::<PyValueError>(py) => reject(
                    py,
                    422,
                    "ldap_settings",
                    "Проверьте адрес LDAP, DN и пароль служебной учётки",
                ),
                Err(e) if e.is_instance(py, &py.import("ldap_auth")?.getattr("Unavailable")?) => {
                    reject(
                        py,
                        503,
                        "ldap_connection",
                        "Не удалось проверить TLS, служебную учётку или DN в LDAP",
                    )
                }
                other => other.map(drop),
            })?;
        }
        Python::attach(|py| {
            let admin = py.import("admin")?;
            admin_check_settings(
                request.bind(py),
                previous.bind(py),
                (
                    py.import("auth")?.getattr("recheck")?,
                    admin.getattr("require_local_admin")?,
                ),
                &py.import("ldap_auth")?.getattr("configuration")?,
                "LDAP",
                &admin.getattr("HTTPException")?,
            )?;
            Ok(candidate)
        })
    })
}

#[pyfunction]
fn directory_revoke_users(rows: Value, saved: Value, enter: Value) -> Task {
    Task::new(move |io| async move {
        let revoked = Python::attach(|py| {
            let db = db(py)?;
            let changed = write(&db, false, || {
                admin_revoke_ldap(
                    &db,
                    rows.bind(py),
                    saved.bind(py),
                    enter.bind(py),
                    &py.import("operations")?.getattr("barrier")?,
                    &py.import("email_accounts")?.getattr("revoke_invited_by")?,
                    &py.import("security_log")?.getattr("record")?,
                )
            })?;
            Ok::<_, PyErr>(
                changed
                    .into_iter()
                    .map(|(uid, keys)| {
                        (uid, keys.into_iter().map(Bound::unbind).collect::<Vec<_>>())
                    })
                    .collect::<Vec<_>>(),
            )
        })?;
        for (uid, digests) in revoked {
            Python::attach(|py| {
                py.import("auth")?
                    .call_method1("forget_sessions", (uid, digests))?;
                py.import("ldap_auth")?
                    .getattr("log")?
                    .call_method1("info", ("пользователь %d: вход через LDAP отозван", uid))
                    .map(drop)
            })?;
            if let Err(e) = io
                .wait(|py| {
                    py.import("account")?
                        .call_method1("stop_disabled_user", (uid,))
                })
                .await
            {
                Python::attach(|py| {
                    if !e.is_instance_of::<PyException>(py) {
                        return Err(e);
                    }
                    py.import("ldap_auth")?
                        .getattr("log")?
                        .call_method1(
                            "warning",
                            (
                                "пользователь %d: завершение работы после отзыва LDAP — %s",
                                uid,
                                e.get_type(py).name()?,
                            ),
                        )
                        .map(drop)
                })?;
            }
        }
        Ok(Python::attach(|py| py.None()))
    })
}

#[pyfunction]
fn admin_probe_cli(request: Value, kind: Value) -> Task {
    Task::new(move |io| async move {
        let uid = Python::attach(|py| {
            let uid = request
                .bind(py)
                .getattr("state")?
                .getattr("user")?
                .getattr("id")?;
            let cli = py.import("studio_cli")?;
            cli.call_method1("require", (&uid,))?;
            if kind.bind(py).eq("vision")? && !cli.call_method0("vision")?.is_truthy()? {
                return reject(
                    py,
                    409,
                    "unsupported",
                    "Сначала включите анализ изображений Android",
                );
            }
            Ok(uid.unbind())
        })?;
        let result = io
            .wait(|py| {
                py.import("studio_cli_api")?
                    .call_method1("probe", (&uid, &kind))
            })
            .await?;
        io.wait(|py| {
            if !admin_finish_probe(
                &db(py)?,
                request.bind(py),
                uid.bind(py),
                kind.bind(py),
                result.bind(py),
                (
                    py.import("auth")?.into_any(),
                    py.import("studio_cli")?.getattr("require")?,
                    py.import("clock")?.getattr("NOW")?,
                ),
            )? {
                return reject(py, 409, "conflict", "Настройки изменились");
            }
            py.import("admin")?.call_method0("studio_cli_checks")
        })
        .await
    })
}

#[pyfunction]
pub(super) fn https_exchange(payload: Value) -> Task {
    Task::new(move |io| async move {
        let channel = io
            .wait(|py| {
                let path = py
                    .import("site_https")?
                    .getattr("HOST_DIR")?
                    .call_method1("__truediv__", ("apply.sock",))?;
                py.import("asyncio")?.call_method(
                    "open_unix_connection",
                    (path,),
                    Some(&obj!(py,"limit"=>4096)),
                )
            })
            .await?;
        let (reader, writer) = Python::attach(|py| channel.extract::<(Value, Value)>(py))?;
        let result = async {
            io.wait(|py| {
                let writer = writer.bind(py);
                writer.call_method1("write", (service_https_message(payload.bind(py))?,))?;
                writer.call_method0("drain")
            })
            .await?;
            let line = io
                .wait(|py| reader.bind(py).call_method0("readline"))
                .await?;
            Python::attach(|py| crate::agent_json::json_decode(line.bind(py)).map(Bound::unbind))
        }
        .await;
        Python::attach(|py| writer.bind(py).call_method0("close").map(drop))?;
        result
    })
}

#[pyfunction]
fn admin_submit_https(request: Value) -> Task {
    Task::new(move |io| async move {
        let raw = io
            .wait(|py| {
                let app = py.import("site_https")?;
                if !py
                    .import("state")?
                    .getattr("CFG")?
                    .getattr("managed_https")?
                    .is_truthy()?
                {
                    return Err(PyErr::from_value(
                        app.call_method1("HTTPException", (404,))?,
                    ));
                }
                let auth = py.import("auth")?;
                if auth
                    .call_method1("foreign_origin", (&request,))?
                    .is_truthy()?
                {
                    return Err(PyErr::from_value(
                        app.call_method1("HTTPException", (403,))?,
                    ));
                }
                auth.call_method1("small_body", (&request, app.getattr("LIMIT")?))
            })
            .await?;
        let (id, secret, payload) = Python::attach(|py| {
            let a = py.import("site_https")?;
            if raw.is_none(py) {
                return Err(PyErr::from_value(a.call_method1("HTTPException", (413,))?));
            }
            let admin = py
                .import("auth")?
                .call_method1("require_admin", (&request,))?;
            match https_admin_submission(raw.bind(py), &a.getattr("Clear")?, &a.getattr("Upload")?)
            {
                Ok((password, payload)) => Ok((
                    admin.getattr("id")?.extract()?,
                    password.unbind(),
                    payload.unbind(),
                )),
                Err(e) if e.is_instance_of::<PyValueError>(py) => reject(
                    py,
                    422,
                    "https",
                    a.getattr("MESSAGES")?.get_item("certificate")?.extract()?,
                ),
                Err(e) => Err(e),
            }
        })?;
        confirm(&io, &request, id, secret, "настройка HTTPS").await?;
        let result = io
            .wait(|py| {
                let auth = py.import("auth")?;
                auth.call_method1("recheck", (&request,))?;
                auth.call_method1("require_admin", (request,))?;
                py.import("site_https")?.call_method1("_apply", (payload,))
            })
            .await?;
        Python::attach(|py| {
            let a = py.import("site_https")?;
            if let Some((code, detail)) =
                service_https_failure(result.bind(py), a.getattr("MESSAGES")?.cast()?)?
            {
                return Err(PyErr::from_value(
                    a.call_method1("HTTPException", (code, detail))?,
                ));
            }
            a.call_method0("settings").map(Bound::unbind)
        })
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(admin_validate_patch, m)?)?;
    m.add_function(wrap_pyfunction!(admin_apply_patch, m)?)?;
    m.add_function(wrap_pyfunction!(admin_send_password_link, m)?)?;
    m.add_function(wrap_pyfunction!(admin_bind_directory, m)?)?;
    m.add_function(wrap_pyfunction!(admin_directory_candidate, m)?)?;
    m.add_function(wrap_pyfunction!(directory_revoke_users, m)?)?;
    m.add_function(wrap_pyfunction!(admin_probe_cli, m)?)?;
    m.add_function(wrap_pyfunction!(https_exchange, m)?)?;
    m.add_function(wrap_pyfunction!(admin_submit_https, m)?)?;
    Ok(())
}
