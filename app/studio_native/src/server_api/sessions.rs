//! Начало, возобновление и закрытие сессий HTTP. Сервисы привязаны к текущей
//! базе и к часам приложения, в том числе в фоновых задачах после входа.
use super::{db, now, reject};
use crate::{
    account_requirements::{session_foreign_origin, session_login_page, session_login_paused},
    async_task::{Task, Value},
    bounded_body::collect_body,
    device_settings::{login_identity, session_end},
    http_views::{login_target, render_page, request_origin},
    identity_records::login_failure_count,
    login_forms::login_html,
    login_store::{login_current, login_paused},
    owner_dashboard::login_start,
    session_actions::session_complete,
    session_entry::{session_admin, session_logout},
    session_state::{login_buckets, password_length},
    session_store::{session_forget, session_load, session_remove},
    sqlite::Obj,
};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

#[pyfunction(signature=(user_id, device=None))]
fn login_create_session(
    py: Python<'_>,
    user_id: i64,
    device: Option<Value>,
) -> PyResult<(Obj<'_>, Obj<'_>)> {
    let security = py.import("security")?;
    login_start(
        &db(py)?,
        user_id,
        device.unwrap_or_else(|| py.None()).bind(py),
        now(py)?.extract()?,
        py.import("auth")?.getattr("SESSION_SEC")?.extract()?,
        &security.getattr("new_token")?,
        &security.getattr("digest")?,
    )
}

#[pyfunction(signature=(value,renew=true))]
fn login_active_session<'py>(value: &Obj<'py>, renew: bool) -> PyResult<Obj<'py>> {
    let py = value.py();
    if !value.is_truthy()? {
        return Ok(py.None().into_bound(py));
    }
    let auth = py.import("auth")?;
    let key = py.import("security")?.call_method1("digest", (value,))?;
    let limits = (
        auth.getattr("RENEW_SEC")?.extract()?,
        py.import("lock_policy")?
            .getattr("HEARTBEAT_GRACE")?
            .extract()?,
        auth.getattr("SESSION_SEC")?.extract()?,
    );
    session_load(
        &db(py)?,
        &key,
        &py.import("clock")?.getattr("NOW")?,
        renew,
        limits,
        &auth.getattr("User")?,
    )
}

#[pyfunction(signature=(value,renew=true))]
fn login_session_user<'py>(
    value: &Obj<'py>,
    renew: bool,
) -> PyResult<Option<(Obj<'py>, Obj<'py>)>> {
    let live = login_active_session(value, renew)?;
    if live.is_none() {
        return Ok(None);
    }
    Ok(Some((live.get_item(0)?, live.get_item(1)?)))
}

#[pyfunction(signature=(user_id, keep_digest=None))]
fn login_end_sessions(
    py: Python<'_>,
    user_id: i64,
    keep_digest: Option<Value>,
) -> PyResult<Vec<Obj<'_>>> {
    session_remove(
        &db(py)?,
        user_id,
        keep_digest.unwrap_or_else(|| py.None()).bind(py),
    )
}

#[pyfunction]
fn login_forget_sessions(user_id: i64, digests: &Obj<'_>) -> PyResult<()> {
    if !digests.is_truthy()? {
        return Ok(());
    }
    let py = digests.py();
    session_forget(
        user_id,
        digests,
        &py.import("bridge")?.getattr("forget")?,
        &py.import("owui")?.getattr("forget_session")?,
        py.import("screenlock")?.getattr("CHALLENGES")?.cast()?,
    )
}

#[pyfunction]
fn login_end_session(digest: &Obj<'_>) -> PyResult<Option<i64>> {
    let py = digest.py();
    let user = session_end(&db(py)?, digest)?;
    if let Some(id) = user {
        py.import("auth")?
            .call_method1("forget_sessions", (id, PyList::new(py, [digest])?))?;
    }
    Ok(user)
}

#[pyfunction]
fn login_require_admin<'py>(request: &Obj<'py>) -> PyResult<Obj<'py>> {
    match session_admin(request)? {
        Some(user) => Ok(user),
        None => reject(request.py(), 403, "admin", "только для администратора"),
    }
}

#[pyfunction]
fn login_password_policy(password: &Obj<'_>) -> PyResult<()> {
    let py = password.py();
    let s = py.import("security")?;
    match password_length(
        password.len()?,
        s.getattr("PASSWORD_MIN")?.extract()?,
        s.getattr("PASSWORD_MAX")?.extract()?,
    ) {
        Some((code, message)) => reject(py, 422, code, &message),
        None => Ok(()),
    }
}

