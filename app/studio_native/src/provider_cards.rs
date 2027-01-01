//! Connection snapshots, token routing and cards. Never fetch a token for an inherited card.
use crate::agent_json::{json_decode, json_encode};
use crate::connection_state::{connection_display, connection_snapshot, token_hint};
use crate::providers::connection_view;
use crate::section_edits::connection_key_change;
use crate::sqlite::{Db, Obj};
use pyo3::IntoPyObjectExt;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyTuple};

const SAME: &str = "id = ? AND user_id IS ? AND kind = ? AND base_url = ? AND token_enc IS ? \
                   AND cleaner = ? AND s06 = ? AND via_cleaner = ?";

#[pyfunction]
pub(super) fn provider_admin(db: &Obj<'_>, uid: &Obj<'_>) -> PyResult<bool> {
    Ok(!db
        .one(
            "SELECT 1 FROM users WHERE id = ? AND is_admin = 1 AND disabled = 0",
            (uid,),
        )?
        .is_none())
}

#[pyfunction]
pub(super) fn provider_key<'py>(
    db: &Obj<'py>,
    conn: &Obj<'py>,
    address: &Obj<'py>,
    route: bool,
    routes: &Obj<'py>,
    forced: &Obj<'py>,
    external: &Obj<'py>,
) -> PyResult<(Option<&'static str>, Option<Obj<'py>>)> {
    let row=db.one("SELECT user_id, kind, base_url, token_enc, cleaner, s06, via_cleaner FROM connections WHERE id = ?",
                   (conn.getattr("id")?,))?;
    if let Some(reason) = connection_key_change(conn, &row, address)? {
        return Ok((Some(reason), None));
    }
    // A changed Cleaner policy invalidates a job's saved destination before any decryption.
    if route {
        let routed = conn.getattr("routed")?.is_truthy()?;
        if routes.call1((conn,))?.ne(routed)?
            || (!routed && forced.call0()?.is_truthy()? && external.call1((conn,))?.is_truthy()?)
        {
            return Ok((Some("route"), None));
        }
    }
    Ok((None, Some(row.get_item("token_enc")?)))
}

fn passport<'py>(row: Obj<'py>) -> PyResult<Option<Obj<'py>>> {
    if row.is_none() {
        return Ok(None);
    }
    let raw = row.get_item("passport")?;
    if raw.is_truthy()? {
        Ok(Some(json_decode(&raw)?))
    } else {
        Ok(None)
    }
}

#[pyfunction]
pub(super) fn provider_passport<'py>(
    db: &Obj<'py>,
    cid: &Obj<'py>,
    owner: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    passport(db.one(
        "SELECT passport FROM connections WHERE id = ? AND user_id IS ?",
        (cid, owner),
    )?)
}

#[pyfunction]
pub(super) fn provider_snapshot<'py>(
    db: &Obj<'py>,
    conn: &Obj<'py>,
) -> PyResult<Bound<'py, PyTuple>> {
    let row = db.one(
        "SELECT token_enc FROM connections WHERE id = ? AND user_id IS ?",
        (conn.getattr("id")?, conn.getattr("owner_id")?),
    )?;
    connection_snapshot(conn, &row)
}

#[pyfunction]
pub(super) fn provider_passport_at<'py>(
    db: &Obj<'py>,
    snap: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    passport(db.one(
        &format!("SELECT passport FROM connections WHERE {SAME}"),
        snap,
    )?)
}

#[pyfunction]
pub(super) fn provider_set_passport<'py>(
    db: &Obj<'py>,
    snap: &Bound<'py, PyTuple>,
    value: &Obj<'py>,
) -> PyResult<bool> {
    let encoded = json_encode(value, false, true, false, None, None)?;
    let args = PyTuple::new(db.py(), [encoded])?.as_any().add(snap)?;
    db.run(
        &format!("UPDATE connections SET passport = ? WHERE {SAME}"),
        args,
    )?
    .getattr("rowcount")?
    .eq(1)
}

type Card<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
#[pyfunction]
pub(super) fn provider_card<'py>(
    conn: &Obj<'py>,
    passport: bool,
    view: Card<'py>,
    profiles: Card<'py>,
    policy: (Obj<'py>, Obj<'py>, Obj<'py>),
) -> PyResult<Bound<'py, PyDict>> {
    let py = conn.py();
    let (order, accepts, dropped, token, refused) = view;
    let (is_set, admin, suggestions, effort, read) = profiles;
    let (external, forced, configured) = policy;
    let uid = conn.getattr("user_id")?;
    let inherited = conn.getattr("shared")?.is_truthy()? && !uid.is_none();
    let empty = "".into_bound_py_any(py)?;
    let (url, hint) = if inherited {
        (empty.clone(), empty)
    } else {
        let hint = match token.call((conn,), Some(&obj!(py,"route"=>false))) {
            Ok(secret) => token_hint(&secret)?,
            Err(e)
                if e.is_instance(py, &refused) && e.value(py).getattr("reason")?.eq("token")? =>
            {
                "нужно ввести заново".into_bound_py_any(py)?
            }
            Err(e) => return Err(e),
        };
        (conn.getattr("base_url")?, hint)
    };
    let item = connection_view(
        conn,
        &url,
        order.cast::<PyTuple>()?,
        &accepts.call1((conn,))?,
        dropped.call1((conn,))?.is_truthy()?,
        &hint,
    )?;
    let controls = if inherited {
        py.None().into_bound(py)
    } else {
        (is_set.call1((conn,))?, admin.call1((uid,))?).into_bound_py_any(py)?
    };
    connection_display(
        &item,
        conn,
        external.call1((conn,))?.is_truthy()?,
        (forced, configured),
        &suggestions.call1((conn,))?,
        effort.call1((conn,))?.is_truthy()?,
        &controls,
    )?;
    if passport && !inherited {
        item.set_item("passport", read.call1((conn,))?)?;
    }
    Ok(item)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(provider_admin, m)?)?;
    m.add_function(wrap_pyfunction!(provider_key, m)?)?;
    m.add_function(wrap_pyfunction!(provider_passport, m)?)?;
    m.add_function(wrap_pyfunction!(provider_snapshot, m)?)?;
    m.add_function(wrap_pyfunction!(provider_passport_at, m)?)?;
    m.add_function(wrap_pyfunction!(provider_set_passport, m)?)?;
    m.add_function(wrap_pyfunction!(provider_card, m)?)?;
    Ok(())
}
