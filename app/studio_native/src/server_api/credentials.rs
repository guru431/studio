//! Учётная запись, блокировка экрана, ключи устройства и второй фактор.
//! Криптографические операции выполняют исходные библиотеки webauthn и hmac.
use super::{Dict, db, http, now, reject, uid};
use crate::{
    account_requirements::{
        authenticator_available, authenticator_passkey_login, session_passkey_origin,
    },
    admin_flow::confirm,
    agent_json::json_decode,
    async_task::{Task, Value},
    delivery_checks::mail_authenticator_notice,
    device_updates::screen_seen,
    identity_records::authenticator_challenge,
    mail_store::authenticator_clear,
    screen_store::{screen_descriptors, screen_snapshot, screen_unlock},
    server_fields::authenticator_uri,
    session_actions::{authenticator_code, session_heartbeat},
    session_entry::{authenticator_issue_challenge, authenticator_notice, authenticator_state},
    session_rules::{authenticator_accept, authenticator_attempt, authenticator_match},
    session_state::{challenge_issue, challenge_take},
    sqlite::Obj,
};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict};

fn digest<'py>(request: &Obj<'py>) -> PyResult<Obj<'py>> {
    request.getattr("state")?.getattr("digest")
}

#[pyfunction]
fn lock_mark_seen(request: &Obj<'_>, value: &Obj<'_>) -> PyResult<()> {
    screen_seen(&db(request.py())?, value, &digest(request)?)
}

#[pyfunction]
fn lock_mark_open(request: &Obj<'_>, now: f64) -> PyResult<()> {
    screen_unlock(
        &db(request.py())?,
        uid(request)?.extract()?,
        &digest(request)?,
        now,
    )
}

#[pyfunction(signature=(request,kind,detail=None))]
fn lock_record_event(request: &Obj<'_>, kind: &str, detail: Option<Value>) -> PyResult<()> {
    let py = request.py();
    let ip = py.import("auth")?.call_method1("client_ip", (request,))?;
    py.import("security_log")?.call_method(
        "record",
        (uid(request)?, kind),
        Some(&obj!(py,"detail"=>detail,"digest"=>digest(request)?,"ip"=>ip)),
    )?;
    Ok(())
}

#[pyfunction]
fn lock_forget_workspace(request: &Obj<'_>) -> PyResult<()> {
    let py = request.py();
    let lock = py.import("lock_policy")?;
    let key = digest(request)?;
    let policy = lock.call_method1("session", (&key,))?;
    if policy.is_truthy()?
        && lock
            .call_method1("protected", (policy, "code"))?
            .is_truthy()?
    {
        py.import("lifecycle")?
            .call_method1("lock_screen", (uid(request)?, key))?;
    }
    Ok(())
}

#[pyfunction]
fn lock_relying_party<'py>(request: &Obj<'py>) -> PyResult<(Obj<'py>, Obj<'py>)> {
    let py = request.py();
    match session_passkey_origin(
        request,
        &py.import("auth")?.getattr("request_origin")?,
        &py.import("screenlock")?.getattr("urlparse")?,
    )? {
        Some(target) => Ok(target),
        None => reject(
            py,
            400,
            "origin",
            "Адрес Студии не разрешён для ключа входа",
        ),
    }
}

#[pyfunction]
fn lock_issue_challenge<'py>(
    digest: &Obj<'py>,
    kind: &Obj<'py>,
    origin: &Obj<'py>,
) -> PyResult<Bound<'py, PyBytes>> {
    let py = digest.py();
    let m = py.import("screenlock")?;
    let challenge = m.getattr("secrets")?.call_method1("token_bytes", (32,))?;
    challenge_issue(
        m.getattr("CHALLENGES")?.cast()?,
        (digest, kind, origin).into_pyobject(py)?.as_any(),
        challenge.cast()?,
        &now(py)?,
        m.getattr("CHALLENGE_SEC")?.extract()?,
    )
}

