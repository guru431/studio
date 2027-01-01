//! Чтение разделов с фильтром общих подключений и атомарные изменения связей.
use crate::{
    history_sources::linked_models,
    provider_policy::provider_relink,
    provider_sections::provider_section_rows,
    section_actions::owned,
    section_links::section_links,
    section_store::{section_adopt, section_drop_strays, section_settle},
    sqlite::{Obj, write_nested},
};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};

type Pair<'py> = (Obj<'py>, Obj<'py>);
type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);

#[pyfunction]
pub(super) fn section_visible_rows<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    section: &Obj<'py>,
    shared: bool,
    gate: bool,
    filter: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let (clause, args): (String, Bound<PyTuple>) = if shared && gate && !uid.is_none() {
        filter
            .call1((uid, "connection", "connection_id"))?
            .extract()?
    } else {
        ("1".to_owned(), PyTuple::empty(db.py()))
    };
    provider_section_rows(db, uid, section, shared, &clause, &args)
}

#[pyfunction]
pub(super) fn section_visible_links<'py>(
    rows: &Bound<'py, PyList>,
    uid: &Obj<'py>,
    section: &str,
    gate: bool,
    list_for: &Obj<'py>,
    link: &Obj<'py>,
) -> PyResult<Bound<'py, PyList>> {
    if rows.is_empty() {
        return Ok(PyList::empty(rows.py()));
    }
    let connections = list_for.call((uid,), Some(&obj!(rows.py(), "gate" => gate)))?;
    section_links(rows, connections.cast()?, section, link)
}

/// The catalogue and settings both require an owned connection and a live section link.
#[pyfunction]
pub(super) fn section_membership<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    section: &Obj<'py>,
    cid: &Obj<'py>,
    access: Pair<'py>,
    bad: &Obj<'py>,
) -> PyResult<(Obj<'py>, bool)> {
    let name = section.extract::<&str>()?;
    let conn = owned(uid.extract()?, name, cid.extract()?, access)?;
    if linked_models(db, uid, section, cid)?.is_none() {
        return Err(PyErr::from_value(bad.call1((
            "link",
            "подключения нет в этом разделе",
            404,
        ))?));
    }
    let slot = conn.getattr("kind")?.eq("srvllm")? && matches!(name, "photo" | "video");
    Ok((conn, slot))
}

#[pyfunction]
pub(super) fn section_catalogue_result<'py>(
    conn: &Obj<'py>,
    section: &Obj<'py>,
    models: &Obj<'py>,
    discovered: &Obj<'py>,
) -> PyResult<Bound<'py, PyDict>> {
    let ids = PyList::empty(conn.py());
    for model in models.try_iter()? {
        ids.append(model?.get_item("id")?)?;
    }
    Ok(obj!(conn.py(), "items" => discovered.call1((conn, section, ids))?))
}

#[pyfunction]
pub(super) fn section_replace_links<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    cid: &Obj<'py>,
    wanted: &Obj<'py>,
    order: Vec<String>,
    checks: Pair<'py>,
    changes: Pair<'py>,
) -> PyResult<()> {
    write_nested(db, || {
        provider_relink(uid, cid, wanted, order, &checks.0, &checks.1, changes)
    })
}

#[pyfunction]
pub(super) fn section_restore_defaults<'py>(
    db: &Obj<'py>,
    uid: Option<i64>,
    sections: &Obj<'py>,
    legacy: &Obj<'py>,
) -> PyResult<()> {
    write_nested(db, || section_settle(db, uid, sections, legacy))
}

#[pyfunction]
pub(super) fn section_cleanup<'py>(
    db: &Obj<'py>,
    cleaner: &Obj<'py>,
    legacy: &Obj<'py>,
    log: &Obj<'py>,
) -> PyResult<()> {
    let count = write_nested(db, || section_drop_strays(db, cleaner, legacy))?;
    if count > 0 {
        log.call_method1(
            "info",
            ("связи Cleaner вне чата и перевода убраны: %d", count),
        )?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn section_inherit<'py>(
    db: &Obj<'py>,
    section: &str,
    source: &str,
    hooks: Triple<'py>,
) -> PyResult<()> {
    let (list_for, kinds, log) = hooks;
    if let Some(moved) = write_nested(db, || section_adopt(db, section, source, &list_for, &kinds))?
    {
        log.call_method1(
            "info",
            (
                "раздел %s: из %s перенесено связей %d",
                section,
                source,
                moved,
            ),
        )?;
    }
    Ok(())
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(section_visible_rows, m)?)?;
    m.add_function(wrap_pyfunction!(section_visible_links, m)?)?;
    m.add_function(wrap_pyfunction!(section_membership, m)?)?;
    m.add_function(wrap_pyfunction!(section_catalogue_result, m)?)?;
    m.add_function(wrap_pyfunction!(section_replace_links, m)?)?;
    m.add_function(wrap_pyfunction!(section_restore_defaults, m)?)?;
    m.add_function(wrap_pyfunction!(section_cleanup, m)?)?;
    m.add_function(wrap_pyfunction!(section_inherit, m)?)?;
    Ok(())
}
