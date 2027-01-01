//! Настройки и контексты Cleaner. Заменённый ключ не используется для удаления старых контекстов.
use crate::agent_json::{default_json, json_decode};
use crate::cleaner_context::{cleaner_context_writes, cleaner_parent, cleaner_policy_value};
use crate::cleaner_data::cleaner_manual_chats;
use crate::cleaner_tickets::cleaner_retry_queries;
use crate::connection_rules::{cleaner_config, cleaner_policy};
use crate::digests::sha256_hex;
use crate::sqlite::{Db, Obj, apply};
use pyo3::exceptions::{PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList, PyTuple};
type Dict<'py> = Bound<'py, PyDict>;
type Pair<'py> = (Obj<'py>, Obj<'py>);
type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);

#[pyfunction]
fn cleaner_saved_policy<'py>(row: &Obj<'py>) -> PyResult<Dict<'py>> {
    let py = row.py();
    let raw = row.get_item("policy")?;
    let value = row.get_item("value")?;
    if raw.is_none() || !value.is_instance_of::<PyBytes>() {
        return Ok(PyDict::new(py));
    }
    let policy = match json_decode(&raw) {
        Ok(data) => data,
        Err(e) if e.is_instance_of::<PyTypeError>(py) || e.is_instance_of::<PyValueError>(py) => {
            return Ok(PyDict::new(py));
        }
        Err(e) => return Err(e),
    };
    cleaner_policy(&policy, &sha256_hex(&value)?)
}

#[pyfunction]
pub(super) fn cleaner_read_settings<'py>(
    row: &Obj<'py>,
    decrypt: &Obj<'py>,
    invalid: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let py = row.py();
    let result =
        obj!(py,"base_url"=>"","key"=>py.None(),"forced"=>false,"web"=>false,"reenter"=>false);
    if row.is_none() {
        return Ok(result);
    }
    let read = decrypt
        .call1((row.get_item("value")?,))
        .and_then(|v| json_decode(&v));
    match read {
        Ok(data) if data.is_instance_of::<PyDict>() => {
            result.update(cleaner_config(data.cast::<PyDict>()?)?.as_mapping())?
        }
        Err(e) if !e.matches(py, invalid)? => return Err(e),
        _ => {
            // При нечитабельном снимке снимаются лишь те ограничения, для которых сохранилась проверяемая политика.
            result.set_item("forced", true)?;
            result.set_item("web", true)?;
            result.set_item("reenter", true)?;
            result.update(cleaner_saved_policy(row)?.as_mapping())?;
        }
    }
    Ok(result)
}

fn changed(previous: &Obj<'_>, config: &Obj<'_>) -> PyResult<bool> {
    Ok(!previous
        .get_item("base_url")?
        .eq(config.get_item("base_url")?)?
        || !previous.get_item("key")?.eq(config.get_item("key")?)?)
}

#[pyfunction]
pub(super) fn cleaner_store_settings<'py>(
    db: &Obj<'py>,
    config: &Obj<'py>,
    previous: &Obj<'py>,
    settings_key: &str,
    policy_key: &str,
    encrypt: &Obj<'py>,
) -> PyResult<()> {
    let blob = encrypt.call1((default_json(config)?,))?;
    db.run(
        "INSERT INTO settings(key, value) VALUES (?, ?), (?, ?) \
            ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (
            settings_key,
            &blob,
            policy_key,
            cleaner_policy_value(&blob, config)?,
        ),
    )?;
    if changed(previous, config)? {
        db.run(
            "DELETE FROM cleaner_contexts WHERE id IN (SELECT id FROM cleaner_route_contexts)",
            (),
        )?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn cleaner_manual_activate<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    address: &Obj<'py>,
    owner: &Obj<'py>,
    encrypted: &Obj<'py>,
) -> PyResult<()> {
    db.run(
        "UPDATE cleaner_manual_access SET active = 0 WHERE user_id = ? AND active = 1",
        (uid,),
    )?;
    let row=db.one("INSERT INTO cleaner_manual_access(user_id, base_url, remote_owner, token_enc) VALUES (?, ?, ?, ?) \
                    ON CONFLICT(user_id, base_url, remote_owner) DO UPDATE SET active = 1, token_enc = excluded.token_enc \
                    RETURNING id",(uid,address,owner,encrypted))?;
    db.run("UPDATE cleaner_contexts SET token_enc = ? WHERE user_id = ? AND resource = 'manual' AND connection_id = ?",
           (encrypted,uid,row.get_item("id")?.neg()?))?;
    Ok(())
}

#[pyfunction]
pub(crate) fn cleaner_manual_list<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    access: &Dict<'py>,
) -> PyResult<Dict<'py>> {
    let rows = db.run(
        "SELECT id, created FROM cleaner_contexts WHERE resource = 'manual' AND user_id = ? \
                     ORDER BY created DESC, id DESC",
        (uid,),
    )?;
    let items = PyList::empty(db.py());
    for row in rows.try_iter()? {
        let row = row?;
        items
            .append(obj!(db.py(),"id"=>row.get_item("id")?,"created"=>row.get_item("created")?))?;
    }
    cleaner_manual_chats(access, &items, None)
}

