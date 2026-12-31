//! Выдача «Моих файлов» и ссылок на файлы проектов.
//! У запроса, потока и снимка разные сроки жизни. Права сверяются перед передачей каждого блока.
use crate::{
    agent_json::{json_decode, json_encode},
    device_catalog::hex_id,
    download_tickets::{personal_cookie, personal_ticket},
    link_delivery::{
        file_link_snapshot, file_link_write, folder_link_audience, folder_link_query,
        folder_link_write,
    },
    media_ledger::file_link_quota,
    personal_files::{personal_servers, personal_upload},
    project_delivery::{project_link_cards, project_link_charge, project_link_limit},
    sqlite::{Db, Obj},
    storage::storage_size,
};
use pyo3::exceptions::{PyAttributeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyInt, PyList, PySet};
use std::fs::File;
use std::io::Read;
use std::path::PathBuf;

type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Pair<'py> = (Obj<'py>, Obj<'py>);
type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Four<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type Issued<'py> = (Obj<'py>, Obj<'py>, f64);
const SELECT: &str = "SELECT l.*, f.name, f.project_id, f.media_id FROM project_links l JOIN users u ON u.id=l.user_id \
          JOIN chat_project_files f ON f.id=l.item_id JOIN chat_projects p ON p.id=f.project_id \
          WHERE p.user_id=u.id AND f.user_id=u.id AND u.disabled=0 AND l.expires>? \
          AND (f.expires_at IS NULL OR f.expires_at>?1)";
const AVAILABLE: &str = " AND coalesce(l.remaining,1)>0";

#[pyfunction]
pub(super) fn personal_preview_file(
    py: Python<'_>,
    path: PathBuf,
    limit: u64,
) -> PyResult<Option<Bound<'_, PyBytes>>> {
    let raw = py.detach(|| -> std::io::Result<Vec<u8>> {
        let mut bytes = Vec::new();
        File::open(path)?
            .take(limit.saturating_add(1))
            .read_to_end(&mut bytes)?;
        Ok(bytes)
    })?;
    Ok((raw.len() as u64 <= limit).then(|| PyBytes::new(py, &raw)))
}

#[pyfunction]
pub(super) fn personal_inventory<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    declared: &Obj<'py>,
    local: bool,
    sections: bool,
    catalog: (&str, Obj<'py>, Obj<'py>),
) -> PyResult<List<'py>> {
    let py = db.py();
    let (source, names, chunk) = catalog;
    let rows = PyList::empty(py);
    for pair in declared.try_iter()? {
        let (item, files): Pair<'py> = pair?.extract()?;
        rows.append((
            item.get_item("id")?,
            item.get_item("name")?,
            item.get_item("protected")?,
            files,
        ))?;
    }
    let found = if local && sections {
        let sql = format!(
            "{source} SELECT DISTINCT f.section FROM section_files f JOIN media m ON m.id = f.id WHERE m.user_id = :uid"
        );
        let matches = PySet::empty(py)?;
        for row in db.run(&sql, obj!(py,"uid"=>uid))?.try_iter()? {
            matches.add(row?.get_item(0)?)?;
        }
        matches.into_any()
    } else {
        py.None().into_bound(py)
    };
    personal_servers(rows.as_any(), &chunk, local, &names, &found)
}

#[pyfunction]
fn personal_issue_ticket<'py>(
    session: &Obj<'py>,
    kind: &Obj<'py>,
    value: &Obj<'py>,
    stamp: &Obj<'py>,
    now: &Obj<'py>,
    encrypt: &Obj<'py>,
) -> PyResult<String> {
    let sid = session.getattr("sid")?;
    let fields = PyList::new(
        session.py(),
        [
            session.getattr("uid")?,
            sid.clone(),
            stamp.call1((session.getattr("stamp")?,))?,
            kind.clone(),
            now.call0()?,
            value.clone(),
        ],
    )?;
    let raw = json_encode(fields.as_any(), false, true, false, None, None)?;
    let ticket = encrypt.call1((raw,))?.call_method0("decode")?;
    Ok(format!("/api/my-files/{sid}/download/{ticket}"))
}

