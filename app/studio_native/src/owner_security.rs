//! Изменения доступа владельца. Транзакцией и отключением моста управляет owner_flow.
use crate::{
    account_actions::{
        account_active_login, account_disable, account_exa_key, account_queued_deletions,
        account_remove_share, account_share_token,
    },
    account_changes::revoked_notices,
    account_store::{account_emergency, account_session_key},
    admin_store::account_revoke_links,
    delivery_rules::profile_exa_key,
    sqlite::Obj,
};
use pyo3::prelude::*;
use pyo3::types::PyDict;

type Dict<'py> = Bound<'py, PyDict>;
type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Changes<'py> = (Obj<'py>, Obj<'py>, i64, i64);
type Emergency<'py> = (Obj<'py>, Vec<Obj<'py>>, Obj<'py>);

#[pyfunction]
pub(super) fn owner_deactivate<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    auth: &Obj<'py>,
    revoke: &Obj<'py>,
) -> PyResult<()> {
    account_disable(db, uid)?;
    auth.call_method1(
        "forget_sessions",
        (uid, auth.call_method1("end_sessions", (uid,))?),
    )?;
    revoke.call1((uid,))?;
    Ok(())
}

#[pyfunction]
pub(super) fn owner_matches_login<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    login: &Obj<'py>,
) -> PyResult<bool> {
    let row = account_active_login(db, uid)?;
    Ok(!row.is_none() && login.eq(row.get_item("login")?)?)
}

#[pyfunction]
fn owner_clear_browser<'py>(response: Obj<'py>, auth: &Obj<'py>) -> PyResult<Obj<'py>> {
    auth.call_method1("clear_file_cookie", (&response,))?;
    response.call_method(
        "delete_cookie",
        (auth.getattr("COOKIE")?,),
        Some(&obj!(auth.py(),"path"=>"/","secure"=>true,"httponly"=>true,"samesite"=>"lax")),
    )?;
    Ok(response)
}

#[pyfunction]
pub(super) fn owner_session_digest<'py>(
    db: &Obj<'py>,
    uid: i64,
    sid: &str,
    pattern: &Obj<'py>,
    now: &Obj<'py>,
    handle: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    if !pattern.call_method1("fullmatch", (sid,))?.is_truthy()? {
        return Ok(None);
    }
    account_session_key(db, uid, now.call0()?.extract()?, sid, handle)
}

#[pyfunction]
pub(super) fn owner_end_session<'py>(
    request: &Obj<'py>,
    sid: &Obj<'py>,
    digest_for: &Obj<'py>,
    auth: &Obj<'py>,
    journal: &Obj<'py>,
) -> PyResult<bool> {
    let state = request.getattr("state")?;
    let uid = state.getattr("user")?.getattr("id")?;
    let current = state.getattr("digest")?;
    if sid.eq(journal.call_method1("handle", (&current,))?)? {
        return Ok(false);
    }
    let digest = digest_for.call1((&uid, sid))?;
    auth.call_method1("end_session", (digest,))?;
    let options = obj!(state.py(),"detail"=>sid,"digest"=>current,"ip"=>auth.call_method1("client_ip",(request,))?);
    journal.call_method("record", (uid, "session_end"), Some(&options))?;
    Ok(true)
}

#[pyfunction]
pub(super) fn owner_close_others(
    request: &Obj<'_>,
    auth: &Obj<'_>,
    record: &Obj<'_>,
) -> PyResult<usize> {
    let state = request.getattr("state")?;
    let uid = state.getattr("user")?.getattr("id")?;
    let current = state.getattr("digest")?;
    let opts = obj!(state.py(),"keep_digest"=>&current);
    let digests = auth.call_method("end_sessions", (&uid,), Some(&opts))?;
    auth.call_method1("forget_sessions", (&uid, &digests))?;
    if digests.is_truthy()? {
        let options =
            obj!(state.py(),"digest"=>current,"ip"=>auth.call_method1("client_ip",(request,))?);
        record.call((uid, "sessions_end"), Some(&options))?;
    }
    digests.len()
}

fn drop_projects<'py>(
    uid: i64,
    projects: &Obj<'py>,
    revoke: &Obj<'py>,
) -> PyResult<(Obj<'py>, Obj<'py>)> {
    let grants = projects.call_method1("granted", (uid,))?;
    projects.call_method1("drop", (&grants,))?;
    Ok((grants, revoke.call1((uid,))?))
}

#[pyfunction]
pub(super) fn owner_emergency<'py>(
    db: &Obj<'py>,
    uid: i64,
    agents: bool,
    projects: &Obj<'py>,
    revoke: &Obj<'py>,
) -> PyResult<Emergency<'py>> {
    let (grants, _) = drop_projects(uid, projects, revoke)?;
    let (digests, revoked) = account_emergency(db, uid, agents)?;
    Ok((grants, digests, revoked))
}

#[pyfunction]
pub(super) fn owner_end_access<'py>(
    uid: i64,
    ip: &Obj<'py>,
    grants: &Obj<'py>,
    digests: &Obj<'py>,
    revoked: &Obj<'py>,
    hooks: Triple<'py>,
) -> PyResult<()> {
    let (record, wake, forget) = hooks;
    let opts = obj!(ip.py(),"device"=>"аварийный выход","ip"=>ip);
    for agent in revoked.try_iter()? {
        let agent = agent?;
        record.call(
            (
                uid,
                agent.get_item("id")?,
                agent.get_item("name")?,
                "revoke",
            ),
            Some(&opts),
        )?;
    }
    wake.call1((grants,))?;
    forget.call1((uid, digests))?;
    Ok(())
}

