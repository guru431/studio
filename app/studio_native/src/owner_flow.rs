//! Изменение личных данных и отзыв доступа. После ожидания хеша проверяем
//! текущий пароль, после фиксации отзыва оповещаем все живые каналы.
use crate::{
    account_actions::{account_delete, account_directory_guid},
    account_store::account_change_password,
    account_view::account_project_names,
    async_task::{Task, Value},
    owner_records::{owner_access_rows, owner_access_view},
    owner_security::{
        owner_deactivate, owner_emergency, owner_end_access, owner_matches_login,
        owner_revocation_report, owner_revoke_everything, owner_share_address,
    },
    sqlite::{Obj, write},
};
use pyo3::exceptions::PyTimeoutError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};

fn db(py: Python<'_>) -> PyResult<Obj<'_>> {
    py.import("state")?.getattr("DB")
}

fn failure(py: Python<'_>, status: u16, code: &str, message: &str) -> PyResult<PyErr> {
    let detail = obj!(py,"code"=>code,"message"=>message);
    Ok(PyErr::from_value(
        py.import("account")?
            .call_method1("HTTPException", (status, detail))?,
    ))
}

#[pyfunction]
fn owner_password(request: Value, uid: i64, body: Value) -> Task {
    Task::new(move |io| async move {
        fn refused(py: Python<'_>) -> PyResult<PyErr> {
            failure(py, 403, "password", "текущий пароль неверен")
        }
        let confirmed = io
            .wait(|py| {
                if !account_directory_guid(&db(py)?, uid.into_pyobject(py)?.as_any())?.is_none() {
                    return Err(failure(
                        py,
                        409,
                        "ldap_password",
                        "Пароль этой учётной записи меняется в Active Directory",
                    )?);
                }
                let digest = request.bind(py).getattr("state")?.getattr("digest")?;
                py.import("auth")?.call_method(
                    "confirm_password",
                    (
                        uid,
                        body.getattr(py, "current")?,
                        "смена пароля",
                        "текущий пароль неверен",
                    ),
                    Some(&obj!(py,"digest"=>digest)),
                )
            })
            .await?;
        let hash = io
            .wait(|py| {
                let password = body.getattr(py, "new")?;
                py.import("auth")?
                    .call_method1("validate_new_password", (&password,))?;
                py.import("asyncio")?.call_method1(
                    "to_thread",
                    (py.import("security")?.getattr("hash_password")?, password),
                )
            })
            .await?;
        Python::attach(|py| {
            let auth = py.import("auth")?;
            if !auth
                .call_method1("still_valid", (uid, &confirmed))?
                .is_truthy()?
            {
                return Err(refused(py)?);
            }
            auth.call_method1("recheck", (&request,))?;
            let digest = request.bind(py).getattr("state")?.getattr("digest")?;
            let db = db(py)?;
            let digests = write(&db, false, || {
                match account_change_password(&db, uid, hash.bind(py), confirmed.bind(py), &digest)?
                {
                    Some(rows) => Ok(rows),
                    None => Err(refused(py)?),
                }
            })?;
            auth.call_method1("forget_sessions", (uid, digests))?;
            let options =
                obj!(py,"digest"=>digest,"ip"=>auth.call_method1("client_ip",(request,))?);
            py.import("security_log")?
                .call_method("record", (uid, "password"), Some(&options))?;
            py.import("account_profile")?.getattr("log")?.call_method1(
                "info",
                ("пользователь %d: пароль сменён, прочие сессии закрыты", uid),
            )?;
            Ok(py.None())
        })
    })
}

#[pyfunction]
pub(super) fn owner_remove_data(uid: i64) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            owner_deactivate(
                &db(py)?,
                uid.into_pyobject(py)?.as_any(),
                py.import("auth")?.as_any(),
                &py.import("email_accounts")?.getattr("revoke_invited_by")?,
            )?;
            py.import("lifecycle")?.call_method1("disconnect", (uid,))
        })
        .await?;
        io.wait(|py| py.import("history")?.call_method1("delete_all", (uid,)))
            .await?;
        for (module, warning) in [
            (
                "ocr",
                "пользователь %d: слот OCR занят — карту освободит срок аренды",
            ),
            (
                "images",
                "пользователь %d: задания картинок не кончились — карту освободит срок аренды",
            ),
        ] {
            let settled = io
                .wait(|py| py.import(module)?.call_method1("settle_user", (uid,)))
                .await?;
            Python::attach(|py| -> PyResult<()> {
                if !settled.is_truthy(py)? {
                    py.import("account")?
                        .getattr("log")?
                        .call_method1("warning", (warning, uid))?;
                }
                Ok(())
            })?;
        }
        Python::attach(|py| {
            let pending = py.import("media")?.call_method1("pending", (uid,))?;
            account_delete(
                &db(py)?,
                uid,
                py.import("db")?.getattr("USER_SEQ")?.extract()?,
            )?;
            Ok(pending.unbind())
        })
    })
}

