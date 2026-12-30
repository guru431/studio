//! Resolve defaults, mirror rollback columns and adopt links using the existing transaction.
use crate::history_queries::marks;
use crate::section_edits::{adopt_links, legacy_links};
use crate::section_links::{section_first, section_kept};
use crate::sqlite::{Db, Obj};
use pyo3::prelude::*;
use pyo3::types::{PyList, PyTuple};
use std::collections::BTreeSet;

fn chosen<'py>(db: &Obj<'py>, uid: i64, section: &str) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT connection_id, model FROM section_defaults WHERE user_id = ? AND section = ?",
        (uid, section),
    )
}

fn linked(db: &Obj<'_>, uid: i64, section: &str, row: &Obj<'_>) -> PyResult<bool> {
    Ok(!row.is_none() && !db.one(
        "SELECT 1 FROM section_links WHERE user_id IS ? AND section = ? AND connection_id = ?",
        (uid, section, row.get_item("connection_id")?))?.is_none())
}

pub(super) fn settle(db: &Obj<'_>, uid: i64, section: &str) -> PyResult<()> {
    let py = db.py();
    let rows = |shared| {
        let (sql, args) = crate::record_access::section_rows(
            (uid.into_pyobject(py)?).as_any(),
            section.into_pyobject(py)?.as_any(),
            shared,
            "1",
            &PyTuple::empty(py),
        )?;
        db.all(&sql, args)?
            .cast_into::<PyList>()
            .map_err(PyErr::from)
    };
    let row = chosen(db, uid, section)?;
    if !row.is_none() && section_kept(&row, &rows(true)?)? {
        return Ok(());
    }
    db.run(
        "DELETE FROM section_defaults WHERE user_id = ? AND section = ?",
        (uid, section),
    )?;
    if let Some((id, model)) = section_first(&rows(false)?)? {
        db.run("INSERT INTO section_defaults(user_id, section, connection_id, model) VALUES (?, ?, ?, ?)",
               (uid, section, id, model))?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn section_legacy<'py>(
    db: &Obj<'py>,
    user_id: Option<i64>,
    legacy: &Obj<'py>,
) -> PyResult<()> {
    let Some(uid) = user_id else { return Ok(()) };
    let rows = db.run("SELECT c.id, l.section FROM connections c LEFT JOIN section_links l \
                       ON l.connection_id=c.id AND l.user_id=c.user_id WHERE c.user_id=? ORDER BY c.id", (uid,))?;
    db.batch(
        "UPDATE connections SET sections = ? WHERE id = ?",
        legacy_links(&rows, legacy)?,
    )?;
    // The old resolver can only use personal connections.
    let row = chosen(db, uid, "chat")?;
    let (id, model) = if linked(db, uid, "chat", &row)? {
        (
            Some(row.get_item("connection_id")?),
            Some(row.get_item("model")?),
        )
    } else {
        (None, None)
    };
    db.run(
        "UPDATE users SET default_connection_id = ?, default_model = ? WHERE id = ?",
        (id, model, uid),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn section_settle<'py>(
    db: &Obj<'py>,
    uid: Option<i64>,
    sections: &Obj<'_>,
    legacy: &Obj<'py>,
) -> PyResult<()> {
    if let Some(uid) = uid {
        for section in sections.try_iter()? {
            settle(db, uid, &section?.extract::<String>()?)?;
        }
        section_legacy(db, Some(uid), legacy)?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn section_drop_strays<'py>(
    db: &Obj<'py>,
    cleaner: &Obj<'py>,
    legacy: &Obj<'py>,
) -> PyResult<usize> {
    let rows = db.all(
        &format!(
            "SELECT l.user_id, l.section, l.connection_id FROM section_links l \
         JOIN connections c ON c.id = l.connection_id AND c.user_id = l.user_id \
         WHERE c.cleaner = 1 AND l.section NOT IN ({})",
            marks(cleaner.len()?, ", ")
        ),
        cleaner,
    )?;
    let mut affected = BTreeSet::new();
    for row in rows.try_iter()? {
        let row = row?;
        let uid = row.get_item(0)?.extract::<i64>()?;
        let section = row.get_item(1)?.extract::<String>()?;
        db.run(
            "DELETE FROM section_links WHERE user_id = ? AND section = ? AND connection_id = ?",
            (uid, &section, row.get_item(2)?),
        )?;
        settle(db, uid, &section)?;
        affected.insert(uid);
    }
    for uid in affected {
        section_legacy(db, Some(uid), legacy)?;
    }
    rows.len()
}

#[pyfunction]
pub(super) fn section_adopt<'py>(
    db: &Obj<'py>,
    section: &str,
    source: &str,
    list_for: &Obj<'py>,
    kinds: &Obj<'py>,
) -> PyResult<Option<i64>> {
    let flag = format!("adopted:{section}");
    if !db
        .one("SELECT 1 FROM settings WHERE key = ?", (&flag,))?
        .is_none()
    {
        return Ok(None);
    }
    let users = db.all(
        "SELECT DISTINCT user_id FROM section_links WHERE section = ? AND user_id IS NOT NULL",
        (source,),
    )?;
    let mut moved = 0;
    for user in users.try_iter()? {
        let uid = user?.get_item(0)?.extract::<i64>()?;
        let available = list_for.call1((uid,))?;
        let rows = db.run(
            "SELECT connection_id, models, created FROM section_links \
                         WHERE user_id = ? AND section = ? ORDER BY created, rowid",
            (uid, source),
        )?;
        for query in adopt_links(uid, section, &available, &rows, kinds)? {
            moved += db
                .call_method1("execute", query.cast::<PyTuple>()?)?
                .getattr("rowcount")?
                .extract::<i64>()?;
        }
        let row = chosen(db, uid, source)?;
        if linked(db, uid, section, &row)? {
            db.run("INSERT INTO section_defaults(user_id, section, connection_id, model) VALUES (?, ?, ?, ?) \
                    ON CONFLICT(user_id, section) DO UPDATE SET connection_id = excluded.connection_id, \
                    model = excluded.model", (uid,section,row.get_item(0)?,row.get_item(1)?))?;
        }
        settle(db, uid, section)?;
    }
    db.run("INSERT INTO settings(key, value) VALUES (?, '1')", (flag,))?;
    Ok(Some(moved))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(section_legacy, m)?)?;
    m.add_function(wrap_pyfunction!(section_drop_strays, m)?)?;
    m.add_function(wrap_pyfunction!(section_adopt, m)?)?;
    m.add_function(wrap_pyfunction!(section_settle, m)?)?;
    Ok(())
}