#[pyfunction]
fn lock_take_challenge<'py>(
    digest: &Obj<'py>,
    kind: &Obj<'py>,
    origin: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let py = digest.py();
    let m = py.import("screenlock")?;
    challenge_take(
        m.getattr("CHALLENGES")?.cast()?,
        (digest, kind, origin).into_pyobject(py)?.as_any(),
        now(py)?.extract()?,
        m.getattr("CHALLENGE_SEC")?.extract()?,
    )
}

#[pyfunction(signature=(uid,sign_in_rp=None))]
fn lock_key_descriptors(
    py: Python<'_>,
    uid: i64,
    sign_in_rp: Option<Value>,
) -> PyResult<Vec<Obj<'_>>> {
    let m = py.import("screenlock")?;
    screen_descriptors(
        &db(py)?,
        uid,
        sign_in_rp.unwrap_or_else(|| py.None()).bind(py),
        &m.getattr("PublicKeyCredentialDescriptor")?,
        &m.getattr("webauthn")?.getattr("base64url_to_bytes")?,
        &m.getattr("AuthenticatorTransport")?,
    )
}

fn active<'py>(py: Python<'py>, state: Option<Dict<'py>>) -> PyResult<Dict<'py>> {
    match state {
        Some(view) => Ok(view),
        None => reject(py, 401, "login", "нужен вход"),
    }
}

#[pyfunction(signature=(uid,digest,csrf,section=None))]
fn lock_state_view<'py>(
    uid: i64,
    digest: &Obj<'py>,
    csrf: Obj<'py>,
    section: Option<Value>,
) -> PyResult<Dict<'py>> {
    let py = digest.py();
    let lock = py.import("lock_policy")?;
    let view = screen_snapshot(
        &db(py)?,
        uid,
        digest,
        &lock.getattr("session")?,
        &py.import("clock")?.getattr("NOW")?,
        section.unwrap_or_else(|| py.None()).bind(py),
        (
            lock.getattr("HEARTBEAT_GRACE")?.extract()?,
            csrf,
            py.import("screenlock")?.getattr("PIN_FAILS")?.extract()?,
        ),
    )?;
    active(py, view)
}

#[pyfunction]
fn lock_heartbeat<'py>(request: &Obj<'py>, body: &Obj<'py>) -> PyResult<Dict<'py>> {
    let py = request.py();
    let a = py.import("auth")?;
    let view = session_heartbeat(
        &db(py)?,
        request,
        body,
        py.import("lock_policy")?.as_any(),
        (
            py.import("session_devices")?.getattr("remember")?,
            a.getattr("client_ip")?,
            a.getattr("device_class")?,
            py.import("clock")?.getattr("NOW")?,
        ),
    )?;
    active(py, view)
}

fn options<'py>(
    screen: &Bound<'py, PyModule>,
    method: &str,
    params: &Dict<'py>,
) -> PyResult<Obj<'py>> {
    let provider = screen.getattr("webauthn")?;
    let result = provider.call_method(method, (), Some(params))?;
    json_decode(&provider.call_method1("options_to_json", (result,))?)
}

fn verification<'py>(screen: &Bound<'py, PyModule>) -> PyResult<Obj<'py>> {
    screen
        .getattr("UserVerificationRequirement")?
        .getattr("REQUIRED")
}

#[pyfunction]
fn lock_assertion_options<'py>(
    rp_id: &Obj<'py>,
    challenge: &Obj<'py>,
    allowed: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = rp_id.py();
    let m = py.import("screenlock")?;
    options(
        &m,
        "generate_authentication_options",
        &obj!(py,"rp_id"=>rp_id,"challenge"=>challenge,"allow_credentials"=>allowed,
        "user_verification"=>verification(&m)?),
    )
}