#[pyfunction]
fn owner_delete_self(request: Value, uid: i64, body: Value) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            let digest = request.bind(py).getattr("state")?.getattr("digest")?;
            py.import("auth")?.call_method(
                "confirm_password",
                (uid, body.getattr(py, "password")?, "удаление учётки"),
                Some(&obj!(py,"digest"=>digest)),
            )
        })
        .await?;
        let pending = io
            .wait(|py| {
                if !owner_matches_login(
                    &db(py)?,
                    uid.into_pyobject(py)?.as_any(),
                    &body.bind(py).getattr("login")?,
                )? {
                    return Err(failure(py, 409, "login", "Введите точный логин учётки.")?);
                }
                py.import("account")?
                    .call_method1("delete_user_data", (uid,))
            })
            .await?;
        Python::attach(|py| {
            py.import("account")?.getattr("log")?.call_method1(
                "info",
                (
                    "пользователь %d: учётка удалена, файлов в очереди %d",
                    uid,
                    &pending,
                ),
            )?;
            Ok(obj!(py,"pending_files"=>pending).into_any().unbind())
        })
    })
}

#[pyfunction]
fn owner_emergency_exit(request: Value, uid: i64, password: Value, agents: bool) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            let digest = request.bind(py).getattr("state")?.getattr("digest")?;
            py.import("auth")?.call_method(
                "confirm_password",
                (uid, password, "аварийный выход"),
                Some(&obj!(py,"digest"=>digest)),
            )
        })
        .await?;
        let (grants, digests, ids) = Python::attach(|py| -> PyResult<_> {
            let request = request.bind(py);
            let auth = py.import("auth")?;
            let access = py.import("project_access")?;
            let events = py.import("security_log")?;
            let options = obj!(py,"detail"=>agents.then_some("agents"),"digest"=>request.getattr("state")?.getattr("digest")?,"ip"=>auth.call_method1("client_ip",(request,))?);
            events.call_method("record", (uid, "emergency"), Some(&options))?;
            let db = db(py)?;
            let (grants, digests, revoked) = write(&db, true, || {
                owner_emergency(
                    &db,
                    uid,
                    agents,
                    &access,
                    &py.import("chat_projects")?.getattr("revoke_all")?,
                )
            })?;
            let digests = PyList::new(py, digests)?;
            owner_end_access(
                uid,
                &auth.call_method1("client_ip", (request,))?,
                &grants,
                &digests,
                &revoked,
                (
                    py.import("bridge")?.getattr("record")?,
                    access.getattr("wake")?,
                    auth.getattr("forget_sessions")?,
                ),
            )?;
            let ids = revoked
                .try_iter()?
                .map(|agent| agent?.get_item("id")?.extract::<i64>())
                .collect::<PyResult<Vec<_>>>()?;
            Ok((grants.len()?, digests.len(), ids))
        })?;
        for id in &ids {
            io.wait(|py| py.import("bridge")?.call_method1("drop", (*id,)))
                .await?;
        }
        Python::attach(|py| {
            py.import("account")?.getattr("log")?.call_method1("info",("пользователь %d: аварийный выход, сессий %d, компьютеров %d, выдач проектов %d",uid,digests,ids.len(),grants))?;
            Ok(py.None())
        })
    })
}

#[pyfunction]
fn owner_revoke_access<'py>(
    py: Python<'py>,
    request: &Obj<'py>,
    uid: i64,
) -> PyResult<Bound<'py, PyDict>> {
    let db = db(py)?;
    let access = py.import("project_access")?;
    let account = py.import("account")?;
    let changes = write(&db, true, || {
        owner_revoke_everything(
            &db,
            uid,
            &access,
            &py.import("chat_projects")?.getattr("revoke_all")?,
            &account.getattr("_file_links")?,
        )
    })?;
    let result = owner_revocation_report(
        request,
        changes,
        (
            access.getattr("notify_revoked")?,
            py.import("security_log")?.getattr("record")?,
            py.import("auth")?.getattr("client_ip")?,
        ),
    )?;
    account.getattr("log")?.call_method1(
        "info",
        (
            "пользователь %d: отозваны все ссылки «Поделиться» — %d, ссылки на файлы — %d",
            uid,
            result.as_any().get_item("shares")?,
            result.as_any().get_item("file_links")?,
        ),
    )?;
    Ok(result)
}