#[pyfunction]
fn login_password_valid(uid: &Obj<'_>, pw_hash: &Obj<'_>) -> PyResult<bool> {
    login_current(&db(uid.py())?, uid, pw_hash)
}

#[pyfunction]
fn login_verify_identity(row: Value, password: Value) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            let row = row.bind(py);
            let found = row.is_truthy()?;
            if found && row.get_item("ldap_guid")?.is_truthy()? {
                let ldap = py.import("ldap_auth")?;
                return ldap.call_method1(
                    "query",
                    (
                        ldap.getattr("verify")?,
                        row.get_item("ldap_guid")?,
                        password,
                    ),
                );
            }
            let security = py.import("security")?;
            let hash = if found {
                row.get_item("pw_hash")?
            } else {
                security.getattr("DUMMY_HASH")?
            };
            py.import("asyncio")?.call_method1(
                "to_thread",
                (security.getattr("verify_password")?, password, hash),
            )
        })
        .await
    })
}

#[pyfunction]
fn login_rate_keys<'py>(py: Python<'py>, login: &str, ip: &str) -> PyResult<Bound<'py, PyList>> {
    login_buckets(
        py,
        login,
        ip,
        py.import("state")?
            .getattr("CFG")?
            .getattr("hairpin_ip")?
            .extract()?,
    )
}

#[pyfunction]
fn login_rate_locked(py: Python<'_>, login: &str, ip: &str) -> PyResult<bool> {
    session_login_paused(
        login_rate_keys(py, login, ip)?.as_any(),
        &py.import("auth")?.getattr("locked_key")?,
    )
}

#[pyfunction]
fn login_key_locked(key: &Obj<'_>) -> PyResult<bool> {
    let py = key.py();
    let auth = py.import("auth")?;
    login_paused(
        &db(py)?,
        key,
        now(py)?.extract()?,
        auth.getattr("LOCK_SEC")?.extract()?,
        auth.getattr("LOCK_FAILS")?.extract()?,
        &auth.getattr("_bucket")?,
    )
}

fn failures<'py>(subject: &Obj<'py>, kind: &str) -> PyResult<Obj<'py>> {
    let py = subject.py();
    let key = py
        .import("auth")?
        .call_method1("_bucket", ((kind, subject),))?;
    login_failure_count(&db(py)?, &key)
}

#[pyfunction]
fn login_password_failures<'py>(uid: &Obj<'py>) -> PyResult<Obj<'py>> {
    failures(uid, "pw")
}

#[pyfunction]
fn login_pair_failures<'py>(login: &Obj<'py>) -> PyResult<Obj<'py>> {
    failures(login, "pair")
}

#[pyfunction]
fn login_lookup_name<'py>(value: &Obj<'py>) -> PyResult<Obj<'py>> {
    login_identity(&db(value.py())?, value)
}

#[pyfunction(signature=(name,error=""))]
fn login_render_page(py: Python<'_>, name: &str, error: &str) -> PyResult<String> {
    let auth = py.import("auth")?;
    Ok(render_page(
        auth.getattr("_PAGES")?.get_item(name)?.extract()?,
        name == "offline.html",
        auth.getattr("STATIC_VERSION")?.extract()?,
        error,
        auth.getattr("MODULE_IMPORTS")?.extract()?,
        auth.getattr("MODULE_PRELOADS")?.extract()?,
    ))
}

#[pyfunction]
fn login_destination(py: Python<'_>, value: &str) -> PyResult<String> {
    let auth = py.import("auth")?;
    let oidc = py.import("cleaner_oidc")?;
    login_target(
        value,
        &auth.getattr("PAGE_SECTIONS")?,
        auth.getattr("NEXT_MAX")?.extract()?,
        oidc.getattr("LOGIN_NEXT")?.extract()?,
        oidc.getattr("RESUME_PATH")?.extract()?,
    )
}

#[pyfunction(signature=(error="",status=200,login="",*,sso=false))]
fn login_page_response<'py>(
    py: Python<'py>,
    error: &str,
    status: u16,
    login: &str,
    sso: bool,
) -> PyResult<Obj<'py>> {
    let auth = py.import("auth")?;
    let page = auth.call_method1("page", ("login.html", error))?;
    let target = if sso {
        py.import("cleaner_oidc")?
            .getattr("LOGIN_NEXT")?
            .extract::<String>()?
    } else {
        String::new()
    };
    let body = login_html(page.extract()?, login, &target);
    auth.call_method(
        "HTMLResponse",
        (body,),
        Some(&obj!(py,"status_code"=>status,"headers"=>obj!(py,"Cache-Control"=>"no-store"))),
    )
}

