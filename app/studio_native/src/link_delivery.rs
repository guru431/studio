//! Проверки доставки файлов MCP, счётчики скачиваний и снимки ссылок.
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Tuple<'py> = Bound<'py, PyTuple>;
use crate::agent_json::{default_json, json_decode};
use crate::download_tickets::snapshot_evictions;
use crate::personal_files::personal_link_card;
use pyo3::types::PySet;
use regex::Regex;
use std::sync::LazyLock;
type Query<'py> = (&'static str, Tuple<'py>);

pub(super) fn valid_range(value: &str) -> bool {
    static RANGE: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"^bytes=(\d*)-(\d*)$").unwrap());
    value.chars().count() <= 64 && RANGE.is_match(value)
}

#[pyfunction]
pub(super) fn file_request_headers<'py>(
    base: &Dict<'py>,
    extra: &Dict<'py>,
    value: &str,
) -> PyResult<Option<Dict<'py>>> {
    if !value.is_empty() && !valid_range(value) {
        return Ok(None);
    }
    let result = base.copy()?;
    for (key, v) in extra {
        result.set_item(key, v)?;
    }
    result.set_item("Accept-Encoding", "identity")?;
    if !value.is_empty() {
        result.set_item("Range", value)?;
    }
    Ok(Some(result))
}

#[pyfunction]
pub(super) fn file_source_valid(
    item: &Value<'_>,
    stamp: &Value<'_>,
    url: &Value<'_>,
) -> PyResult<bool> {
    Ok(item.get_item("enabled")?.is_truthy()?
        && !item.get_item("protected")?.is_truthy()?
        && item.get_item("secret_enc")?.eq(stamp)?
        && item.get_item("url")?.eq(url)?)
}

#[pyfunction]
pub(super) fn file_link_write<'py>(
    ids: &Tuple<'py>,
    stamp: &Value<'py>,
    fields: &Tuple<'py>,
    size: u64,
    mtime: &Value<'py>,
    now: f64,
    lifetime: f64,
) -> PyResult<Query<'py>> {
    let mut args = ids.iter().collect::<Vec<_>>();
    let py = ids.py();
    let decode = |i: usize| fields.get_item(i)?.call_method0("decode");
    args.extend([
        stamp.clone(),
        decode(0)?,
        decode(1)?,
        size.into_pyobject(py)?.into_any(),
        mtime.clone(),
        now.into_pyobject(py)?.into_any(),
        (now + lifetime).into_pyobject(py)?.into_any(),
        decode(2)?,
    ]);
    Ok((
        "INSERT INTO file_links(id, token_hash, user_id, server_id, stamp, path_enc, name_enc, size, \
         mtime, created, expires, content_digest) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        PyTuple::new(py, args)?,
    ))
}

#[pyfunction]
pub(super) fn file_link_cards<'py>(
    rows: &Value<'py>,
    plain: &Value<'py>,
    projects: &Value<'py>,
) -> PyResult<List<'py>> {
    let mut all = Vec::new();
    for row in rows.try_iter()? {
        let r = row?;
        let created = r.get_item("created")?;
        let card = personal_link_card(
            &r.get_item("id")?,
            &r.get_item("server_id")?,
            &r.get_item("server")?,
            &plain.call1((r.get_item("name_enc")?,))?,
            &r.get_item("size")?,
            &created,
            &r.get_item("expires")?,
        )?;
        all.push((created.extract::<f64>()?, card.into_any()));
    }
    for card in projects.try_iter()? {
        let card = card?;
        all.push((card.get_item("created")?.extract::<f64>()?, card));
    }
    all.sort_by(|a, b| b.0.total_cmp(&a.0));
    PyList::new(rows.py(), all.into_iter().map(|(_, card)| card))
}

#[pyfunction]
pub(super) fn file_link_slot(
    ids: &Bound<'_, PySet>,
    ips: &Bound<'_, PySet>,
    lid: &Value<'_>,
    ip: &Value<'_>,
    maximum: usize,
) -> PyResult<bool> {
    if ids.contains(lid)? || ips.contains(ip)? || ids.len() >= maximum {
        return Ok(false);
    }
    ids.add(lid)?;
    ips.add(ip)?;
    Ok(true)
}

#[pyfunction]
pub(super) fn file_link_matches(entry: &Value<'_>, row: &Value<'_>) -> PyResult<bool> {
    let size = entry.get_item("size")?;
    Ok((size.is_none() || size.eq(row.get_item("size")?)?)
        && entry.get_item("mtime")?.eq(row.get_item("mtime")?)?)
}