#[pyfunction]
fn owner_live_share<'py>(
    py: Python<'py>,
    share_id: &Obj<'py>,
    request: &Obj<'py>,
) -> PyResult<Bound<'py, PyDict>> {
    match owner_share_address(
        &db(py)?,
        share_id,
        request,
        &py.import("clock")?.call_method0("NOW")?,
        &py.import("security")?.getattr("decrypt")?,
        &py.import("chat_shares")?.getattr("share_url")?,
    ) {
        Err(e) if e.is_instance(py, &py.import("account")?.getattr("InvalidToken")?) => {
            Err(failure(
                py,
                409,
                "share_key",
                "адрес этой ссылки не восстановить — создайте новую",
            )?)
        }
        Err(e) => Err(e),
        Ok(None) => Err(failure(
            py,
            404,
            "not_found",
            "такой ссылки нет — она отключена или истекла",
        )?),
        Ok(Some(value)) => Ok(value),
    }
}

fn projects(request: Value, aid: i64) -> Task {
    Task::new(move |io| async move {
        let reply = io
            .wait(|py| {
                let ask = py.import("claude_code")?.call_method(
                    "ask",
                    (request, aid, "projects"),
                    Some(&obj!(py,"passive"=>true,"quiet"=>true)),
                )?;
                py.import("asyncio")?.call_method1(
                    "wait_for",
                    (ask, py.import("account")?.getattr("ACCESS_NAMES_SEC")?),
                )
            })
            .await;
        Python::attach(|py| {
            let names = match reply {
                Ok(data) => Some(account_project_names(
                    &data
                        .bind(py)
                        .call_method1("get", ("items", PyList::empty(py)))?,
                )?),
                Err(e)
                    if e.is_instance_of::<PyTimeoutError>(py)
                        || e.is_instance(py, &py.import("account")?.getattr("HTTPException")?) =>
                {
                    None
                }
                Err(e) => return Err(e),
            };
            Ok((aid, names).into_pyobject(py)?.into_any().unbind())
        })
    })
}

#[pyfunction]
fn owner_collect_access(request: Value, uid: i64) -> Task {
    Task::new(move |io| async move {
        let (members, shares, aids) = Python::attach(|py| -> PyResult<_> {
            py.import("project_access")?.call_method0("expire")?;
            let shares = py.import("chat_shares")?;
            let registry = (
                shares.getattr("ITEMS")?,
                shares.getattr("GALLERY_FEEDS")?.cast_into()?,
                shares.getattr("SECTIONS")?.cast_into()?,
                shares.getattr("OWUI")?,
            );
            let (members, shares, aids) = owner_access_rows(
                &db(py)?,
                uid,
                &py.import("clock")?.getattr("NOW")?,
                registry,
                &py.import("account")?.getattr("_label")?,
            )?;
            Ok((members.unbind(), shares.unbind(), aids))
        })?;
        let values = if aids.is_empty() {
            None
        } else {
            Some(
                io.wait(|py| {
                    let execute = py.import("studio_native")?.getattr("execute")?;
                    let calls = aids
                        .into_iter()
                        .map(|aid| execute.call1((projects(request.clone_ref(py), aid),)))
                        .collect::<PyResult<Vec<_>>>()?;
                    py.import("asyncio")?
                        .call_method1("gather", PyTuple::new(py, calls)?)
                })
                .await?,
            )
        };
        Python::attach(|py| {
            let names = PyDict::new(py);
            if let Some(values) = values {
                for pair in values.bind(py).try_iter()? {
                    let pair = pair?;
                    names.set_item(pair.get_item(0)?, pair.get_item(1)?)?;
                }
            }
            py.import("chat_projects")?
                .call_method1("expire", (py.import("clock")?.call_method0("NOW")?,))?;
            Ok(owner_access_view(
                &db(py)?,
                uid,
                members.bind(py),
                shares.bind(py),
                &names,
                &py.import("account")?.getattr("_file_links")?,
            )?
            .into_any()
            .unbind())
        })
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(owner_password, m)?)?;
    m.add_function(wrap_pyfunction!(owner_remove_data, m)?)?;
    m.add_function(wrap_pyfunction!(owner_delete_self, m)?)?;
    m.add_function(wrap_pyfunction!(owner_emergency_exit, m)?)?;
    m.add_function(wrap_pyfunction!(owner_revoke_access, m)?)?;
    m.add_function(wrap_pyfunction!(owner_live_share, m)?)?;
    m.add_function(wrap_pyfunction!(owner_collect_access, m)?)?;
    Ok(())
}