#[pyfunction]
pub(super) fn personal_redeem_ticket<'py>(
    uid: &Obj<'py>,
    sid: &Obj<'py>,
    encoded: &Obj<'py>,
    limits: (usize, Obj<'py>),
    checks: Four<'py>,
) -> PyResult<Triple<'py>> {
    if encoded.len()? > limits.0 {
        return Err(PyValueError::new_err(()));
    }
    let (decrypt, now, lookup, stamp) = checks;
    let fields = json_decode(&decrypt.call1((encoded.call_method0("encode")?,))?)?;
    let (signature, kind, value) = personal_ticket(&fields, uid, sid, &now.call0()?, &limits.1)?;
    let item = lookup.call1((uid, sid))?;
    if !item.get_item("enabled")?.is_truthy()?
        || signature.ne(stamp.call1((item.get_item("secret_enc")?,))?)?
    {
        return Err(PyValueError::new_err(()));
    }
    Ok((item, kind, value))
}

#[pyfunction]
pub(super) fn personal_stream_live<'py>(
    request: &Obj<'py>,
    session: &Obj<'py>,
    stream_live: &Obj<'py>,
    lookup: &Obj<'py>,
) -> PyResult<bool> {
    let uid = session.getattr("uid")?;
    match request
        .getattr("state")
        .and_then(|state| state.getattr("digest"))
    {
        Ok(digest) => {
            if digest.is_truthy()? && !stream_live.call1((digest, &uid))?.is_truthy()? {
                return Ok(false);
            }
        }
        Err(e) if e.is_instance_of::<PyAttributeError>(request.py()) => (),
        Err(e) => return Err(e),
    }
    let item = lookup.call1((uid, session.getattr("sid")?))?;
    Ok(item.get_item("enabled")?.is_truthy()?
        && item.get_item("secret_enc")?.eq(session.getattr("stamp")?)?)
}

#[pyfunction]
pub(super) fn personal_upload_reply<'py>(
    code: i64,
    reply: &Obj<'py>,
    http: &Obj<'py>,
    failed: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    if code == 409 {
        if let Ok(data) = reply.cast::<PyDict>() {
            if let Some(size) = data.get_item("size")? {
                if size.is_exact_instance_of::<PyInt>() {
                    let detail = obj!(reply.py(),"code"=>"gap","message"=>"Продолжите загрузку с принятого места","size"=>storage_size(&size)?);
                    return Err(PyErr::from_value(http.call1((409, detail))?));
                }
            }
        }
    }
    if code != 200 {
        return Err(PyErr::from_value(failed.call1((code, reply))?));
    }
    personal_upload(reply)
}

#[pyfunction]
pub(super) fn personal_archive_reply<'py>(
    session: &Obj<'py>,
    reply: &Obj<'py>,
    name: &Obj<'py>,
    ticket: &Obj<'py>,
) -> PyResult<Option<Dict<'py>>> {
    let py = reply.py();
    let zid = reply.call_method1("get", ("id",))?;
    if !hex_id(&zid, 32) {
        return Ok(None);
    }
    let value = PyList::new(py, [zid, name.clone()])?;
    Ok(Some(
        obj!(py,"url"=>ticket.call1((session,"zip",value))?,"size"=>storage_size(&reply.call_method1("get",("size",))?)?),
    ))
}

#[pyfunction]
pub(super) fn personal_link_issue<'py>(
    db: &Obj<'py>,
    request: &Obj<'py>,
    scope: Triple<'py>,
    content: (Obj<'py>, Obj<'py>, Obj<'py>, u64),
    limits: (usize, f64),
    callbacks: Four<'py>,
    source: Four<'py>,
) -> PyResult<Issued<'py>> {
    let (uid, sid, stamp) = scope;
    let (path, entry, digest, size) = content;
    let (security, now, generate, uuid) = callbacks;
    let (lookup, stamp_of, refused, recheck) = source;
    recheck.call1((request,))?;
    let item = lookup.call1((&uid, &sid))?;
    if !item.get_item("enabled")?.is_truthy()?
        || item.get_item("protected")?.is_truthy()?
        || stamp_of
            .call1((item.get_item("secret_enc")?,))?
            .ne(&stamp)?
    {
        return Err(PyErr::from_value(refused.call1(("Файл MCP недоступен",))?));
    }
    if !file_link_quota(db, &uid, &now.call0()?, limits.0)? {
        return Err(PyErr::from_value(refused.call1((
            "Слишком много действующих ссылок — отзовите ненужные",
            "links",
            409,
        ))?));
    }
    let token = generate.call1((32,))?;
    let lid = uuid.call0()?.getattr("hex")?;
    let issued = now.call0()?.extract::<f64>()?;
    let encrypt = security.getattr("encrypt")?;
    let fields = (
        encrypt.call1((path,))?,
        encrypt.call1((entry.get_item("name")?,))?,
        encrypt.call1((digest,))?,
    )
        .into_pyobject(db.py())?;
    let ids =
        (&lid, security.call_method1("digest", (&token,))?, uid, sid).into_pyobject(db.py())?;
    let (sql, args) = file_link_write(
        &ids,
        &stamp,
        &fields,
        size,
        &entry.get_item("mtime")?,
        issued,
        limits.1,
    )?;
    db.run(sql, args)?;
    Ok((token, lid, issued + limits.1))
}

