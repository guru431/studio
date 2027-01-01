//! Запись сессии, подготовка обновления и отправка хода Open WebUI.
//! Ключи шифруются штатной функцией Studio. Рабочий токен остаётся только в памяти.
use crate::agent_json::{default_json, json_decode};
use crate::owui_delivery::{
    owui_refresh, owui_registration, owui_secret, owui_token_put, owui_watch_query,
};
use crate::owui_flow::owui_options;
use crate::owui_send::owui_payload;
use crate::owui_session::owui_identity;
use crate::owui_socket::owui_watcher_close;
use crate::sqlite::{Db, Obj};
use pyo3::exceptions::PyKeyError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString, PyTuple};

type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Pair<'py> = (Obj<'py>, Obj<'py>);
type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Handlers<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type Message<'py> = (String, Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type Cache<'py> = (Dict<'py>, f64);

#[pyfunction]
fn owui_read_identity<'py>(
    row: &Obj<'py>,
    decrypt: &Obj<'py>,
    invalid: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let py = row.py();
    let data = decrypt
        .call1((row.get_item("who_enc")?,))
        .and_then(|v| json_decode(&v));
    match data {
        Ok(value) if value.is_instance_of::<PyDict>() => Ok(value.cast_into::<PyDict>()?),
        Err(e) if !e.matches(py, invalid)? => Err(e),
        _ => Ok(PyDict::new(py)),
    }
}

fn identity<'py>(found: &Dict<'py>, encrypt: &Obj<'py>) -> PyResult<Obj<'py>> {
    let who = owui_identity(found)?;
    encrypt.call1((default_json(&who)?,))
}

fn issue_secret<'py>(
    factory: &Obj<'py>,
    session: &Obj<'py>,
    issue: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    factory.call1((
        session,
        issue.get_item("refresh_token")?,
        factory.py().None(),
    ))
}

#[pyfunction]
pub(crate) fn owui_add_account<'py>(
    db: &Obj<'py>,
    target: &Obj<'py>,
    found: &Dict<'py>,
    issue: &Obj<'py>,
    handlers: Pair<'py>,
    cache: Cache<'py>,
    now: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let (secret_type, encrypt) = handlers;
    let (tokens, duration) = cache;
    let secret = issue_secret(&secret_type, &issue.get_item("session_id")?, issue)?;
    let stamp = now.call0()?;
    let who = identity(found, &encrypt)?;
    let sealed = encrypt.call1((owui_secret(&secret)?,))?;
    let query = owui_registration(target, &who, &sealed, &stamp)?;
    let aid = db
        .call_method1("execute", query.cast_into::<PyTuple>()?)?
        .getattr("lastrowid")?;
    owui_token_put(&tokens, &aid, issue, stamp.extract()?, duration)?;
    Ok(aid)
}

#[pyfunction]
pub(super) fn owui_restore_session<'py>(
    db: &Obj<'py>,
    acc: &Obj<'py>,
    current: &Obj<'py>,
    found: &Dict<'py>,
    issue: &Obj<'py>,
    handlers: Handlers<'py>,
    cache: Cache<'py>,
) -> PyResult<()> {
    let (secret_type, save, encrypt, now) = handlers;
    let (tokens, duration) = cache;
    let stamp = now.call0()?;
    let aid = acc.getattr("id")?;
    save.call1((
        &aid,
        issue_secret(&secret_type, &issue.get_item("session_id")?, issue)?,
    ))?;
    if !current.is_truthy()? {
        db.run(
            "UPDATE owui_accounts SET who_enc = ? WHERE id = ?",
            (identity(found, &encrypt)?, &aid),
        )?;
    }
    db.run(
        "UPDATE owui_accounts SET state = 'ok', version = ?, used = ? WHERE id = ?",
        (acc.getattr("version")?, &stamp, &aid),
    )?;
    owui_token_put(&tokens, &aid, issue, stamp.extract()?, duration)?;
    Ok(())
}

#[pyfunction]
fn owui_begin_refresh<'py>(
    db: &Obj<'py>,
    aid: &Obj<'py>,
    force: bool,
    stale: &Obj<'py>,
    handlers: Handlers<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let (fresh, load, save, new_id) = handlers;
    let row = db.one("SELECT state FROM owui_accounts WHERE id=?", (aid,))?;
    if row.is_none() || row.get_item("state")?.eq("relogin")? {
        return Ok(None);
    }
    let token = fresh.call1((aid, force, stale))?;
    if token.is_truthy()? {
        return Ok(Some(token));
    }
    let secret = match load.call1((aid,)) {
        Ok(value) => value,
        Err(e) if e.is_instance_of::<PyKeyError>(db.py()) => return Ok(None),
        Err(e) => return Err(e),
    };
    let (changed, payload) = owui_refresh(&secret, &new_id)?;
    // Записать request_id раньше сетевого обращения. При обрыве повторим ту же ротацию.
    if changed {
        save.call1((aid, &secret))?;
    }
    Ok(Some(
        (secret.getattr("session_id")?, payload)
            .into_pyobject(db.py())?
            .into_any(),
    ))
}

