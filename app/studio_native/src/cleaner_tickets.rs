//! Одноразовые предпросмотры Cleaner и политика очереди удаления контекстов.
use crate::history_queries::marks;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;

#[pyfunction]
pub(super) fn cleaner_ticket_space(
    tickets: &Dict<'_>,
    preview: &Value<'_>,
    now: &Value<'_>,
    per_user: usize,
    maximum: usize,
) -> PyResult<bool> {
    let uid = preview.getattr("user_id")?;
    let item = preview.getattr("item_id")?;
    let mut stale = Vec::new();
    let mut own = Vec::new();
    for (key, old) in tickets {
        if old.getattr("expires")?.le(now.call0()?)? {
            stale.push(key);
        } else if old.getattr("user_id")?.eq(&uid)? {
            if old.getattr("item_id")?.eq(&item)? {
                stale.push(key);
            } else {
                own.push(key);
            }
        }
    }
    let count = (own.len() + 1).saturating_sub(per_user);
    for key in stale.into_iter().chain(own.into_iter().take(count)) {
        tickets.del_item(key)?;
    }
    Ok(tickets.len() < maximum)
}

#[pyfunction]
pub(super) fn cleaner_ticket_forget(
    tickets: &Dict<'_>,
    uid: &Value<'_>,
    item: &Value<'_>,
) -> PyResult<()> {
    let mut remove = Vec::new();
    for (key, preview) in tickets {
        if preview.getattr("user_id")?.eq(uid)?
            && (item.is_none() || preview.getattr("item_id")?.eq(item)?)
        {
            remove.push(key);
        }
    }
    for key in remove {
        tickets.del_item(key)?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn cleaner_ticket_expire(tickets: &Dict<'_>, now: &Value<'_>) -> PyResult<()> {
    let mut remove = Vec::new();
    for (key, preview) in tickets {
        if preview.getattr("expires")?.le(now.call0()?)? {
            remove.push(key);
        }
    }
    for key in remove {
        tickets.del_item(key)?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn cleaner_ticket_take<'py>(
    tickets: &Dict<'py>,
    ticket: &Value<'py>,
    conn: &Value<'py>,
    item: &Value<'py>,
    request: (Value<'py>, Value<'py>),
    now: &Value<'py>,
    snapshot: &Value<'py>,
) -> PyResult<Option<Value<'py>>> {
    let Some(preview) = tickets.get_item(ticket)? else {
        return Ok(None);
    };
    if preview.getattr("expires")?.le(now.call0()?)? {
        tickets.del_item(ticket)?;
        return Ok(None);
    }
    if !preview.getattr("user_id")?.eq(conn.getattr("user_id")?)?
        || !preview.getattr("item_id")?.eq(item)?
        || !preview
            .getattr("conn")?
            .getattr("id")?
            .eq(conn.getattr("id")?)?
        || !preview.getattr("model")?.eq(request.0)?
        || !preview.getattr("messages")?.eq(request.1)?
        || preview.getattr("expires")?.le(now.call0()?)?
        || !preview.getattr("snapshot")?.eq(snapshot.call1((conn,))?)?
    {
        return Ok(None);
    }
    tickets.del_item(ticket)?;
    Ok(Some(preview))
}

#[pyfunction]
pub(crate) fn cleaner_retry_queries<'py>(
    ids: &List<'py>,
    route: bool,
    retry: &Value<'py>,
) -> PyResult<List<'py>> {
    let out = PyList::empty(ids.py());
    for start in (0..ids.len()).step_by(500) {
        let part = ids.get_slice(start, (start + 500).min(ids.len()));
        let placeholders = marks(part.len(), ",");
        let sql = if route {
            format!("DELETE FROM cleaner_deletions WHERE id IN ({placeholders})")
        } else {
            part.insert(0, retry)?;
            format!(
                "UPDATE cleaner_deletions SET retry_at = MAX(retry_at, ?) WHERE id IN ({placeholders})"
            )
        };
        out.append((sql, part))?;
    }
    Ok(out)
}

#[pyfunction]
pub(crate) fn cleaner_cleanup_status(status: u16, route: bool) -> &'static str {
    match status {
        204 | 404 => "done",
        401 => "key",
        403 if route => "key",
        403 | 429 => "throttle",
        _ => "retry",
    }
}

#[pyfunction]
pub(crate) fn cleaner_cleanup_request<'py>(
    row: &Value<'py>,
    token: &Value<'py>,
) -> PyResult<(String, Dict<'py>)> {
    let headers = if row.get_item("route")?.is_truthy()? {
        obj!(row.py(),"X-Cleaner-Key"=>token)
    } else {
        obj!(row.py(),"Authorization"=>format!("Bearer {token}"))
    };
    Ok((
        format!(
            "{}/api/v1/chats/{}",
            row.get_item("base_url")?,
            row.get_item("remote_id")?
        ),
        headers,
    ))
}

fn valid(s: &str, maximum: usize) -> bool {
    !s.is_empty() && s.len() <= maximum && s.bytes().all(|c| c.is_ascii_alphanumeric())
}

#[pyfunction]
pub(crate) fn cleaner_identifier(value: &Value<'_>, maximum: usize) -> bool {
    value.extract::<&str>().is_ok_and(|s| valid(s, maximum))
}

#[pyfunction]
pub(super) fn cleaner_journal<'a>(
    value: &'a str,
    shared: &str,
) -> Option<(&'a str, &'a str, bool)> {
    let mut parts = value.split('/');
    let remote = parts.next()?;
    let rid = parts.next()?;
    if !valid(remote, 128) || !valid(rid, 128) {
        return None;
    }
    let hidden = match parts.next() {
        None => false,
        Some(mark) if mark == shared && parts.next().is_none() => true,
        _ => return None,
    };
    Some((remote, rid, hidden))
}

#[pyfunction]
pub(super) fn cleaner_changed_settings<'py>(
    previous: &Value<'py>,
    base: &Value<'py>,
    submitted: &Value<'py>,
    forced: &Value<'py>,
    web: &Value<'py>,
) -> PyResult<(Option<Dict<'py>>, Option<&'static str>)> {
    let mut key = submitted.clone();
    if key.is_none() {
        let old = previous.get_item("key")?;
        if base.eq(previous.get_item("base_url")?)? {
            key = old;
        } else if base.is_truthy()? && old.is_truthy()? {
            return Ok((None, Some("address")));
        }
    }
    let enabled = base.is_truthy()? && key.is_truthy()?;
    if !enabled && forced.is_truthy()? {
        return Ok((None, Some("forced")));
    }
    if !enabled && web.is_truthy()? {
        return Ok((None, Some("web")));
    }
    let web = if web.is_none() {
        enabled && previous.get_item("web")?.is_truthy()?
    } else {
        web.is_truthy()?
    };
    Ok((
        Some(obj!(base.py(),"base_url"=>base,"key"=>key,"forced"=>forced,"web"=>web)),
        None,
    ))
}

#[pyfunction]
pub(super) fn cleaner_manual_owner<'py>(result: &Dict<'py>) -> PyResult<Option<Value<'py>>> {
    if let Some(owner) = result
        .get_item("owner")?
        .filter(|v| v.is_instance_of::<PyString>())
    {
        if (1..=128).contains(&owner.len()?) {
            return Ok(Some(owner));
        }
    }
    Ok(None)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(cleaner_ticket_space, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_ticket_forget, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_ticket_expire, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_ticket_take, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_retry_queries, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_cleanup_status, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_cleanup_request, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_identifier, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_journal, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_changed_settings, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_manual_owner, m)?)?;
    Ok(())
}