#[pyfunction]
fn login_origin(request: &Obj<'_>) -> PyResult<Option<String>> {
    let py = request.py();
    let cfg = py.import("state")?.getattr("CFG")?;
    let managed = py.import("site_https")?.call_method0("origin")?;
    let host = request
        .getattr("headers")?
        .call_method1("get", ("host", ""))?;
    Ok(request_origin(
        cfg.getattr("origin")?.extract()?,
        cfg.getattr("alternate_origin")?.extract()?,
        managed.extract()?,
        host.extract()?,
    ))
}

#[pyfunction]
fn login_foreign_origin(request: &Obj<'_>) -> PyResult<bool> {
    session_foreign_origin(
        request,
        &request.py().import("auth")?.getattr("request_origin")?,
    )
}

#[pyfunction]
fn login_small_body(request: Value, limit: usize) -> Task {
    Task::new(move |io| async move {
        let stream = Python::attach(|py| {
            py.import("builtins")?
                .call_method1("aiter", (request.call_method0(py, "stream")?,))
                .map(Bound::unbind)
        })?;
        let body = collect_body(io, stream, limit).await?;
        Python::attach(|py| {
            if !body.is_none(py) {
                py.import("auth")?.call_method1("recheck", (request,))?;
            }
            Ok(body)
        })
    })
}

#[pyfunction]
fn login_initial_page<'py>(request: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = request.py();
    let a = py.import("auth")?;
    session_login_page(
        request,
        &a.getattr("COOKIE")?,
        py.import("cleaner_oidc")?.as_any(),
        &a.getattr("session_user")?,
        &a.getattr("RedirectResponse")?,
        &a.getattr("_login_page")?,
    )
}

#[pyfunction(signature=(uid,request,next_="",*,as_json=false))]
fn login_finish_request<'py>(
    uid: &Obj<'py>,
    request: &Obj<'py>,
    next_: &str,
    as_json: bool,
) -> PyResult<Obj<'py>> {
    let py = request.py();
    let a = py.import("auth")?;
    session_complete(
        uid,
        request,
        (next_.into_pyobject(py)?.into_any(), as_json),
        (
            a.getattr("COOKIE")?,
            a.call_method1("client_ip", (request,))?,
            py.import("email_accounts")?.into_any(),
        ),
        (
            py.import("security")?.getattr("digest")?,
            a.getattr("end_session")?,
            a.getattr("create_session")?,
            py.import("session_devices")?.getattr("remember")?,
        ),
        (
            a.getattr("RedirectResponse")?,
            a.getattr("JSONResponse")?,
            a.getattr("login_target")?,
            a.getattr("_set_cookie")?,
            a.getattr("clear_file_cookie")?,
            a.getattr("BackgroundTask")?,
        ),
        (
            py.import("security_log")?.getattr("record")?,
            a.getattr("log")?,
            py.import("clock")?.getattr("NOW")?,
        ),
    )
}

#[pyfunction]
fn login_exit_request<'py>(request: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = request.py();
    let a = py.import("auth")?;
    if a.call_method1("foreign_origin", (request,))?.is_truthy()? {
        return a.call_method1("_login_page", ("Запрос пришёл с чужого сайта", 403));
    }
    session_logout(
        request,
        &a.getattr("COOKIE")?,
        &a.getattr("CLEAR_CACHE")?,
        (
            py.import("security")?.getattr("digest")?,
            a.getattr("end_session")?,
            py.import("security_log")?.getattr("record")?,
            a.getattr("client_ip")?,
        ),
        (
            a.getattr("RedirectResponse")?,
            a.getattr("clear_file_cookie")?,
        ),
    )
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    functions!(
        m,
        login_create_session,
        login_active_session,
        login_session_user,
        login_end_sessions,
        login_forget_sessions,
        login_end_session,
        login_require_admin,
        login_password_policy,
        login_password_valid,
        login_verify_identity,
        login_rate_keys,
        login_rate_locked,
        login_key_locked,
        login_password_failures,
        login_pair_failures,
        login_lookup_name,
        login_render_page,
        login_destination,
        login_page_response,
        login_origin,
        login_foreign_origin,
        login_small_body,
        login_initial_page,
        login_finish_request,
        login_exit_request
    )
}