#[pyfunction]
pub(super) fn owui_session_token<'py>(
    account: &Obj<'py>,
    fresh: &Obj<'py>,
    relogin: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    if account.getattr("state")?.eq("relogin")? {
        return Err(PyErr::from_value(relogin.call0()?));
    }
    fresh.call1((account.getattr("id")?,))
}

type Refresh<'py> = (Option<Obj<'py>>, Option<Pair<'py>>);

#[pyfunction]
pub(crate) fn owui_prepare_refresh<'py>(
    db: &Obj<'py>,
    aid: &Obj<'py>,
    force: bool,
    stale: &Obj<'py>,
    handlers: Handlers<'py>,
    relogin: &Obj<'py>,
) -> PyResult<Refresh<'py>> {
    let Some(prepared) = owui_begin_refresh(db, aid, force, stale, handlers)? else {
        return Err(PyErr::from_value(relogin.call0()?));
    };
    if prepared.is_instance_of::<PyString>() {
        return Ok((Some(prepared), None));
    }
    Ok((None, Some(prepared.extract()?)))
}

#[pyfunction]
pub(super) fn owui_complete_refresh<'py>(
    db: &Obj<'py>,
    aid: &Obj<'py>,
    session_id: &Obj<'py>,
    body: &Obj<'py>,
    handlers: Triple<'py>,
    cache: Cache<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let (secret_type, save, now) = handlers;
    let (tokens, duration) = cache;
    let stamp = now.call0()?;
    if !save
        .call1((aid, issue_secret(&secret_type, session_id, body)?))?
        .is_truthy()?
    {
        return Ok(None);
    }
    db.run(
        "UPDATE owui_accounts SET used = ? WHERE id = ?",
        (&stamp, aid),
    )?;
    Ok(Some(owui_token_put(
        &tokens,
        aid,
        body,
        stamp.extract()?,
        duration,
    )?))
}

#[pyfunction]
fn owui_guard_watch<'py>(
    db: &Obj<'py>,
    digest: &Obj<'py>,
    uid: Obj<'py>,
    aid: Obj<'py>,
    now: &Obj<'py>,
    locked: &Obj<'py>,
) -> PyResult<bool> {
    let (sql, args) = owui_watch_query(digest.clone(), uid, aid);
    let row = db.one(sql, args)?;
    Ok(!row.is_none()
        && !row.get_item("disabled")?.is_truthy()?
        && row.get_item("expires")?.gt(now.call0()?)?
        && !locked.call1((digest, "owui"))?.is_truthy()?)
}

#[pyfunction]
fn owui_forget_watchers<'py>(
    watches: &Dict<'py>,
    uid: &Obj<'py>,
    digest: &Obj<'py>,
    unwatch: &Obj<'py>,
    closed: &Obj<'py>,
) -> PyResult<()> {
    let group = watches.call_method1("pop", ((uid, digest), PyTuple::empty(watches.py())))?;
    for watch in group.try_iter()? {
        let watch = watch?;
        let queue = watch.getattr("q")?;
        unwatch.call1((watch.getattr("aid")?, &queue))?;
        owui_watcher_close(&queue, closed)?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn owui_send_request<'py>(
    config: &Obj<'py>,
    models: &Obj<'py>,
    settings: &Obj<'py>,
    fields: Message<'py>,
    previous: &List<'py>,
    items: &List<'py>,
    handlers: Triple<'py>,
) -> PyResult<Option<(Obj<'py>, Dict<'py>)>> {
    let (model, text, sid, chat, parent) = fields;
    let (new_id, now, modes) = handlers;
    let Some((meta, ui)) = owui_options(models, settings, &model) else {
        return Ok(None);
    };
    let message = new_id.call0()?.str()?.into_any();
    let answer = new_id.call0()?.str()?.into_any();
    let stamp = now.call0()?.extract::<f64>()? as i64;
    let turn = (
        model.into_pyobject(config.py())?.into_any(),
        text,
        sid,
        chat,
        parent,
        message,
        answer.clone(),
        stamp,
    );
    let payload = owui_payload(config, &meta, &ui, turn, previous, items, &modes)?;
    Ok(Some((answer, payload)))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(owui_session_token, m)?)?;
    m.add_function(wrap_pyfunction!(owui_prepare_refresh, m)?)?;
    m.add_function(wrap_pyfunction!(owui_read_identity, m)?)?;
    m.add_function(wrap_pyfunction!(owui_add_account, m)?)?;
    m.add_function(wrap_pyfunction!(owui_restore_session, m)?)?;
    m.add_function(wrap_pyfunction!(owui_begin_refresh, m)?)?;
    m.add_function(wrap_pyfunction!(owui_complete_refresh, m)?)?;
    m.add_function(wrap_pyfunction!(owui_guard_watch, m)?)?;
    m.add_function(wrap_pyfunction!(owui_forget_watchers, m)?)?;
    m.add_function(wrap_pyfunction!(owui_send_request, m)?)?;
    Ok(())
}
