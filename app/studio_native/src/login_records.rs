//! Сроки почтовых кодов, ограничения попыток и объединение записей журнала.
use pyo3::prelude::*;
use pyo3::types::{PyList, PyTuple};
type Value<'py> = Bound<'py, PyAny>;
type List<'py> = Bound<'py, PyList>;
type Tuple<'py> = Bound<'py, PyTuple>;
use crate::record_access::event_prune;
use pyo3::types::PySlice;
type Query<'py> = (&'static str, Tuple<'py>);

#[pyfunction]
pub(super) fn mail_limit<'py>(
    now: f64,
    last: f64,
    key: &Value<'py>,
    cost: i64,
    seconds: f64,
    maximum: i64,
) -> PyResult<(Option<Query<'py>>, Query<'py>)> {
    let py = key.py();
    let prune = if (0.0..3600.0).contains(&(now - last)) {
        None
    } else {
        Some((
            "DELETE FROM email_limits WHERE started < ?",
            (now - 86400.0,).into_pyobject(py)?,
        ))
    };
    let cutoff = now - seconds;
    let reserve = (
        "INSERT INTO email_limits(key,started,count) VALUES (?, ?, ?) ON CONFLICT(key) DO UPDATE SET \
        started = CASE WHEN started <= ? THEN excluded.started ELSE started END, \
        count = CASE WHEN started <= ? THEN excluded.count ELSE count + excluded.count END \
        WHERE started <= ? OR count + excluded.count <= ?",
        (key, now, cost, cutoff, cutoff, cutoff, maximum).into_pyobject(py)?,
    );
    Ok((prune, reserve))
}

#[pyfunction]
pub(super) fn mail_token_valid(
    row: &Value<'_>,
    kind: &str,
    now: &Value<'_>,
    attempts: i64,
    digest: &Value<'_>,
) -> PyResult<bool> {
    if row.is_none()
        || row.get_item("expires")?.le(now.call0()?)?
        || row.get_item("attempts")?.ge(attempts)?
        || (kind == "reset" && !row.get_item("ldap_guid")?.is_none())
        || !row
            .get_item("password_stamp")?
            .eq(digest.call1((row.get_item("pw_hash")?,))?)?
    {
        return Ok(false);
    }
    Ok(!matches!(kind, "login" | "bridge" | "reset")
        || row.get_item("email")?.eq(row.get_item("current_email")?)?)
}

#[pyfunction]
pub(super) fn login_notice_query<'py>(
    uid: &Value<'py>,
    device: &Value<'py>,
    browser: &Value<'py>,
    ip: &Value<'py>,
    since: &Value<'py>,
) -> PyResult<Query<'py>> {
    Ok((
        "SELECT EXISTS(SELECT 1 FROM security_events WHERE user_id=?1 AND kind='login' AND created>=?2) \
        AND NOT EXISTS(SELECT 1 FROM security_events WHERE user_id=?1 AND kind='login' AND created>=?2 \
        AND device IS ?3 AND ip IS ?4 AND (detail IS NULL OR detail IS ?5))",
        (uid, since, device, ip, browser).into_pyobject(uid.py())?,
    ))
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub(super) fn event_match<'py>(
    uid: &Value<'py>,
    kind: &Value<'py>,
    detail: &Value<'py>,
    session: &Value<'py>,
    ip: &Value<'py>,
    now: f64,
    limits: (isize, f64),
    noisy: &Value<'py>,
) -> PyResult<(Value<'py>, Option<Query<'py>>)> {
    let py = uid.py();
    let detail = if detail.is_truthy()? {
        detail.get_item(PySlice::new(py, 0, limits.0, 1))?
    } else {
        py.None().into_bound(py)
    };
    let query = if noisy.contains(kind)? {
        Some((
            "SELECT id FROM security_events WHERE user_id = ? AND kind = ? \
            AND detail IS ? AND session IS ? AND ip IS ? AND created >= ? ORDER BY id DESC LIMIT 1",
            (uid, kind, &detail, session, ip, now - limits.1).into_pyobject(py)?,
        ))
    } else {
        None
    };
    Ok((detail, query))
}

#[pyfunction]
pub(super) fn event_writes<'py>(
    uid: &Value<'py>,
    kind: &Value<'py>,
    fields: (Value<'py>, Value<'py>, Value<'py>, Value<'py>),
    now: f64,
    previous: &Value<'py>,
    noisy: &Value<'py>,
    limits: (Value<'py>, f64, i64),
) -> PyResult<List<'py>> {
    let writes = PyList::empty(uid.py());
    if !previous.is_none() {
        writes.append((
            "UPDATE security_events SET count = count + 1, first = COALESCE(first, created), \
            created = ? WHERE id = ?",
            (now, previous.get_item("id")?),
        ))?;
        return Ok(writes);
    }
    let (detail, device, session, ip) = fields;
    let (maximum, keep, count) = limits;
    writes.append(("INSERT INTO security_events(user_id, created, kind, detail, device, session, ip, count, first) \
        SELECT ?, ?, ?, ?, ?, ?, ?, 1, NULL WHERE EXISTS (SELECT 1 FROM users WHERE id = ?)",
        (uid,now,kind,detail,device,session,ip,uid)))?;
    if noisy.contains(kind)? {
        writes.append(event_prune(uid, noisy, &maximum)?)?;
    }
    writes.append((
        "DELETE FROM security_events WHERE user_id = ? AND (created < ? OR id <= (SELECT id FROM \
        security_events WHERE user_id = ? ORDER BY id DESC LIMIT 1 OFFSET ?))",
        (uid, now - keep, uid, count),
    ))?;
    Ok(writes)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(mail_limit, m)?)?;
    m.add_function(wrap_pyfunction!(mail_token_valid, m)?)?;
    m.add_function(wrap_pyfunction!(login_notice_query, m)?)?;
    m.add_function(wrap_pyfunction!(event_match, m)?)?;
    m.add_function(wrap_pyfunction!(event_writes, m)?)?;
    Ok(())
}
