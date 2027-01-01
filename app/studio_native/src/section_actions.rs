//! Связи разделов, уже открытые транзакции подключения и выбор модели.
use crate::provider_policy::{provider_default_check, provider_model};
use crate::provider_store::{provider_default, provider_link, provider_models, provider_unlink};
use crate::sqlite::{Obj, write_nested};
use pyo3::prelude::*;
use pyo3::types::PyDict;
type Pair<'py> = (Obj<'py>, Obj<'py>);
type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Four<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);

#[pyfunction]
pub(super) fn section_choose<'py>(
    uid: i64,
    section: &str,
    selection: Pair<'py>,
    gate: bool,
    access: Four<'py>,
    rules: Pair<'py>,
    checks: Triple<'py>,
) -> PyResult<Pair<'py>> {
    let (check, get, links, default) = access;
    let (cid, model) = selection;
    check.call1((section,))?;
    let policy = obj!(cid.py(),"gate"=>gate);
    if !cid.is_none() {
        get.call((uid, &cid), Some(&policy))?;
    }
    let available = links.call((uid, section), Some(&policy))?;
    let chosen = default.call1((uid, section, &available))?;
    provider_model(section, &available, &chosen, &cid, &model, rules, checks)
}

pub(super) fn owned<'py>(
    uid: Option<i64>,
    section: &str,
    cid: i64,
    access: Pair<'py>,
) -> PyResult<Obj<'py>> {
    let (check, get) = access;
    check.call1((section,))?;
    get.call((uid, cid), Some(&obj!(get.py(),"own"=>true)))
}

#[pyfunction]
pub(super) fn section_connection<'py>(
    db: &Obj<'py>,
    uid: Option<i64>,
    section: &str,
    cid: i64,
    legacy: &Obj<'py>,
    access: Pair<'py>,
    services: Triple<'py>,
) -> PyResult<()> {
    let conn = owned(uid, section, cid, access)?;
    let (check, now, log) = services;
    if check.is_none() {
        write_nested(db, || provider_unlink(db, uid, section, cid, legacy))?;
        log.call_method1(
            "info",
            (
                "владелец %s: подключение %d убрано из раздела %s",
                uid,
                cid,
                section,
            ),
        )?;
    } else {
        check.call1((conn, section))?;
        if write_nested(db, || provider_link(db, uid, section, cid, &now, legacy))? {
            log.call_method1(
                "info",
                (
                    "владелец %s: подключение %d — в разделе %s",
                    uid,
                    cid,
                    section,
                ),
            )?;
        }
    }
    Ok(())
}

#[pyfunction]
pub(super) fn section_models_change<'py>(
    db: &Obj<'py>,
    uid: Option<i64>,
    section: &str,
    cid: i64,
    models: &Obj<'py>,
    access: Pair<'py>,
    services: Four<'py>,
) -> PyResult<usize> {
    owned(uid, section, cid, access)?;
    let (clean, lookup, bad, legacy) = services;
    let models = clean.call1((models,))?;
    if lookup.call1((uid, section, cid))?.is_none() {
        return Err(PyErr::from_value(bad.call1((
            "link",
            "подключения нет в этом разделе",
            404,
        ))?));
    }
    write_nested(db, || {
        provider_models(db, uid, section, cid, &models, &legacy)
    })?;
    models.len()
}

#[pyfunction]
pub(super) fn section_default_change<'py>(
    db: &Obj<'py>,
    uid: i64,
    section: &Obj<'py>,
    cid: i64,
    model: &Obj<'py>,
    legacy: &Obj<'py>,
    access: Four<'py>,
) -> PyResult<()> {
    let (check, get, dropped, unlisted) = access;
    check.call1((section,))?;
    let conn = get.call1((uid, cid))?;
    provider_default_check(db, &conn, section, model, &dropped, &unlisted)?;
    write_nested(db, || {
        provider_default(db, uid, section.extract()?, cid, model, legacy)
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(section_choose, m)?)?;
    m.add_function(wrap_pyfunction!(section_connection, m)?)?;
    m.add_function(wrap_pyfunction!(section_models_change, m)?)?;
    m.add_function(wrap_pyfunction!(section_default_change, m)?)?;
    Ok(())
}