#[pyfunction]
pub(super) fn file_link_snapshot<'py>(
    cache: &Dict<'py>,
    verified: bool,
    expires: f64,
    now: f64,
    size: u64,
    maximum: usize,
    budget: u64,
) -> PyResult<Option<(f64, List<'py>)>> {
    let ttl = expires - now;
    if verified && ttl > 0.0 && size <= budget {
        return Ok(Some((
            ttl,
            snapshot_evictions(cache, size, maximum, budget)?,
        )));
    }
    Ok(None)
}

#[pyfunction]
pub(super) fn file_link_open<'py>(
    scope: &Value<'py>,
    row: &Value<'py>,
    now: &Value<'py>,
    entries: &Value<'py>,
    item: &Value<'py>,
    session: &Value<'py>,
) -> PyResult<Option<Value<'py>>> {
    let py = row.py();
    let ticket = PyList::new(py, [scope.clone(), row.get_item("id")?, now.clone()])?;
    if entries.is_instance_of::<PyDict>() {
        if !entries.contains(item)? {
            return Ok(None);
        }
        ticket.append(item)?;
        if row.get_item("audience")?.eq("public")? {
            ticket.append(py.None())?;
        } else {
            ticket.append(session.call0()?)?;
        }
    }
    default_json(&ticket).map(Some)
}

#[pyfunction]
pub(super) fn folder_link_write<'py>(
    ids: &Tuple<'py>,
    body: &Value<'py>,
    recipients: &Value<'py>,
    password: &Value<'py>,
    now: f64,
) -> PyResult<(f64, Query<'py>)> {
    let expires = now + 3600.0 * body.getattr("hours")?.extract::<f64>()?;
    let py = ids.py();
    let mut args = ids.iter().collect::<Vec<_>>();
    args.extend([
        body.getattr("item")?,
        body.getattr("audience")?,
        default_json(recipients)?,
        password.clone(),
        body.getattr("limit")?,
        now.into_pyobject(py)?.into_any(),
        expires.into_pyobject(py)?.into_any(),
    ]);
    Ok((
        expires,
        (
            "INSERT INTO project_links(id,token_hash,token_enc,user_id,item_id,audience,recipients,password_hash, \
        remaining,created,expires) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            PyTuple::new(py, args)?,
        ),
    ))
}

#[pyfunction]
pub(super) fn folder_link_query<'py>(
    select: &str,
    available: &str,
    now: f64,
    digest: &Value<'py>,
    lid: &Value<'py>,
    streaming: bool,
) -> PyResult<(String, Tuple<'py>)> {
    let scope = if streaming { "" } else { available };
    let (column, id) = if digest.is_none() {
        ("id", lid)
    } else {
        ("token_hash", digest)
    };
    Ok((
        format!("{select}{scope} AND l.{column}=?"),
        (now, id).into_pyobject(id.py())?,
    ))
}

#[pyfunction]
pub(super) fn folder_link_audience(
    row: &Value<'_>,
    session: &Value<'_>,
    confirmed: &Value<'_>,
) -> PyResult<bool> {
    if !session.is_truthy()? || session.get_item(3)?.is_truthy()? {
        return Ok(false);
    }
    let uid = session.get_item(0)?.getattr("id")?;
    Ok(confirmed.call1((&uid,))?.is_truthy()?
        && (!row.get_item("audience")?.eq("selected")?
            || json_decode(&row.get_item("recipients")?)?.contains(uid)?))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(file_request_headers, m)?)?;
    m.add_function(wrap_pyfunction!(file_source_valid, m)?)?;
    m.add_function(wrap_pyfunction!(file_link_write, m)?)?;
    m.add_function(wrap_pyfunction!(file_link_cards, m)?)?;
    m.add_function(wrap_pyfunction!(file_link_slot, m)?)?;
    m.add_function(wrap_pyfunction!(file_link_matches, m)?)?;
    m.add_function(wrap_pyfunction!(file_link_snapshot, m)?)?;
    m.add_function(wrap_pyfunction!(file_link_open, m)?)?;
    m.add_function(wrap_pyfunction!(folder_link_write, m)?)?;
    m.add_function(wrap_pyfunction!(folder_link_query, m)?)?;
    m.add_function(wrap_pyfunction!(folder_link_audience, m)?)?;
    Ok(())
}