#[pyfunction]
fn lock_registration_options(request: Value, body: Value) -> Task {
    Task::new(move |io| async move {
        let (user, id, password) = Python::attach(|py| -> PyResult<_> {
            let user = request.bind(py).getattr("state")?.getattr("user")?;
            let password = body.bind(py).getattr("password")?;
            let password = if password.is_truthy()? {
                password.unbind()
            } else {
                "".into_pyobject(py)?.into_any().unbind()
            };
            let id = user.getattr("id")?.extract()?;
            Ok((user.unbind(), id, password))
        })?;
        confirm(&io, &request, id, password, "ключ").await?;
        Python::attach(|py| {
            let m = py.import("screenlock")?;
            let (rp, origin): (Obj<'_>, Obj<'_>) = m.call_method1("_rp", (&request,))?.extract()?;
            let login = user.getattr(py, "login")?;
            let challenge =
                m.call_method1("_issue", (digest(request.bind(py))?, "register", origin))?;
            let selection=m.call_method("AuthenticatorSelectionCriteria",(),Some(&obj!(py,
                "authenticator_attachment"=>m.getattr("AuthenticatorAttachment")?.getattr("PLATFORM")?,
                "resident_key"=>m.getattr("ResidentKeyRequirement")?.getattr("PREFERRED")?,
                "user_verification"=>verification(&m)?)))?;
            options(&m,"generate_registration_options",&obj!(py,
                "rp_id"=>rp,"rp_name"=>"Студия","user_name"=>&login,"user_display_name"=>&login,
                "user_id"=>PyBytes::new(py,format!("studio-{id}").as_bytes()),"challenge"=>challenge,
                "attestation"=>m.getattr("AttestationConveyancePreference")?.getattr("NONE")?,
                "authenticator_selection"=>selection,"exclude_credentials"=>m.call_method1("_descriptors",(id,))?)).map(Bound::unbind)
        })
    })
}

#[pyfunction]
fn totp_code_at(secret: &Obj<'_>, counter: u64) -> PyResult<String> {
    let py = secret.py();
    authenticator_code(
        secret,
        counter,
        py.import("totp")?.getattr("DIGITS")?.extract()?,
        &py.import("hmac")?.getattr("digest")?,
    )
}

#[pyfunction(signature=(secret,code,now,after=-1))]
fn totp_matching_step(
    secret: &Obj<'_>,
    code: &Obj<'_>,
    now: f64,
    after: i64,
) -> PyResult<Option<i64>> {
    let py = secret.py();
    let m = py.import("totp")?;
    authenticator_match(
        secret,
        code,
        now,
        after,
        (
            m.getattr("STEP")?.extract()?,
            m.getattr("WINDOW")?.extract()?,
        ),
        &m.getattr("code_at")?,
        &py.import("hmac")?.getattr("compare_digest")?,
    )
}

fn read_totp<'py>(uid: &Obj<'py>) -> PyResult<(&'static str, Option<Obj<'py>>)> {
    let py = uid.py();
    authenticator_state(
        &db(py)?,
        uid,
        &py.import("security")?.getattr("decrypt")?,
        &py.import("base64")?.getattr("b32decode")?,
        &py.import("totp")?.getattr("InvalidToken")?,
    )
}

#[pyfunction]
fn totp_secret<'py>(uid: &Obj<'py>) -> PyResult<Option<Obj<'py>>> {
    Ok(read_totp(uid)?.1)
}

