//! Ограничения связанных сканов, выдача поиска и восстановление индекса.
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Tuple<'py> = Bound<'py, PyTuple>;
use crate::agent_json::default_json;
use crate::history_queries::search_detail_query;
use crate::history_search::search_groups;
use crate::record_access::restricted_query;
use crate::screen::locked_item_kinds;
use pyo3::types::PySet;
type Query<'py> = (String, Tuple<'py>);

#[pyfunction]
pub(super) fn scope_scans<'py>(
    uid: i64,
    identifier: &Value<'py>,
    shared: &Value<'py>,
) -> PyResult<Query<'py>> {
    let py = identifier.py();
    let mut sql = String::from(
        "SELECT s.origin, EXISTS(SELECT 1 FROM translations t WHERE t.user_id=s.user_id AND t.scan_id=s.id) \
            FROM scans s WHERE s.user_id=?1 AND ",
    );
    let args = if shared.is_none() {
        sql.push_str("s.id=?2");
        (uid, identifier).into_pyobject(py)?
    } else {
        sql.push_str(
            "s.id IN (SELECT id FROM scans WHERE user_id=?1 AND source_media_id=?2 \
            UNION SELECT scan_id FROM scan_pages WHERE user_id=?1 AND media_id=?2 \
            UNION SELECT value FROM json_each(?3))",
        );
        (uid, identifier, default_json(shared)?).into_pyobject(py)?
    };
    Ok((sql, args))
}

#[pyfunction]
pub(super) fn scan_origins<'py>(rows: &Value<'py>) -> PyResult<Bound<'py, PySet>> {
    let result = PySet::empty(rows.py())?;
    for row in rows.try_iter()? {
        let row = row?;
        result.add("ocr")?;
        if row.get_item(0)?.eq("chat")? {
            result.add("chat")?;
        }
        if row.get_item(1)?.is_truthy()? {
            result.add("translate")?;
        }
    }
    Ok(result)
}

#[pyfunction]
pub(super) fn restricted_assets<'py>(
    assets: &Value<'py>,
    closed: &Value<'py>,
    viewer: &Value<'py>,
    sources: &Dict<'py>,
) -> PyResult<Option<(String, Dict<'py>)>> {
    if !closed.is_truthy()? {
        return Ok(None);
    }
    let py = assets.py();
    let selected = PyList::empty(py);
    for pair in assets.try_iter()? {
        let pair = pair?;
        if viewer.is_none() || pair.get_item(0)?.eq(viewer)? {
            selected.append(pair)?;
        }
    }
    if selected.is_empty() {
        return Ok(None);
    }
    let kinds =
        locked_item_kinds(closed, sources)?.extract::<std::collections::BTreeSet<String>>()?;
    let kinds = PyList::new(py, kinds)?;
    let sections = PyList::new(py, closed.try_iter()?.collect::<PyResult<Vec<_>>>()?)?;
    Ok(Some((
        restricted_query(closed, sources)?,
        obj!(py,"assets"=>default_json(&selected)?,
        "closed"=>default_json(&sections)?,"item_kinds"=>default_json(&kinds)?),
    )))
}

#[pyfunction]
pub(super) fn search_index_writes<'py>(
    titles: &Dict<'py>,
    normalized: &str,
) -> PyResult<List<'py>> {
    let py = titles.py();
    let writes = PyList::empty(py);
    for (name, info) in titles {
        let table = info.get_item(0)?;
        writes.append((format!("DELETE FROM search_docs WHERE section = ? AND item IN (SELECT id FROM {table} WHERE deleted IS NOT NULL)"),(name,)))?;
    }
    writes.append((
        "INSERT INTO search(search) VALUES ('delete-all')",
        PyTuple::empty(py),
    ))?;
    writes.append((
        format!("INSERT INTO search(rowid, body) SELECT id, {normalized} FROM search_docs"),
        PyTuple::empty(py),
    ))?;
    Ok(writes)
}

#[pyfunction]
pub(super) fn index_document<'py>(
    section: &str,
    item_id: &Value<'py>,
    titles: &Dict<'py>,
    docs: &Dict<'py>,
) -> PyResult<(Query<'py>, Query<'py>, List<'py>)> {
    let py = item_id.py();
    let table = titles.as_any().get_item(section)?.get_item(0)?;
    let delete = (
        "DELETE FROM search_docs WHERE section = ? AND item = ?".to_owned(),
        (section, item_id).into_pyobject(py)?,
    );
    let live = (
        format!("SELECT 1 FROM {table} WHERE id = ? AND deleted IS NULL"),
        (item_id,).into_pyobject(py)?,
    );
    let writes = PyList::empty(py);
    for select in docs.as_any().get_item(section)?.try_iter()? {
        writes.append((
            format!(
                "INSERT INTO search_docs(section, item, part, user_id, model, created, body) {}",
                select?
            ),
            (item_id,),
        ))?;
    }
    Ok((delete, live, writes))
}

#[pyfunction]
pub(super) fn search_metadata_queries<'py>(
    rows: &Value<'py>,
    uid: &Value<'py>,
    titles: &Dict<'py>,
    thumbnails: &Dict<'py>,
) -> PyResult<List<'py>> {
    let out = PyList::empty(rows.py());
    for (section, ids) in search_groups(rows, "doc")? {
        let sql = search_detail_query(section.extract()?, ids.len()?, titles, thumbnails)?;
        let mut args = vec![uid.clone()];
        args.extend(ids.cast::<PyList>()?.iter());
        out.append((sql, PyTuple::new(rows.py(), args)?))?;
    }
    Ok(out)
}

#[pyfunction]
pub(super) fn search_metadata<'py>(
    groups: &Value<'py>,
    uid: i64,
    hidden: &Value<'py>,
    sections: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let py = groups.py();
    let details = PyDict::new(py);
    let dict = py.get_type::<PyDict>();
    let filter = hidden.is_truthy()?;
    for rows in groups.try_iter()? {
        for row in rows?.try_iter()? {
            let row = row?;
            let meta = dict.call1((&row,))?.cast_into::<PyDict>()?;
            if filter {
                if let Some(thumbnail) = meta.get_item("thumbnail")? {
                    if thumbnail.is_truthy()?
                        && sections
                            .call1((uid, thumbnail))?
                            .call_method1("intersection", (hidden,))?
                            .is_truthy()?
                    {
                        meta.del_item("thumbnail")?;
                    }
                }
            }
            details.set_item(row.get_item("doc")?, meta)?;
        }
    }
    Ok(details)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(scope_scans, m)?)?;
    m.add_function(wrap_pyfunction!(scan_origins, m)?)?;
    m.add_function(wrap_pyfunction!(restricted_assets, m)?)?;
    m.add_function(wrap_pyfunction!(search_index_writes, m)?)?;
    m.add_function(wrap_pyfunction!(index_document, m)?)?;
    m.add_function(wrap_pyfunction!(search_metadata_queries, m)?)?;
    m.add_function(wrap_pyfunction!(search_metadata, m)?)?;
    Ok(())
}
