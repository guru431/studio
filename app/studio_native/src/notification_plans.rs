//! Подписки устройств, фильтры уведомлений заданий и запросы ntfy.
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Tuple<'py> = Bound<'py, PyTuple>;
use crate::delivery_rules::ntfy_previous;
use crate::history_queries::marks;
use pyo3::exceptions::PyKeyError;
type Query<'py> = (&'static str, Tuple<'py>);

#[pyfunction]
pub(super) fn job_notice_query<'py>(
    table: &str,
    item_id: &Value<'py>,
    now: f64,
    notices: &Dict<'py>,
) -> PyResult<(String, Tuple<'py>)> {
    if !notices.contains(table)? {
        return Err(PyKeyError::new_err(table.to_owned()));
    }
    let visible = if table == "scans" {
        " AND j.origin IS NOT 'chat'"
    } else {
        ""
    };
    Ok((
        format!(
            "SELECT j.user_id, j.state FROM {table} j WHERE j.id = ? AND j.deleted IS NULL{visible} \
        AND j.finished IS NOT NULL AND j.state IN ('done', 'error', 'failed') \
        AND EXISTS (SELECT 1 FROM users u WHERE u.id = j.user_id AND u.disabled = 0) \
        AND (EXISTS (SELECT 1 FROM push_subs p JOIN sessions s ON s.digest = p.digest \
        WHERE p.user_id = j.user_id AND s.expires > ?2) \
        OR EXISTS (SELECT 1 FROM ntfy_devices n JOIN sessions s ON s.digest = n.digest \
        WHERE n.user_id = j.user_id AND n.enabled = 1 AND s.expires > ?2))"
        ),
        (item_id, now).into_pyobject(item_id.py())?,
    ))
}

#[pyfunction]
pub(super) fn job_notice<'py>(
    row: &Value<'py>,
    table: &str,
    item: &Value<'py>,
    tag: &Value<'py>,
    failed: bool,
    notices: &Dict<'py>,
    unread: &Value<'py>,
) -> PyResult<Option<Tuple<'py>>> {
    if row.is_none() {
        return Ok(None);
    }
    let py = row.py();
    let words = notices.as_any().get_item(table)?;
    let ok = row.get_item("state")?.eq("done")?
        && !failed
        && !(table == "scans" && unread.call1((PyList::new(py, [item])?,))?.is_truthy()?);
    let href = format!("{}?id={item}", words.get_item(0)?);
    let tag = if tag.is_truthy()? { tag } else { item };
    Ok(Some(
        (
            row.get_item("user_id")?,
            words.get_item(if ok { 1 } else { 2 })?,
            href,
            tag,
        )
            .into_pyobject(py)?,
    ))
}

#[pyfunction]
pub(super) fn unread_scans_query<'py>(
    scan_ids: &Value<'py>,
) -> PyResult<Option<(String, List<'py>)>> {
    let ids = PyList::new(
        scan_ids.py(),
        scan_ids.try_iter()?.collect::<PyResult<Vec<_>>>()?,
    )?;
    if ids.is_empty() {
        return Ok(None);
    }
    Ok(Some((
        format!(
            "SELECT scan_id FROM scan_pages WHERE scan_id IN ({}) GROUP BY scan_id \
        HAVING SUM(state = 'failed') > 0 AND SUM(state IN ('done', 'layer')) = 0",
            marks(ids.len(), ", ")
        ),
        ids,
    )))
}

#[pyfunction]
pub(super) fn push_subscription<'py>(
    uid: i64,
    digest: &Value<'py>,
    endpoint: &Value<'py>,
    keys: (Value<'py>, Value<'py>),
    now: f64,
    lang: &Value<'py>,
) -> PyResult<List<'py>> {
    let writes = PyList::empty(digest.py());
    writes.append((
        "DELETE FROM push_subs WHERE digest = ? AND endpoint != ?",
        (digest, endpoint),
    ))?;
    writes.append(("INSERT INTO push_subs(endpoint, user_id, digest, p256dh, auth, created, lang) VALUES (?, ?, ?, ?, ?, ?, ?) \
        ON CONFLICT(endpoint) DO UPDATE SET user_id = excluded.user_id, digest = excluded.digest, \
        p256dh = excluded.p256dh, auth = excluded.auth, created = excluded.created, lang = excluded.lang",(endpoint,uid,digest,keys.0,keys.1,now,lang)))?;
    Ok(writes)
}

#[pyfunction]
pub(super) fn ntfy_recipients<'py>(
    uid: i64,
    now: f64,
    test: bool,
    digest: &Value<'py>,
) -> PyResult<(String, Tuple<'py>)> {
    let sql = "SELECT n.* FROM ntfy_devices n JOIN sessions s ON s.digest = n.digest AND s.user_id = n.user_id \
        JOIN users u ON u.id = n.user_id WHERE n.user_id = ? AND u.disabled = 0 AND s.expires > ?";
    let py = digest.py();
    if test {
        Ok((
            format!("{sql} AND n.digest = ?"),
            (uid, now, digest).into_pyobject(py)?,
        ))
    } else {
        Ok((
            format!("{sql} AND n.enabled = 1"),
            (uid, now).into_pyobject(py)?,
        ))
    }
}

#[pyfunction]
pub(super) fn ntfy_write<'py>(
    uid: i64,
    digest: &Value<'py>,
    server: &str,
    body: &Value<'py>,
    old: &Value<'py>,
    encrypted: &Value<'py>,
    language: &Value<'py>,
) -> PyResult<Query<'py>> {
    let token = if body.getattr("token")?.is_none() {
        ntfy_previous(old, server)?
    } else {
        Some(encrypted.clone())
    };
    let mut lang = body.getattr("lang")?;
    if !lang.is_truthy()? {
        lang = language.call1((digest,))?;
    }
    let enabled = u8::from(body.getattr("enabled")?.is_truthy()?);
    Ok((
        "INSERT INTO ntfy_devices(digest, user_id, server, topic, enabled, token_enc, lang) \
        VALUES (?, ?, ?, ?, ?, ?, ?) \
        ON CONFLICT(digest) DO UPDATE SET server=excluded.server, topic=excluded.topic, \
        enabled=excluded.enabled, token_enc=excluded.token_enc, lang=excluded.lang",
        (
            digest,
            uid,
            server,
            body.getattr("topic")?,
            enabled,
            token,
            lang,
        )
            .into_pyobject(digest.py())?,
    ))
}

#[pyfunction]
pub(super) fn reminder_intervals<'py>(rows: &Value<'py>) -> PyResult<Dict<'py>> {
    let out = PyDict::new(rows.py());
    for row in rows.try_iter()? {
        let row = row?;
        out.set_item(
            row.get_item(0)?,
            i128::from(row.get_item(1)?.extract::<i64>()?) * 60,
        )?;
    }
    Ok(out)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(job_notice_query, m)?)?;
    m.add_function(wrap_pyfunction!(job_notice, m)?)?;
    m.add_function(wrap_pyfunction!(unread_scans_query, m)?)?;
    m.add_function(wrap_pyfunction!(push_subscription, m)?)?;
    m.add_function(wrap_pyfunction!(ntfy_recipients, m)?)?;
    m.add_function(wrap_pyfunction!(ntfy_write, m)?)?;
    m.add_function(wrap_pyfunction!(reminder_intervals, m)?)?;
    Ok(())
}
