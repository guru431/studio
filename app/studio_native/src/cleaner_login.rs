//! Cleaner authorization, one-time grants and code exchange. The server signs inside
//! the transaction so a failed signature can never leave a usable access token.
use crate::oidc_store::{oidc_code_owner, oidc_session, oidc_store_access, oidc_store_grant};
use crate::sqlite::{Db, Obj};
use base64::{Engine, engine::general_purpose::URL_SAFE_NO_PAD};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict};
use sha2::{Digest, Sha256};

type Decision<'py> = (Option<Obj<'py>>, Option<&'static str>);

#[pyfunction]
pub(super) fn cleaner_authorize<'py>(
    cookie: &Obj<'py>,
    resumed: bool,
    silent: bool,
    session: &Obj<'py>,
    has_mail: &Obj<'py>,
    digest: &Obj<'py>,
    locked: &Obj<'py>,
) -> PyResult<Decision<'py>> {
    let live = session.call((cookie,), Some(&obj!(cookie.py(), "renew"=>false)))?;
    if live.is_none() {
        return Ok((
            None,
            Some(if resumed || silent {
                "login_required"
            } else {
                "login"
            }),
        ));
    }
    let uid = live.get_item(0)?.getattr("id")?;
    if !has_mail.call1((uid,))?.is_truthy()? {
        return Ok((None, Some("interaction_required")));
    }
    let key = digest.call1((cookie,))?;
    if locked.call1((&key, "cleaner"))?.is_truthy()? {
        return Ok((
            None,
            Some(if silent {
                "interaction_required"
            } else {
                "unlock"
            }),
        ));
    }
    Ok((Some(key), None))
}

type Grant<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);

#[pyfunction]
fn cleaner_client_binding(cfg: &Obj<'_>) -> PyResult<String> {
    let mut digest = Sha256::new();
    for (i, attr) in ["issuer", "redirect_uri", "secret"].iter().enumerate() {
        if i != 0 {
            digest.update([0]);
        }
        digest.update(cfg.getattr(*attr)?.extract::<String>()?.as_bytes());
    }
    Ok(crate::digests::hex(digest.finalize().into()))
}

#[pyfunction]
fn cleaner_grant<'py>(
    db: &Obj<'py>,
    session: &Obj<'py>,
    now: f64,
    age: f64,
    prefix: &str,
    scope: &str,
    callbacks: Grant<'py>,
) -> PyResult<Option<String>> {
    let (locked, generate, digest, binding) = callbacks;
    let Some(source) = oidc_session(db, session, now + 1.0, &locked)? else {
        return Ok(None);
    };
    let token = format!("{prefix}{}", generate.call0()?.extract::<&str>()?);
    let key = digest.call1((&token,))?;
    let client =
        format!("{scope}{}", binding.call0()?.extract::<&str>()?).into_pyobject(db.py())?;
    oidc_store_grant(db, &key, session, client.as_any(), &source, now, age)?;
    Ok(Some(token))
}

/// Workspace tickets are handed to Cleaner directly. The manual API also needs
/// a proof of origin, while only the ticket digest is stored for redemption.
#[pyfunction]
pub(super) fn cleaner_access_grant<'py>(
    db: &Obj<'py>,
    cfg: &Obj<'py>,
    session: &Obj<'py>,
    now: f64,
    options: (&str, bool, f64),
    callbacks: Grant<'py>,
    mac: &Obj<'py>,
) -> PyResult<Option<String>> {
    if cfg.is_none() {
        return Ok(None);
    }
    let (prefix, workspace, age) = options;
    let scope = if workspace {
        "workspace-grant:"
    } else {
        "manual:"
    };
    let Some(token) = cleaner_grant(db, session, now, age, prefix, scope, callbacks)? else {
        return Ok(None);
    };
    if workspace {
        return Ok(Some(token));
    }
    let key = cfg.getattr("secret")?.call_method1("encode", ("ascii",))?;
    let value = PyBytes::new(db.py(), token.as_bytes());
    let proof = mac.call1((key, value, "sha256"))?.call_method0("hex")?;
    Ok(Some(format!("{token}.{proof}")))
}

type Exchange<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);

#[pyfunction]
pub(super) fn cleaner_exchange<'py>(
    db: &Obj<'py>,
    code: &Obj<'py>,
    verifier: &Obj<'py>,
    now: f64,
    age: i64,
    cfg: &Obj<'py>,
    callbacks: Exchange<'py>,
) -> PyResult<Option<Bound<'py, PyDict>>> {
    let (digest, binding, compare, locked, generate, sign) = callbacks;
    let py = db.py();
    db.run("BEGIN IMMEDIATE", ())?;
    let exchange = || -> PyResult<Option<Bound<'py, PyDict>>> {
        let key = digest.call1((code,))?;
        let client = binding.call1((cfg,))?;
        let raw = verifier.call_method1("encode", ("ascii",))?;
        let challenge = URL_SAFE_NO_PAD
            .encode(Sha256::digest(raw.cast::<PyBytes>()?.as_bytes()))
            .into_pyobject(py)?;
        let Some((row, source)) = oidc_code_owner(
            db,
            &key,
            &client,
            now,
            challenge.as_any(),
            &compare,
            &locked,
        )?
        else {
            return Ok(None);
        };
        let access = generate.call0()?;
        let lifetime = oidc_store_access(
            db,
            &digest.call1((&access,))?,
            &row.get_item("session_digest")?,
            &client,
            &source,
            now,
            age,
        )?;
        let token = sign.call1((cfg, source, row.get_item("nonce")?, &access, now as i64))?;
        let result = obj!(py, "token_type"=>"Bearer", "access_token"=>access,"expires_in"=>lifetime,"id_token"=>token);
        db.run("COMMIT", ())?;
        Ok(Some(result))
    };
    let result = exchange();
    if !matches!(result, Ok(Some(_))) && db.getattr("in_transaction")?.is_truthy()? {
        db.run("ROLLBACK", ())?;
    }
    result
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(cleaner_client_binding, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_access_grant, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_authorize, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_grant, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_exchange, m)?)?;
    Ok(())
}
