//! Вход в Cleaner через зарегистрированного клиента. Для подписи и
//! проверки токенов используются прежние адаптеры cryptography и hmac.
use super::{Dict, Obj, db};
use crate::cleaner_identity::{
    cleaner_continuation_cookie, cleaner_login_response, cleaner_pending_flow,
};
use crate::cleaner_login::{cleaner_access_grant, cleaner_exchange};
use pyo3::exceptions::{PyTypeError, PyValueError};
use pyo3::prelude::*;

#[pyfunction]
#[pyo3(signature=(session_digest,prefix,*,workspace))]
fn cleaner_issue_grant(
    session_digest: &Obj<'_>,
    prefix: &str,
    workspace: bool,
) -> PyResult<Option<String>> {
    let py = session_digest.py();
    let app = py.import("cleaner_oidc")?;
    let security = py.import("security")?;
    let cfg = app.call_method0("_settings")?;
    let binding = py
        .import("functools")?
        .call_method1("partial", (app.getattr("_client_binding")?, &cfg))?;
    let callbacks = (
        py.import("lock_policy")?.getattr("locked")?,
        security.getattr("new_token")?,
        security.getattr("digest")?,
        binding,
    );
    let options = (
        prefix,
        workspace,
        app.getattr("MANUAL_TOKEN_AGE")?.extract()?,
    );
    cleaner_access_grant(
        &db(py)?,
        &cfg,
        session_digest,
        py.import("clock")?.call_method0("NOW")?.extract()?,
        options,
        callbacks,
        &py.import("hmac")?.getattr("digest")?,
    )
}

fn data_key(py: Python<'_>) -> PyResult<Obj<'_>> {
    py.import("state")?.getattr("CFG")?.getattr("data_key")
}

#[pyfunction]
fn cleaner_pending_login<'py>(request: &Obj<'py>) -> PyResult<Option<Obj<'py>>> {
    let py = request.py();
    let app = py.import("cleaner_oidc")?;
    let cfg = app.call_method0("_settings")?;
    let token = request
        .getattr("cookies")?
        .call_method1("get", (app.getattr("CONTINUATION")?, ""))?;
    let hooks = (app.getattr("Fernet")?, app.getattr("Flow")?);
    match cleaner_pending_flow(
        &cfg,
        &token,
        app.getattr("CONTINUATION_AGE")?.extract()?,
        &py.import("clock")?.getattr("NOW")?,
        &data_key(py)?,
        hooks,
    ) {
        Err(err)
            if err.is_instance_of::<PyTypeError>(py)
                || err.is_instance_of::<PyValueError>(py)
                || err.matches(py, &app.getattr("InvalidToken")?)? =>
        {
            Ok(None)
        }
        result => result,
    }
}

#[pyfunction]
fn cleaner_resume_at<'py>(
    cfg: &Obj<'py>,
    flow: &Obj<'py>,
    target: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = cfg.py();
    let app = py.import("cleaner_oidc")?;
    let cipher = app.call_method1("Fernet", (data_key(py)?,))?;
    let cookie = cleaner_continuation_cookie(
        cfg,
        flow,
        &cipher,
        &py.import("clock")?.getattr("NOW")?,
        &app.getattr("CONTINUATION")?,
        app.getattr("CONTINUATION_AGE")?.extract()?,
    )?;
    app.getattr("_issuer")?
        .call_method1("continuation", (target, cookie))
}

#[pyfunction]
#[pyo3(signature=(cfg,request,flow,*,resumed=false,silent=false))]
fn cleaner_authorize_login<'py>(
    cfg: &Obj<'py>,
    request: &Obj<'py>,
    flow: &Obj<'py>,
    resumed: bool,
    silent: bool,
) -> PyResult<Obj<'py>> {
    let py = cfg.py();
    let app = py.import("cleaner_oidc")?;
    let auth = py.import("auth")?;
    let security = py.import("security")?;
    let cookie = request
        .getattr("cookies")?
        .call_method1("get", (auth.getattr("COOKIE")?,))?;
    let options = (resumed, silent, app.getattr("CODE_AGE")?.extract()?);
    let checks = (
        auth.getattr("session_user")?,
        py.import("email_accounts")?.getattr("has_email")?,
        security.getattr("digest")?,
        py.import("lock_policy")?.getattr("locked")?,
    );
    let issue = (
        py.import("clock")?.getattr("NOW")?,
        security.getattr("new_token")?,
        security.getattr("digest")?,
        app.getattr("_client_binding")?,
    );
    let respond = (
        app.getattr("_continue_at")?,
        app.getattr("_return")?,
        app.getattr("RedirectResponse")?,
        app.getattr("HEADERS")?,
    );
    cleaner_login_response(
        &db(py)?,
        cfg,
        flow,
        &cookie,
        options,
        checks,
        (issue, respond),
    )
}

#[pyfunction]
fn cleaner_exchange_code<'py>(
    cfg: &Obj<'py>,
    code: &Obj<'py>,
    verifier: &Obj<'py>,
) -> PyResult<Option<Dict<'py>>> {
    let py = cfg.py();
    let app = py.import("cleaner_oidc")?;
    let security = py.import("security")?;
    let callbacks = (
        security.getattr("digest")?,
        app.getattr("_client_binding")?,
        py.import("hmac")?.getattr("compare_digest")?,
        py.import("lock_policy")?.getattr("locked")?,
        security.getattr("new_token")?,
        app.getattr("_id_token")?,
    );
    cleaner_exchange(
        &db(py)?,
        code,
        verifier,
        py.import("clock")?.call_method0("NOW")?.extract()?,
        app.getattr("ACCESS_TOKEN_AGE")?.extract()?,
        cfg,
        callbacks,
    )
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(cleaner_issue_grant, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_pending_login, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_resume_at, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_authorize_login, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_exchange_code, m)?)
}