#[pyfunction]
pub(super) fn personal_link_source<'py>(
    row: &Obj<'py>,
    lookup: &Obj<'py>,
    http: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    if row.is_none() {
        return Ok(None);
    }
    let item = match lookup.call1((row.get_item("user_id")?, row.get_item("server_id")?)) {
        Err(err) if err.is_instance(row.py(), http) => return Ok(None),
        result => result?,
    };
    Ok(
        (item.get_item("enabled")?.is_truthy()? && !item.get_item("protected")?.is_truthy()?)
            .then_some(item),
    )
}

#[pyfunction]
pub(super) fn personal_link_target<'py>(
    row: &Obj<'py>,
    item: &Obj<'py>,
    plain: &Obj<'py>,
    stamp: &Obj<'py>,
) -> PyResult<Option<Pair<'py>>> {
    let path = plain.call1((row.get_item("path_enc")?,))?;
    let name = plain.call1((row.get_item("name_enc")?,))?;
    if stamp
        .call1((item.get_item("secret_enc")?,))?
        .ne(row.get_item("stamp")?)?
        || !path.is_truthy()?
        || !name.is_truthy()?
    {
        return Ok(None);
    }
    Ok(Some((path, name)))
}

#[pyfunction]
pub(super) fn personal_open_cookie<'py>(
    opened: &Obj<'py>,
    cookie: &Obj<'py>,
    now: &Obj<'py>,
    lifetime: &Obj<'py>,
    decrypt: &Obj<'py>,
) -> PyResult<Triple<'py>> {
    if !opened.is_truthy()? || opened.len()? > 512 {
        return Err(PyValueError::new_err(()));
    }
    let fields = json_decode(&decrypt.call1((opened.call_method1("encode", ("ascii",))?,))?)?;
    personal_cookie(&fields, cookie, &now.call0()?, lifetime)
}

#[pyfunction]
pub(super) fn personal_take_snapshot<'py>(
    cache: &Dict<'py>,
    key: &Obj<'py>,
    close: bool,
) -> PyResult<Option<Obj<'py>>> {
    let saved = cache.call_method1("pop", (key, cache.py().None()))?;
    if !saved.is_truthy()? {
        return Ok(None);
    }
    let snapshot = saved.get_item(0)?;
    saved.get_item(2)?.call_method0("cancel")?;
    if close {
        snapshot.call_method0("close")?;
        Ok(None)
    } else {
        Ok(Some(snapshot))
    }
}

#[pyfunction]
pub(super) fn personal_return_snapshot<'py>(
    cache: &Dict<'py>,
    key: &Obj<'py>,
    snapshot: &Obj<'py>,
    verified: bool,
    timing: (f64, f64),
    bounds: (u64, usize, u64),
    schedule: Pair<'py>,
) -> PyResult<()> {
    let (size, maximum, budget) = bounds;
    if let Some((ttl, stale)) =
        file_link_snapshot(cache, verified, timing.0, timing.1, size, maximum, budget)?
    {
        for old in stale.iter() {
            personal_take_snapshot(cache, &old, true)?;
        }
        let (current_loop, drop) = schedule;
        let timer = current_loop
            .call0()?
            .call_method1("call_later", (ttl, drop, key))?;
        cache.set_item(key, (snapshot, size, timer))?;
    } else {
        snapshot.call_method0("close")?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn folder_issue<'py>(
    db: &Obj<'py>,
    uid: i64,
    body: &Obj<'py>,
    names: &Obj<'py>,
    password: &Obj<'py>,
    policy: (Obj<'py>, Obj<'py>, usize, Obj<'py>),
    providers: Four<'py>,
) -> PyResult<Option<Issued<'py>>> {
    let (entries, now, limit, recipients) = policy;
    let (digest, encrypt, generate, uuid) = providers;
    let Some((stamp, full)) =
        project_link_limit(db, uid, &body.getattr("item")?, &entries, &now, limit)?
    else {
        return Ok(None);
    };
    if full {
        return Err(PyValueError::new_err("links"));
    }
    let token = generate.call1((32,))?;
    let lid = uuid.call0()?.getattr("hex")?;
    let ids = (
        &lid,
        digest.call1((&token,))?,
        encrypt.call1((&token,))?,
        uid,
    )
        .into_pyobject(db.py())?;
    let (expires, (sql, args)) = folder_link_write(
        &ids,
        body,
        &recipients.call1((names,))?,
        password,
        stamp.extract()?,
    )?;
    db.run(sql, args)?;
    Ok(Some((token, lid, expires)))
}

#[pyfunction]
fn folder_links<'py>(
    db: &Obj<'py>,
    request: &Obj<'py>,
    now: &Obj<'py>,
    url: &Obj<'py>,
    decrypt: &Obj<'py>,
    invalid: &Obj<'py>,
) -> PyResult<List<'py>> {
    let uid = request.getattr("state")?.getattr("user")?.getattr("id")?;
    let rows = db.run(
        &format!("{SELECT}{AVAILABLE} AND l.user_id=? ORDER BY l.created DESC"),
        (now, uid),
    )?;
    project_link_cards(&rows, request, url, decrypt, invalid)
}

