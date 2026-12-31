//! Ordered request checks, recording successful logins, and passkeys.
//! The caller supplies authentication and WebAuthn primitives.
use crate::account_delivery::login_family;
use crate::agent_json::default_json;
use crate::devices::session_device;
use crate::http_views::device_class;
use crate::sqlite::{Db, Obj};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};
type Gate<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type Login<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type Device<'py> = (
    Obj<'py>,
    Option<&'static str>,
    Option<String>,
    Option<String>,
    bool,
);

#[pyfunction]
pub(super) fn session_gate<'py>(
    request: &Obj<'py>,
    uid: &Obj<'py>,
    csrf: &Obj<'py>,
    screen: bool,
    settings: Gate<'py>,
    checks: Gate<'py>,
) -> PyResult<(u16, Option<Obj<'py>>)> {
    let (cookie, header, mail_paths, screen_paths) = settings;
    let (compare, digest, has_mail, blocks) = checks;
    if request.getattr("method")?.ne("GET")? {
        let sent = request
            .getattr("headers")?
            .call_method1("get", (header, ""))?;
        if !compare
            .call1((
                sent.call_method1("encode", ("utf-8",))?,
                csrf.call_method1("encode", ("utf-8",))?,
            ))?
            .is_truthy()?
        {
            return Ok((403, None));
        }
    }
    let key = digest.call1((request.getattr("cookies")?.get_item(cookie)?,))?;
    let path = request.getattr("url")?.getattr("path")?;
    if !has_mail.call1((uid,))?.is_truthy()?
        && !mail_paths.contains(&path)?
        && !screen_paths.contains(&path)?
    {
        return Ok((428, None));
    }
    let restricted = screen
        && !screen_paths.contains(path)?
        && blocks.call1((request, uid, &key))?.is_truthy()?;
    Ok((if restricted { 423 } else { 200 }, Some(key)))
}

#[pyfunction]
pub(super) fn login_device<'py>(
    uid: &Obj<'py>,
    replaced: &Obj<'py>,
    agent: Option<&str>,
    ip: &Obj<'py>,
    callbacks: Login<'py>,
) -> PyResult<Device<'py>> {
    let (digest, end, start, remember, notice, record) = callbacks;
    if replaced.is_truthy()? {
        end.call1((digest.call1((replaced,))?,))?;
    }
    let device = device_class(agent);
    let value = start.call1((uid, device))?.get_item(0)?;
    let key = digest.call1((&value,))?;
    remember.call1((&key, agent, ip))?;
    let (browser, system, _) = session_device(agent);
    // Compare with previous logins before recording the new event. Ignore browser versions.
    let family = login_family(browser.as_deref());
    let due = notice.call1((uid, device, family, ip))?.is_truthy()?;
    record.call(
        (uid, "login"),
        Some(&obj!(uid.py(),"digest"=>key,"ip"=>ip,"detail"=>family)),
    )?;
    Ok((value, device, browser, system, due))
}

#[pyfunction]
pub(super) fn passkey_assert<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    credential: &Obj<'py>,
    challenge: &Obj<'py>,
    scope: (Obj<'py>, Obj<'py>, bool),
    verify: &Obj<'py>,
    now: &Obj<'py>,
) -> PyResult<()> {
    let (rp, origin, sign_in) = scope;
    let id = credential.call_method1("get", ("id",))?;
    let refusal = || PyValueError::new_err("нет вызова или ключа");
    if !id.is_instance_of::<PyString>() {
        return Err(refusal());
    }
    let row = db.one(
        "SELECT id, public_key, sign_count FROM passkeys WHERE id = ? AND user_id = ? \
           AND (? = 0 OR login_rp_id = ?)",
        (id, uid, sign_in, &rp),
    )?;
    if challenge.is_none() || row.is_none() {
        return Err(refusal());
    }
    let args = obj!(db.py(),"credential"=>credential, "expected_challenge"=>challenge, "expected_rp_id"=>rp,
                 "expected_origin"=>origin,"credential_public_key"=>row.get_item("public_key")?,
                 "credential_current_sign_count"=>row.get_item("sign_count")?,"require_user_verification"=>true);
    let verified = verify.call((), Some(&args))?;
    db.run(
        "UPDATE passkeys SET sign_count = ?, used = ? WHERE id = ?",
        (
            verified.getattr("new_sign_count")?,
            now.call0()?,
            row.get_item("id")?,
        ),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn passkey_register<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    id: &Obj<'py>,
    verified: &Obj<'py>,
    body: &Obj<'py>,
    allowed: &Obj<'py>,
    scope: (Obj<'py>, Obj<'py>),
) -> PyResult<()> {
    let (now, rp) = scope;
    let sent = body
        .getattr("credential")?
        .get_item("response")?
        .call_method1("get", ("transports",))?;
    let transports = PyList::empty(db.py());
    if let Ok(items) = sent.cast::<PyList>() {
        for value in items {
            if value.is_instance_of::<PyString>() && allowed.contains(&value)? {
                transports.append(value)?;
            }
        }
    }
    let origin = body.getattr("sign_in")?.is_truthy()?.then_some(rp);
    db.run("INSERT INTO passkeys(id, user_id, public_key, sign_count, transports, name, created, login_rp_id) \
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)",(id,uid,verified.getattr("credential_public_key")?,verified.getattr("sign_count")?,
             default_json(transports.as_any())?,body.getattr("name")?,now,origin))?;
    Ok(())
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(session_gate, m)?)?;
    m.add_function(wrap_pyfunction!(login_device, m)?)?;
    m.add_function(wrap_pyfunction!(passkey_assert, m)?)?;
    m.add_function(wrap_pyfunction!(passkey_register, m)?)?;
    Ok(())
}
