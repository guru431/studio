//! Учётки Open WebUI, восстановление сессии и повторная проверка перед отправкой блока файла.
use crate::agent_json::json_decode;
use crate::owui_delivery::{owui_duplicate, owui_file_current, owui_secret};
use crate::owui_flow::owui_account;
use crate::owui_session::owui_label;
use crate::sqlite::{Db, Obj};
use pyo3::exceptions::{PyKeyError, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet};
type Dict<'py> = Bound<'py, PyDict>;
type Pair<'py> = (Obj<'py>, Obj<'py>);

#[pyfunction]
fn owui_account_card<'py>(
    row: &Obj<'py>,
    der: &Obj<'py>,
    fingerprint: &Obj<'py>,
    who: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let pem = row.get_item("cert_pem")?;
    let cert = if pem.is_truthy()? {
        fingerprint.call1((der.call1((pem,))?,))?
    } else {
        row.py().None().into_bound(row.py())
    };
    owui_account(row, who.call1((row,))?.cast()?, &cert)
}

#[pyfunction]
pub(crate) fn owui_account_list<'py>(
    db: &Obj<'py>,
    uid: i64,
    ordered: bool,
    make: &Obj<'py>,
) -> PyResult<Bound<'py, PyList>> {
    let sql = if ordered {
        "SELECT * FROM owui_accounts WHERE user_id = ? ORDER BY created, id"
    } else {
        "SELECT * FROM owui_accounts WHERE user_id = ?"
    };
    let out = PyList::empty(db.py());
    for row in db.run(sql, (uid,))?.try_iter()? {
        out.append(make.call1((row?,))?)?;
    }
    Ok(out)
}

#[pyfunction]
fn owui_duplicate_account<'py>(
    db: &Obj<'py>,
    uid: i64,
    base: &Obj<'py>,
    account: &Obj<'py>,
    skip: &Obj<'py>,
    who: &Obj<'py>,
) -> PyResult<bool> {
    let rows = db.run(
        "SELECT id, who_enc FROM owui_accounts WHERE user_id = ? AND base_url = ?",
        (uid, base),
    )?;
    owui_duplicate(&rows, account, skip, who)
}

#[pyfunction]
pub(crate) fn owui_file_live<'py>(
    db: &Obj<'py>,
    acc: &Obj<'py>,
    digest: &Obj<'py>,
    live: &Obj<'py>,
) -> PyResult<bool> {
    let uid = acc.getattr("user_id")?;
    let row = db.one(
        "SELECT base_url,cert_pem,state FROM owui_accounts WHERE id=? AND user_id=?",
        (acc.getattr("id")?, &uid),
    )?;
    let scopes = PySet::new(db.py(), ["owui"])?;
    Ok(live.call1((digest, uid, scopes))?.is_truthy()? && owui_file_current(&row, acc)?)
}

#[pyfunction]
pub(super) fn owui_login_identity<'py>(who: &Dict<'py>, email: &Obj<'py>) -> PyResult<Pair<'py>> {
    let py = who.py();
    let known = who
        .get_item("owui_user_id")?
        .unwrap_or_else(|| py.None().into_bound(py));
    if known.is_truthy()? {
        if let Some(address) = who.get_item("email")?.filter(|v| !v.is_none()) {
            if address.is_truthy()? {
                return Ok((known, address));
            }
        }
    }
    let input = if email.is_truthy()? {
        email.extract::<&str>()?
    } else {
        ""
    };
    Ok((known, owui_label(input).into_pyobject(py)?.into_any()))
}

#[pyfunction]
fn owui_store_secret<'py>(
    db: &Obj<'py>,
    aid: &Obj<'py>,
    secret: &Obj<'py>,
    encrypt: &Obj<'py>,
) -> PyResult<bool> {
    let protected = encrypt.call1((owui_secret(secret)?,))?;
    db.run(
        "UPDATE owui_accounts SET secret_enc = ? WHERE id = ?",
        (protected, aid),
    )?
    .getattr("rowcount")?
    .gt(0)
}

#[pyfunction]
pub(super) fn owui_load_secret<'py>(
    db: &Obj<'py>,
    aid: i64,
    decrypt: &Obj<'py>,
    secret: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let row = db.one("SELECT secret_enc FROM owui_accounts WHERE id = ?", (aid,))?;
    if row.is_none() {
        return Err(PyKeyError::new_err(aid));
    }
    let raw = decrypt.call1((row.get_item("secret_enc")?,))?;
    let data = json_decode(&raw)?;
    let fields = data
        .cast::<PyDict>()
        .map_err(|_| PyTypeError::new_err("invalid account data"))?;
    secret.call((), Some(fields))
}

#[pyfunction]
pub(super) fn owui_require_login<'py>(
    db: &Obj<'py>,
    aid: &Obj<'py>,
    tokens: &Dict<'py>,
) -> PyResult<()> {
    db.run(
        "UPDATE owui_accounts SET state = 'relogin' WHERE id = ?",
        (aid,),
    )?;
    tokens.call_method1("pop", (aid, db.py().None()))?;
    Ok(())
}

