//! Cleaner grants are scoped to a registered client and a live, unlocked Studio session.
use crate::login_forms::{oidc_issue_code, oidc_redeem, oidc_token_write};
use crate::sqlite::{Db, Obj, apply};
use pyo3::prelude::*;
use pyo3::types::PyDict;

#[pyfunction]
pub(super) fn oidc_session<'py>(
    db: &Obj<'py>,
    digest: &Obj<'py>,
    cutoff: f64,
    locked: &Obj<'_>,
) -> PyResult<Option<Obj<'py>>> {
    let source = db.one(
        "SELECT u.login, o.subject, s.expires FROM sessions s \
        JOIN users u ON u.id = s.user_id JOIN cleaner_oidc_subjects o ON o.user_id = u.id \
        WHERE s.digest = ? AND s.expires > ? AND u.disabled = 0 AND u.email != ''",
        (digest, cutoff),
    )?;
    if source.is_none() || locked.call1((digest, "cleaner"))?.is_truthy()? {
        return Ok(None);
    }
    Ok(Some(source))
}

#[pyfunction]
pub(super) fn oidc_store_grant<'py>(
    db: &Obj<'py>,
    token: &Obj<'py>,
    session: &Obj<'py>,
    binding: &Obj<'py>,
    source: &Obj<'py>,
    now: f64,
    lifetime: f64,
) -> PyResult<()> {
    db.run("DELETE FROM cleaner_oidc_tokens WHERE expires <= ?", (now,))?;
    let (sql, args) = oidc_token_write(token, session, binding, source, now, lifetime, false)?;
    db.run(&sql, args)?;
    Ok(())
}

#[pyfunction]
pub(super) fn oidc_store_code<'py>(
    db: &Obj<'py>,
    digest: &Obj<'py>,
    session: &Obj<'py>,
    binding: &Obj<'py>,
    flow: &Obj<'py>,
    now: f64,
    lifetime: f64,
) -> PyResult<()> {
    apply(
        db,
        oidc_issue_code(digest, session, binding, flow, now, lifetime)?,
    )
}

type Owner<'py> = Option<(Obj<'py>, Obj<'py>)>;

#[pyfunction]
pub(super) fn oidc_code_owner<'py>(
    db: &Obj<'py>,
    digest: &Obj<'py>,
    binding: &Obj<'py>,
    now: f64,
    challenge: &Obj<'py>,
    compare: &Obj<'py>,
    locked: &Obj<'py>,
) -> PyResult<Owner<'py>> {
    let row = db.one(
        "SELECT * FROM cleaner_oidc_codes WHERE digest = ? AND client_binding = ? AND expires > ?",
        (digest, binding, now),
    )?;
    if row.is_none()
        || !compare
            .call1((challenge, row.get_item("challenge")?))?
            .is_truthy()?
    {
        return Ok(None);
    }
    let Some(source) = oidc_session(db, &row.get_item("session_digest")?, now + 1.0, locked)?
    else {
        return Ok(None);
    };
    // BEGIN IMMEDIATE covers validation, consumption, signing and token insertion.
    db.run("DELETE FROM cleaner_oidc_codes WHERE digest = ?", (digest,))?;
    db.run("DELETE FROM cleaner_oidc_tokens WHERE expires <= ?", (now,))?;
    Ok(Some((row, source)))
}

#[pyfunction]
pub(super) fn oidc_store_access<'py>(
    db: &Obj<'py>,
    token: &Obj<'py>,
    session: &Obj<'py>,
    binding: &Obj<'py>,
    source: &Obj<'py>,
    now: f64,
    lifetime: i64,
) -> PyResult<i64> {
    let age = lifetime.min((source.get_item("expires")?.extract::<f64>()? - now) as i64);
    db.run("INSERT INTO cleaner_oidc_tokens(digest, session_digest, client_binding, expires) VALUES(?, ?, ?, ?)",
           (token,session,binding,now+age as f64))?;
    Ok(age)
}

#[pyfunction]
pub(super) fn oidc_token_subject<'py>(
    db: &Obj<'py>,
    digest: &Obj<'py>,
    binding: &str,
    now: f64,
    locked: &Obj<'_>,
) -> PyResult<Option<Bound<'py, PyDict>>> {
    let entry = db.one(
        "SELECT session_digest, client_binding FROM cleaner_oidc_tokens \
                      WHERE digest = ? AND client_binding IN (?, ?) AND expires > ?",
        (digest, binding, format!("workspace:{binding}"), now),
    )?;
    if !entry.is_none() {
        if let Some(source) = oidc_session(db, &entry.get_item("session_digest")?, now, locked)? {
            return Ok(Some(obj!(db.py(),"sub"=>source.get_item("subject")?)));
        }
    }
    Ok(None)
}

#[pyfunction]
pub(super) fn oidc_grant_owner<'py>(
    db: &Obj<'py>,
    digest: &Obj<'py>,
    binding: &Obj<'py>,
    now: f64,
    workspace: bool,
    locked: &Obj<'_>,
) -> PyResult<Owner<'py>> {
    // A one-use grant is spent even if the session has since been locked.
    let (sql, args) = oidc_redeem(digest, binding, now)?;
    let entry = db.one(sql, args)?;
    if entry.is_none() {
        return Ok(None);
    }
    let session = entry.get_item("session_digest")?;
    let cutoff = if workspace { now + 1.0 } else { now };
    Ok(oidc_session(db, &session, cutoff, locked)?.map(|source| (session, source)))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(oidc_session, m)?)?;
    m.add_function(wrap_pyfunction!(oidc_store_grant, m)?)?;
    m.add_function(wrap_pyfunction!(oidc_store_code, m)?)?;
    m.add_function(wrap_pyfunction!(oidc_code_owner, m)?)?;
    m.add_function(wrap_pyfunction!(oidc_store_access, m)?)?;
    m.add_function(wrap_pyfunction!(oidc_token_subject, m)?)?;
    m.add_function(wrap_pyfunction!(oidc_grant_owner, m)?)?;
    Ok(())
}