#[pyfunction]
pub(super) fn folder_live<'py>(
    db: &Obj<'py>,
    request: &Obj<'py>,
    now: f64,
    digest: &Obj<'py>,
    lid: &Obj<'py>,
    streaming: bool,
    checks: Four<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let (decrypt, invalid, auth, confirmed) = checks;
    let (sql, args) = folder_link_query(SELECT, AVAILABLE, now, digest, lid, streaming)?;
    let row = db.one(&sql, args)?;
    if !row.is_truthy()? {
        return Ok(None);
    }
    if let Err(e) = decrypt.call1((row.get_item("token_enc")?,)) {
        if e.is_instance(db.py(), &invalid) {
            return Ok(None);
        }
        return Err(e);
    }
    if row.get_item("audience")?.ne("public")? {
        let cookie = request
            .getattr("cookies")?
            .call_method1("get", (auth.getattr("COOKIE")?,))?;
        let session = auth.call_method("_live", (cookie,), Some(&obj!(db.py(),"renew"=>false)))?;
        if !folder_link_audience(&row, &session, &confirmed)? {
            return Ok(None);
        }
    }
    Ok(Some(row))
}

#[pyfunction]
pub(super) fn folder_download_check<'py>(
    db: &Obj<'py>,
    request: &Obj<'py>,
    lid: &Obj<'py>,
    item: &Obj<'py>,
    choice: &Obj<'py>,
    status: Option<u16>,
    callbacks: Pair<'py>,
) -> PyResult<bool> {
    let (live, select) = callbacks;
    let kw = obj!(db.py(),"lid"=>lid);
    if status.is_none() {
        kw.set_item("streaming", true)?;
    }
    let current = live.call((request,), Some(&kw))?;
    if select.call1((&current, item))?.ne(choice)? {
        return Ok(false);
    }
    match status {
        Some(status) => project_link_charge(db, lid, status, &current.get_item("remaining")?),
        None => Ok(true),
    }
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(personal_preview_file, m)?)?;
    m.add_function(wrap_pyfunction!(personal_inventory, m)?)?;
    m.add_function(wrap_pyfunction!(personal_issue_ticket, m)?)?;
    m.add_function(wrap_pyfunction!(personal_redeem_ticket, m)?)?;
    m.add_function(wrap_pyfunction!(personal_stream_live, m)?)?;
    m.add_function(wrap_pyfunction!(personal_upload_reply, m)?)?;
    m.add_function(wrap_pyfunction!(personal_archive_reply, m)?)?;
    m.add_function(wrap_pyfunction!(personal_link_issue, m)?)?;
    m.add_function(wrap_pyfunction!(personal_link_source, m)?)?;
    m.add_function(wrap_pyfunction!(personal_link_target, m)?)?;
    m.add_function(wrap_pyfunction!(personal_open_cookie, m)?)?;
    m.add_function(wrap_pyfunction!(personal_take_snapshot, m)?)?;
    m.add_function(wrap_pyfunction!(personal_return_snapshot, m)?)?;
    m.add_function(wrap_pyfunction!(folder_issue, m)?)?;
    m.add_function(wrap_pyfunction!(folder_links, m)?)?;
    m.add_function(wrap_pyfunction!(folder_live, m)?)?;
    m.add_function(wrap_pyfunction!(folder_download_check, m)?)?;
    Ok(())
}
