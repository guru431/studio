//! Validate an entire update before opening the connection/section write transaction.
//! Unchanged addresses may have been removed from the allowlist since the previous edit.
use crate::connection_rules::connection_flags;
use crate::connection_state::connection_patch_values;
use crate::provider_store::{
    provider_credentials, provider_insert, provider_remove, provider_update,
};
use crate::section_edits::connection_reachable;
use crate::sqlite::{Obj, write_nested};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyFrozenSet};

type Checks<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type Four<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type Changes<'py> = (Bound<'py, PyDict>, Obj<'py>, bool);

fn require_admin(uid: &Obj<'_>, admin: &Obj<'_>, bad: &Obj<'_>) -> PyResult<()> {
    if !admin.call1((uid,))?.is_truthy()? {
        return Err(PyErr::from_value(bad.call1((
            "local_models",
            "только администратор может объявить подключение локальным",
            403,
        ))?));
    }
    Ok(())
}

#[pyfunction]
fn provider_new<'py>(
    uid: &Obj<'py>,
    body: &Obj<'py>,
    checks: Checks<'py>,
    routes: Four<'py>,
) -> PyResult<Four<'py>> {
    let (name, token, sections, url, admin, bad) = checks;
    let (shared, gateway, cleaner, via) = routes;
    let name = name.call1((body.getattr("name")?,))?;
    let token = token.call1((body.getattr("token")?,))?;
    if body.getattr("local_models")?.is_truthy()? {
        require_admin(uid, &admin, &bad)?;
    }
    let kind = body.getattr("kind")?;
    let s06 = body.getattr("s06")?.is_truthy()?;
    let wanted = sections.call1((&kind, body.getattr("sections")?, s06))?;
    let addr = url.call1((&kind, body.getattr("base_url")?))?;
    let clean = body.getattr("cleaner")?.is_truthy()?;
    shared.call1((uid, &addr, clean))?;
    if s06 {
        gateway.call1((&kind, &addr, clean))?;
    }
    if clean {
        cleaner.call1((&kind, &addr, &wanted))?;
    }
    if body.getattr("via_cleaner")?.is_truthy()? {
        via.call1((&kind, &addr, clean, s06, &wanted))?;
    }
    Ok((name, token, addr, wanted))
}

#[pyfunction]
fn provider_patch<'py>(
    conn: &Obj<'py>,
    body: &Obj<'py>,
    checks: Checks<'py>,
    routes: Four<'py>,
    server_only: &Obj<'py>,
    factory: &Obj<'py>,
    policy: Four<'py>,
) -> PyResult<Changes<'py>> {
    let (name, _, sections, url, admin, bad) = checks;
    let (shared, gateway, cleaner, via) = routes;
    let (allowed, route, address, encrypt) = policy;
    let py = conn.py();
    let uid = conn.getattr("user_id")?;
    let changes = PyDict::new(py);
    let label = body.getattr("name")?;
    if body.getattr("model_fields_set")?.contains("name")? && !label.is_none() {
        changes.set_item("name", name.call1((label,))?)?;
    }
    let (kind, base, wanted, s06, kept): (Obj<'_>, Obj<'_>, Obj<'_>, bool, bool) =
        connection_patch_values(conn, body)?.extract()?;
    let chosen = sections.call1((&kind, wanted, s06))?;
    let old = conn.getattr("base_url")?;
    let addr = if kept {
        old.clone()
    } else {
        url.call1((&kind, &base))?
    };
    changes.set_item("base_url", &addr)?;
    let (clean, through, check_s06, check_cleaner, check_via) = connection_flags(
        conn,
        body,
        kind.extract()?,
        base.extract()?,
        chosen.extract()?,
        kept,
    )?;
    if check_s06 {
        gateway.call1((&kind, &addr, clean))?;
    }
    changes.set_item("s06", u8::from(s06))?;
    if let Some(local) = body.getattr("local_models")?.extract::<Option<bool>>()? {
        if conn.getattr("local_models")?.ne(local)? {
            require_admin(&uid, &admin, &bad)?;
        }
        changes.set_item("local_models", u8::from(local))?;
    }
    if check_cleaner {
        cleaner.call1((&kind, &addr, &chosen))?;
    }
    changes.set_item("cleaner", u8::from(clean))?;
    if !body.getattr("via_cleaner")?.is_none()
        && route.call_method0("forced")?.is_truthy()?
        && route.call_method1("is_external", (conn,))?.is_truthy()?
    {
        return Err(PyErr::from_value(bad.call1((
            "via_cleaner",
            "администратор требует Cleaner для внешних моделей: переключатель заблокирован",
        ))?));
    }
    changes.set_item("kind", &kind)?;
    let proxied = allowed.call1((&addr,))?.is_truthy()?;
    if check_via {
        via.call1((&kind, &addr, clean, s06, &chosen))?;
    }
    changes.set_item("via_cleaner", u8::from(through))?;
    if !kept || clean || !body.getattr("token")?.is_none() {
        shared.call1((&uid, &addr, clean))?;
    }
    let links = py.get_type::<PyFrozenSet>().call1((&chosen,))?;
    let flags = obj!(py, "cleaner"=>clean, "s06"=>s06,"shared"=>conn.getattr("shared")?,"via_cleaner"=>through);
    let after = factory.call(
        (
            conn.getattr("id")?,
            uid,
            conn.getattr("name")?,
            kind,
            &addr,
            links,
            proxied,
        ),
        Some(&flags),
    )?;
    let reachable = proxied || route.call_method1("routes", (&after,))?.is_truthy()?;
    if !connection_reachable(
        reachable,
        &chosen,
        &conn.getattr("sections")?,
        kept,
        server_only,
    )? {
        return Err(PyErr::from_value(bad.call1(("server","адрес вне списка разрешённых — уберите подключение из разделов, кроме чата, или попросите администратора внести адрес"))?));
    }
    // A Cleaner switch alone does not move the key. Compare the effective address and list membership.
    let listed = allowed.call1((&old,))?.is_truthy()?;
    let same = address.call1((addr,))?.eq(address.call1((old,))?)?;
    let Some(reset) = provider_credentials(
        conn,
        &after,
        body,
        &changes,
        (listed, same, kept),
        &encrypt,
        &admin,
    )?
    else {
        return Err(PyErr::from_value(
            bad.call1(("token", "новый адрес — введите токен заново"))?,
        ));
    };
    Ok((changes, chosen, reset))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(provider_create_connection, m)?)?;
    m.add_function(wrap_pyfunction!(provider_change_connection, m)?)?;
    m.add_function(wrap_pyfunction!(provider_delete_connection, m)?)?;
    m.add_function(wrap_pyfunction!(provider_new, m)?)?;
    m.add_function(wrap_pyfunction!(provider_patch, m)?)?;
    Ok(())
}