#[pyfunction]
pub(super) fn owui_checked_body<'py>(
    response: &Obj<'py>,
    kind: &Obj<'py>,
) -> PyResult<Option<(Obj<'py>,)>> {
    let body = match json_decode(&response.getattr("content")?) {
        Ok(body) => body,
        Err(err) if err.is_instance_of::<PyValueError>(response.py()) => return Ok(None),
        Err(err) => return Err(err),
    };
    if response.getattr("status_code")?.eq(200)? && body.is_instance(kind)? {
        Ok(Some((body,)))
    } else {
        Ok(None)
    }
}

#[pyfunction]
pub(super) fn owui_owned_account<'py>(
    db: &Obj<'py>,
    aid: &Obj<'py>,
    uid: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT * FROM owui_accounts WHERE id = ? AND user_id = ?",
        (aid, uid),
    )
}

#[pyfunction]
pub(super) fn owui_forget_share<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    kind: &Obj<'py>,
    item: &Obj<'py>,
) -> PyResult<()> {
    db.run(
        "DELETE FROM chat_shares WHERE user_id = ? AND item_kind = ? AND item_id = ?",
        (uid, kind, item),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn owui_has_draft<'py>(
    db: &Obj<'py>,
    aid: &Obj<'py>,
    file: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT 1 FROM owui_file_drafts WHERE account_id = ? AND file_id = ?",
        (aid, file),
    )
}

#[pyfunction]
pub(super) fn owui_forget_draft<'py>(
    db: &Obj<'py>,
    aid: &Obj<'py>,
    file: &Obj<'py>,
) -> PyResult<()> {
    db.run(
        "DELETE FROM owui_file_drafts WHERE account_id = ? AND file_id = ?",
        (aid, file),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn owui_add_draft<'py>(db: &Obj<'py>, aid: &Obj<'py>, file: &Obj<'py>) -> PyResult<()> {
    db.run(
        "INSERT OR IGNORE INTO owui_file_drafts(account_id, file_id) VALUES (?, ?)",
        (aid, file),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn owui_rename_account<'py>(
    db: &Obj<'py>,
    label: &Obj<'py>,
    aid: &Obj<'py>,
    uid: &Obj<'py>,
) -> PyResult<()> {
    db.run(
        "UPDATE owui_accounts SET label = ? WHERE id = ? AND user_id = ?",
        (label, aid, uid),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn owui_cert_set<'py>(
    db: &Obj<'py>,
    pem: &Obj<'py>,
    aid: &Obj<'py>,
    uid: &Obj<'py>,
) -> PyResult<()> {
    db.run(
        "UPDATE owui_accounts SET cert_pem = ? WHERE id = ? AND user_id = ?",
        (pem, aid, uid),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn owui_remove_account<'py>(
    db: &Obj<'py>,
    aid: &Obj<'py>,
    uid: &Obj<'py>,
) -> PyResult<()> {
    db.run(
        "DELETE FROM owui_accounts WHERE id = ? AND user_id = ?",
        (aid, uid),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn owui_account_version<'py>(
    db: &Obj<'py>,
    version: &Obj<'py>,
    aid: &Obj<'py>,
) -> PyResult<()> {
    db.run(
        "UPDATE owui_accounts SET version = ? WHERE id = ?",
        (version, aid),
    )?;
    Ok(())
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(owui_account_card, m)?)?;
    m.add_function(wrap_pyfunction!(owui_account_list, m)?)?;
    m.add_function(wrap_pyfunction!(owui_duplicate_account, m)?)?;
    m.add_function(wrap_pyfunction!(owui_file_live, m)?)?;
    m.add_function(wrap_pyfunction!(owui_login_identity, m)?)?;
    m.add_function(wrap_pyfunction!(owui_store_secret, m)?)?;
    m.add_function(wrap_pyfunction!(owui_load_secret, m)?)?;
    m.add_function(wrap_pyfunction!(owui_require_login, m)?)?;
    m.add_function(wrap_pyfunction!(owui_checked_body, m)?)?;
    m.add_function(wrap_pyfunction!(owui_owned_account, m)?)?;
    m.add_function(wrap_pyfunction!(owui_forget_share, m)?)?;
    m.add_function(wrap_pyfunction!(owui_has_draft, m)?)?;
    m.add_function(wrap_pyfunction!(owui_forget_draft, m)?)?;
    m.add_function(wrap_pyfunction!(owui_add_draft, m)?)?;
    m.add_function(wrap_pyfunction!(owui_rename_account, m)?)?;
    m.add_function(wrap_pyfunction!(owui_cert_set, m)?)?;
    m.add_function(wrap_pyfunction!(owui_remove_account, m)?)?;
    m.add_function(wrap_pyfunction!(owui_account_version, m)?)?;
    Ok(())
}