#[pyfunction]
pub(crate) fn cleaner_context_existing<'py>(
    db: &Obj<'py>,
    key: Triple<'py>,
    address: &Obj<'py>,
    token: &Obj<'py>,
    decrypt: &Obj<'py>,
    route_error: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let routed = !route_error.is_none();
    let sql = if routed {
        "SELECT c.*, r.id IS NOT NULL AS route FROM cleaner_contexts c \
         LEFT JOIN cleaner_route_contexts r ON r.id = c.id \
         WHERE c.resource = ? AND c.item_id = ? AND c.connection_id = ?"
    } else {
        "SELECT * FROM cleaner_contexts WHERE resource = ? AND item_id = ? AND connection_id = ?"
    };
    let row = db.one(sql, key)?;
    if row.is_none() {
        return Ok(None);
    }
    if (!routed || row.get_item("route")?.is_truthy()?) && row.get_item("base_url")?.eq(address)? {
        match decrypt.call1((row.get_item("token_enc")?,)) {
            Ok(known) if known.eq(token)? => return Ok(Some(row.get_item("remote_id")?)),
            Err(e) if !routed || !e.matches(db.py(), route_error)? => return Err(e),
            _ => (),
        }
    }
    db.run(
        "DELETE FROM cleaner_contexts WHERE id = ?",
        (row.get_item("id")?,),
    )?;
    Ok(None)
}

#[pyfunction]
pub(super) fn cleaner_commit_personal<'py>(
    db: &Obj<'py>,
    key: Triple<'py>,
    conn: &Obj<'py>,
    resource: Pair<'py>,
    source: Pair<'py>,
    handlers: Triple<'py>,
) -> PyResult<bool> {
    let (identifier, remote) = resource;
    let (snapshot, token) = source;
    let (check, encrypt, now) = handlers;
    let uid = conn.getattr("user_id")?;
    let parent = match cleaner_parent(key.0.extract()?, &key.1, &uid, false)? {
        Some(query) => !db
            .call_method1("execute", query.cast_into::<PyTuple>()?)?
            .call_method0("fetchone")?
            .is_none(),
        None => false,
    };
    let stale = !check.call1((conn,))?.eq(snapshot)? || !parent;
    let values = (conn.getattr("base_url")?, encrypt.call1((token,))?);
    apply(
        db,
        cleaner_context_writes(
            key,
            &identifier,
            &uid,
            &remote,
            values,
            &now.call0()?,
            (false, stale),
        )?,
    )?;
    Ok(!stale)
}

#[pyfunction]
pub(super) fn cleaner_commit_route<'py>(
    db: &Obj<'py>,
    key: Triple<'py>,
    owner: &Obj<'py>,
    resource: Triple<'py>,
    config: &Obj<'py>,
    fresh: &Obj<'py>,
    handlers: Pair<'py>,
) -> PyResult<bool> {
    let (identifier, remote, now) = resource;
    let (check, encrypt) = handlers;
    let stale = changed(fresh, config)? || check.call1((&key.0, &key.1))?.is_none();
    let values = (
        config.get_item("base_url")?,
        encrypt.call1((config.get_item("key")?,))?,
    );
    apply(
        db,
        cleaner_context_writes(
            key,
            &identifier,
            owner,
            &remote,
            values,
            &now,
            (true, stale),
        )?,
    )?;
    Ok(!stale)
}

#[pyfunction]
pub(super) fn cleaner_rejected_key<'py>(
    db: &Obj<'py>,
    address: &Obj<'py>,
    route: &Obj<'py>,
    token: &Obj<'py>,
    decrypt: &Obj<'py>,
    invalid: &Obj<'py>,
    retry: Pair<'py>,
) -> PyResult<usize> {
    let rows = db.all(
        "SELECT id, token_enc FROM cleaner_deletions WHERE route = ? AND base_url = ?",
        (route, address),
    )?;
    let gone = PyList::empty(db.py());
    for row in rows.try_iter()? {
        let row = row?;
        match decrypt.call1((row.get_item("token_enc")?,)) {
            Ok(key) if key.eq(token)? => gone.append(row.get_item("id")?)?,
            Err(e) if !e.matches(db.py(), invalid)? => return Err(e),
            _ => (),
        }
    }
    let retry_at = retry.0.call0()?.add(retry.1)?;
    apply(
        db,
        cleaner_retry_queries(&gone, route.is_truthy()?, &retry_at)?,
    )?;
    Ok(gone.len())
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(cleaner_saved_policy, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_read_settings, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_store_settings, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_manual_activate, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_manual_list, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_context_existing, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_commit_personal, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_commit_route, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_rejected_key, m)?)?;
    Ok(())
}