#[pyfunction]
pub(super) fn provider_create_connection<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    body: &Obj<'py>,
    checks: Checks<'py>,
    routes: Four<'py>,
    hooks: Four<'py>,
    delivery: (Obj<'py>, Obj<'py>, Obj<'py>),
) -> PyResult<Obj<'py>> {
    let (name, secret, base, chosen) = provider_new(uid, body, checks, routes)?;
    let (encrypt, allowed, now, link) = hooks;
    let cid = write_nested(db, || {
        let value = encrypt.call1((secret,))?;
        let listed = allowed.call1((&base,))?.is_truthy()?;
        provider_insert(
            db,
            uid,
            body,
            (name, base, value, listed),
            now.call0()?.extract()?,
            &chosen,
            &link,
        )
    })?;
    let (log, get, out) = delivery;
    log.call_method1("info", ("владелец %s: подключение %d создано", uid, cid))?;
    out.call1((get.call1((uid, cid))?,))
}

#[pyfunction]
pub(super) fn provider_change_connection<'py>(
    db: &Obj<'py>,
    identity: (Obj<'py>, Obj<'py>),
    body: &Obj<'py>,
    rules: (Checks<'py>, Four<'py>),
    config: (Obj<'py>, Obj<'py>),
    policy: Four<'py>,
    delivery: (Obj<'py>, Obj<'py>, Obj<'py>),
) -> PyResult<Obj<'py>> {
    let (uid, cid) = identity;
    let (sections, factory) = config;
    let (log, get, out) = delivery;
    let conn = get.call((&uid, &cid), Some(&obj!(db.py(),"own"=>true)))?;
    let (changes, chosen, reset) = provider_patch(
        &conn,
        body,
        rules.0,
        rules.1,
        &sections.getattr("SERVER_ONLY")?,
        &factory,
        policy,
    )?;
    write_nested(db, || {
        provider_update(
            db,
            &uid,
            &cid,
            &changes,
            &chosen,
            reset,
            &sections.getattr("set_sections")?,
        )
    })?;
    log.call_method1("info", ("владелец %s: подключение %d изменено", &uid, &cid))?;
    out.call1((get.call1((uid, cid))?,))
}

#[pyfunction]
pub(super) fn provider_delete_connection<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    cid: &Obj<'py>,
    get: &Obj<'py>,
    settle: &Obj<'py>,
    log: &Obj<'py>,
) -> PyResult<()> {
    get.call((uid, cid), Some(&obj!(db.py(),"own"=>true)))?;
    write_nested(db, || provider_remove(db, uid, cid, settle))?;
    log.call_method1("info", ("владелец %s: подключение %d удалено", uid, cid))?;
    Ok(())
}
