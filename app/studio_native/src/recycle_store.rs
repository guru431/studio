//! Iterate owner-scoped cursors directly, keeping only one card per recycle group.
use crate::activity_queries::{storage_queries, trash_query};
use crate::recycle::{Entry, RecycleGroups, recycle_storage};
use crate::recycle_queries::{
    failed_counts, failed_writes, gallery_space, recycle_exclusions, recycle_group, recycle_locked,
};
use crate::sqlite::{Db, Obj};
use pyo3::prelude::*;
use pyo3::types::PyDict;
type Dict<'py> = Bound<'py, PyDict>;

fn entry(name: &str, kind: &Obj<'_>, row: &Obj<'_>) -> PyResult<Entry> {
    let title = kind.getattr("title")?;
    let text = if title.is_truthy()? {
        title.call1((row,))?
    } else {
        row.get_item(kind.getattr("column")?)?
    };
    Ok((
        name.into(),
        kind.getattr("section")?.extract()?,
        row.get_item("id")?.extract()?,
        text.extract()?,
        kind.getattr("fallback")?.extract()?,
        title.is_none(),
    ))
}

#[pyfunction]
pub(super) fn recycle_listing<'py>(
    db: &Obj<'py>,
    uid: i64,
    hidden: &Obj<'py>,
    kinds: &Dict<'py>,
    head: usize,
) -> PyResult<Vec<Dict<'py>>> {
    let py = db.py();
    let mut groups = RecycleGroups::default();
    for (name, kind) in kinds {
        if hidden.contains(kind.getattr("section")?)? {
            continue;
        }
        let (locked, args) = recycle_locked(&kind, uid, hidden)?;
        let sql = trash_query(&kind, &recycle_exclusions(&kind, "id")?, &locked)?;
        let mut params = vec![uid.into_pyobject(py)?.into_any()];
        params.extend(args.iter());
        let group = kind.getattr("group")?;
        let key = if group.is_truthy()? {
            group.extract::<String>()?
        } else {
            "id".into()
        };
        let name = name.extract::<String>()?;
        for row in db.run(&sql, params)?.try_iter()? {
            let row = row?;
            let item = entry(&name, &kind, &row)?;
            groups.push(
                py,
                (
                    item,
                    row.get_item(&key)?.extract()?,
                    row.get_item("deleted")?.extract()?,
                    row.get_item("bytes")?.extract()?,
                ),
                head,
            )?;
        }
    }
    Ok(groups.finish())
}

#[pyfunction]
pub(super) fn recycle_usage<'py>(
    db: &Obj<'py>,
    user_id: i64,
    hidden: &Obj<'py>,
    kinds: &Dict<'py>,
    failed_tables: &Dict<'py>,
    gallery: (&str, &str),
    limits: (usize, usize),
) -> PyResult<Dict<'py>> {
    let (head, limit) = limits;
    let py = db.py();
    let mut heaviest = Vec::new();
    let mut trashed = Vec::new();
    let mut failed = Vec::new();
    for (name, kind) in kinds {
        let section = kind.getattr("section")?;
        let visible = !kind.getattr("live")?.is_truthy()? && !hidden.contains(&section)?;
        let mut params = vec![user_id.into_pyobject(py)?.into_any()];
        let locked = if visible {
            let (sql, args) = recycle_locked(&kind, user_id, hidden)?;
            params.extend(args.iter());
            sql
        } else {
            String::new()
        };
        let (top, total) = storage_queries(&kind, &recycle_exclusions(&kind, "t.id")?, &locked)?;
        if visible {
            let name = name.extract::<String>()?;
            params.push(limit.into_pyobject(py)?.into_any());
            for row in db.run(&top, params)?.try_iter()? {
                let row = row?;
                heaviest.push((
                    entry(&name, &kind, &row)?,
                    row.get_item("bytes")?.extract()?,
                ));
            }
        }
        let row = db.one(&total, (user_id,))?;
        trashed.push((
            section.extract()?,
            row.get_item(0)?.extract()?,
            row.get_item(1)?.extract()?,
        ));
    }
    let (sql, args) = failed_counts(failed_tables, user_id);
    let rows = db.all(&sql, args)?;
    if rows.len()? != failed_tables.len() {
        return Err(pyo3::exceptions::PyValueError::new_err("failed counts"));
    }
    for ((name, _), row) in failed_tables.iter().zip(rows.try_iter()?) {
        let kind = kinds.as_any().get_item(name)?;
        failed.push((
            kind.getattr("section")?.extract()?,
            row?.get_item(0)?.extract()?,
        ));
    }
    for (name, sql, args) in gallery_space(gallery.0, gallery.1, hidden, user_id, limit)? {
        for row in db.run(&sql, args)?.try_iter()? {
            let row = row?;
            let kind = kinds.as_any().get_item(format!("{name}_trash"))?;
            heaviest.push((entry(name, &kind, &row)?, row.get_item("bytes")?.extract()?));
        }
    }
    recycle_storage(py, heaviest, trashed, failed, head, limit)
}

#[pyfunction]
pub(super) fn recycle_move_failed(
    db: &Obj<'_>,
    user_id: i64,
    sections: Vec<String>,
    failed_sections: &Obj<'_>,
    failed_tables: &Obj<'_>,
    now: f64,
) -> PyResult<i64> {
    let mut moved = 0;
    for (sql, args) in failed_writes(sections, failed_sections, failed_tables, user_id, now)? {
        moved += db.run(&sql, args)?.getattr("rowcount")?.extract::<i64>()?;
    }
    Ok(moved)
}

#[pyfunction]
pub(super) fn recycle_members<'py>(
    db: &Obj<'py>,
    kind: &Obj<'py>,
    uid: i64,
    item_id: &Obj<'py>,
    live: &str,
) -> PyResult<Vec<Obj<'py>>> {
    let (sql, args) = recycle_group(kind, uid, item_id, live)?;
    db.run(&sql, args)?
        .try_iter()?
        .map(|r| r?.get_item("id"))
        .collect()
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(recycle_listing, m)?)?;
    m.add_function(wrap_pyfunction!(recycle_usage, m)?)?;
    m.add_function(wrap_pyfunction!(recycle_move_failed, m)?)?;
    m.add_function(wrap_pyfunction!(recycle_members, m)?)?;
    Ok(())
}