#[pyfunction]
fn totp_status(uid: &Obj<'_>) -> PyResult<&'static str> {
    Ok(read_totp(uid)?.0)
}

#[pyfunction]
fn totp_enabled(uid: &Obj<'_>) -> PyResult<bool> {
    let py = uid.py();
    let m = py.import("totp")?;
    let state = m.call_method1("status", (uid,))?;
    if state.eq("reenter")? {
        m.getattr("log")?
            .call_method1("warning", ("totp: cannot read secret for user %d", uid))?;
    }
    authenticator_available(state.extract()?, &http(py)?)
}

#[pyfunction]
fn totp_accept(uid: &Obj<'_>, code: &str, ip: &Obj<'_>) -> PyResult<bool> {
    let py = uid.py();
    let m = py.import("totp")?;
    let (ok, backup) = authenticator_accept(
        &db(py)?,
        uid,
        code,
        (
            m.getattr("DIGITS")?.extract()?,
            m.getattr("BACKUP_ALPHABET")?.extract()?,
        ),
        (
            m.getattr("_secret")?,
            py.import("clock")?.getattr("NOW")?,
            m.getattr("matching_step")?,
            m.getattr("_backup_digest")?,
        ),
    )?;
    if backup {
        py.import("security_log")?.call_method(
            "record",
            (uid, "totp_backup_used"),
            Some(&obj!(py,"ip"=>ip)),
        )?;
    }
    Ok(ok)
}

#[pyfunction]
fn totp_verify_code(uid: i64, code: &Obj<'_>, source: &Obj<'_>, ip: &Obj<'_>) -> PyResult<bool> {
    let py = code.py();
    let m = py.import("totp")?;
    authenticator_attempt(
        uid,
        code,
        source,
        ip,
        (
            m.getattr("FAILS")?.extract()?,
            m.getattr("FAIL_SEC")?.extract()?,
        ),
        py.import("email_accounts")?.as_any(),
        (
            m.getattr("_accept")?,
            py.import("security_log")?.getattr("record")?,
            m.getattr("_fail_notice")?,
        ),
    )
}

#[pyfunction]
fn totp_notice(uid: &Obj<'_>) -> PyResult<()> {
    let py = uid.py();
    let m = py.import("totp")?;
    let recipient = authenticator_notice(
        &db(py)?,
        uid,
        m.getattr("FAIL_SEC")?.extract()?,
        &m.getattr("FAIL_PUSH")?,
        (
            py.import("email_accounts")?.getattr("throttle")?,
            http(py)?,
            py.import("push")?.into_any(),
            py.import("account_mail")?.into_any(),
        ),
    )?;
    if let Some(email) = recipient {
        mail_authenticator_notice(uid.extract()?, email.unbind(), m.getattr("TASKS")?.cast()?)?
    }
    Ok(())
}

#[pyfunction]
fn totp_challenge<'py>(uid: &Obj<'py>, request: &Obj<'py>, next_: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = uid.py();
    authenticator_issue_challenge(
        &db(py)?,
        uid,
        request,
        next_,
        py.import("email_accounts")?.as_any(),
        &py.import("auth")?.getattr("client_ip")?,
    )
}

#[pyfunction]
fn totp_is_challenge(token: &Obj<'_>) -> PyResult<bool> {
    let py = token.py();
    Ok(token.is_truthy()?
        && !authenticator_challenge(
            &db(py)?,
            &py.import("security")?.call_method1("digest", (token,))?,
        )?
        .is_none())
}

#[pyfunction]
fn totp_passkey_request<'py>(request: &Obj<'py>) -> PyResult<(Obj<'py>, Obj<'py>)> {
    let py = request.py();
    authenticator_passkey_login(
        request,
        py.import("email_accounts")?.as_any(),
        &py.import("totp")?.getattr("enabled")?,
    )
}

#[pyfunction]
fn totp_uri(py: Python<'_>, secret_b32: &str, login: &str) -> PyResult<String> {
    let m = py.import("totp")?;
    let origin = py.import("state")?.getattr("CFG")?.getattr("origin")?;
    let host = m.call_method1("urlsplit", (origin,))?.getattr("hostname")?;
    Ok(authenticator_uri(
        secret_b32,
        login,
        host.extract::<Option<&str>>()?.unwrap_or(""),
        m.getattr("ISSUER")?.extract()?,
        m.getattr("DIGITS")?.extract()?,
        m.getattr("STEP")?.extract()?,
    ))
}

#[pyfunction]
fn totp_clear(py: Python<'_>, uid: i64) -> PyResult<()> {
    authenticator_clear(&db(py)?, uid)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    functions!(
        m,
        lock_mark_seen,
        lock_mark_open,
        lock_record_event,
        lock_forget_workspace,
        lock_relying_party,
        lock_issue_challenge,
        lock_take_challenge,
        lock_key_descriptors,
        lock_state_view,
        lock_heartbeat,
        lock_assertion_options,
        lock_registration_options,
        totp_code_at,
        totp_matching_step,
        totp_secret,
        totp_status,
        totp_enabled,
        totp_accept,
        totp_verify_code,
        totp_notice,
        totp_challenge,
        totp_is_challenge,
        totp_passkey_request,
        totp_uri,
        totp_clear
    )
}