#[pyfunction]
pub(super) fn owner_share_address<'py>(
    db: &Obj<'py>,
    share_id: &Obj<'py>,
    request: &Obj<'py>,
    now: &Obj<'py>,
    decrypt: &Obj<'py>,
    share_url: &Obj<'py>,
) -> PyResult<Option<Dict<'py>>> {
    let uid = request.getattr("state")?.getattr("user")?.getattr("id")?;
    let row = account_share_token(db, share_id, &uid, now)?;
    if row.is_none() {
        return Ok(None);
    }
    let token = decrypt.call1((row.get_item("token_enc")?,))?;
    Ok(Some(obj!(db.py(),"url"=>share_url.call1((request,token))?)))
}

#[pyfunction]
pub(super) fn owner_revoke_share<'py>(
    db: &Obj<'py>,
    share_id: &Obj<'py>,
    request: &Obj<'py>,
    hooks: Triple<'py>,
) -> PyResult<()> {
    let (record, detail, ip) = hooks;
    let state = request.getattr("state")?;
    let uid = state.getattr("user")?.getattr("id")?;
    let row = account_remove_share(db, share_id, &uid)?;
    if !row.is_none() {
        let code = detail.call1((row.get_item("agent_id")?, row.get_item("item_kind")?))?;
        let options = obj!(db.py(),"detail"=>code,"digest"=>state.getattr("digest")?,"ip"=>ip.call1((request,))?);
        record.call((uid, "share_revoke"), Some(&options))?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn owner_revoke_everything<'py>(
    db: &Obj<'py>,
    uid: i64,
    projects: &Obj<'py>,
    revoke: &Obj<'py>,
    count_files: &Obj<'py>,
) -> PyResult<Changes<'py>> {
    let (grants, chat_grants) = drop_projects(uid, projects, revoke)?;
    let (shares, files) = account_revoke_links(db, uid, count_files)?;
    Ok((grants, chat_grants, shares, files))
}

#[pyfunction]
pub(super) fn owner_revocation_report<'py>(
    request: &Obj<'py>,
    changes: Changes<'py>,
    hooks: Triple<'py>,
) -> PyResult<Dict<'py>> {
    let py = request.py();
    let (grants, chat_grants, shares, files) = changes;
    let (notify, record, ip) = hooks;
    notify.call1((request, &grants))?;
    let state = request.getattr("state")?;
    for (event, detail) in revoked_notices(&chat_grants, shares, files)? {
        let options = obj!(py,"detail"=>detail,"digest"=>state.getattr("digest")?,"ip"=>ip.call1((request,))?);
        record.call(
            (state.getattr("user")?.getattr("id")?, event),
            Some(&options),
        )?;
    }
    let members = grants.len()? + chat_grants.extract::<usize>()?;
    Ok(obj!(py,"members"=>members,"shares"=>shares,"file_links"=>files))
}

#[pyfunction]
pub(super) fn owner_search_key<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    raw: &str,
    limit: usize,
    encrypt: &Obj<'py>,
) -> PyResult<()> {
    let key = profile_exa_key(raw, limit)?;
    account_exa_key(db, &encrypt.call1((key,))?, uid)
}

#[pyfunction]
pub(super) fn owner_storage<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    digest: &Obj<'py>,
    media: &Obj<'py>,
    stalled: &Obj<'py>,
    hidden: &Obj<'py>,
    storage: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let (files, since): (Obj, Obj) = media.call_method1("waiting", (uid,))?.extract()?;
    let result = media
        .call_method1("usage", (uid,))?
        .cast_into::<PyDict>()?
        .copy()?;
    result.set_item("pending", obj!(db.py(),"files"=>files,"since"=>since))?;
    let pending = account_queued_deletions(db, uid)?;
    if pending.is_truthy()? {
        result.set_item("cleaner_pending", pending)?;
        result.set_item("cleaner_stalled", stalled.call1((uid,))?)?;
    }
    result.call_method1("update", (storage.call1((uid, hidden.call1((digest,))?))?,))?;
    Ok(result)
}

#[pyfunction]
pub(super) fn owner_history_result<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    files: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let result = obj!(db.py(),"pending_files"=>files);
    let pending = account_queued_deletions(db, uid)?;
    if pending.is_truthy()? {
        result.set_item("cleaner_pending", pending)?;
    }
    Ok(result)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(owner_deactivate, m)?)?;
    m.add_function(wrap_pyfunction!(owner_matches_login, m)?)?;
    m.add_function(wrap_pyfunction!(owner_clear_browser, m)?)?;
    m.add_function(wrap_pyfunction!(owner_session_digest, m)?)?;
    m.add_function(wrap_pyfunction!(owner_end_session, m)?)?;
    m.add_function(wrap_pyfunction!(owner_close_others, m)?)?;
    m.add_function(wrap_pyfunction!(owner_emergency, m)?)?;
    m.add_function(wrap_pyfunction!(owner_end_access, m)?)?;
    m.add_function(wrap_pyfunction!(owner_share_address, m)?)?;
    m.add_function(wrap_pyfunction!(owner_revoke_share, m)?)?;
    m.add_function(wrap_pyfunction!(owner_revoke_everything, m)?)?;
    m.add_function(wrap_pyfunction!(owner_revocation_report, m)?)?;
    m.add_function(wrap_pyfunction!(owner_search_key, m)?)?;
    m.add_function(wrap_pyfunction!(owner_storage, m)?)?;
    m.add_function(wrap_pyfunction!(owner_history_result, m)?)?;
    Ok(())
}
