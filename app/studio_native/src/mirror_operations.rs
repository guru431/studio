//! Выбор копий и проверка адресов зеркала. Снимки читаются на соединении сервера,
//! история разбирается по одному блобу вне потока событий.
use crate::{
    device_catalog::hex_id,
    mirror_catalog::{
        mirror_after_turn, mirror_find_copy, mirror_get_copy, mirror_group_members, mirror_reassign,
    },
    mirror_changes::{mirror_pair_view, mirror_seal_states, mirror_snapshot_query},
    mirror_store::{mirror_commit_pair, mirror_exclusion_policy, mirror_write_policy},
    mirror_tasks::{mirror_check_policy, mirror_list_copies},
    mirror_transfer::{mirror_running, mirror_same_address},
    mirrors::collect_versions,
    project_state::{mirror_pair_ok, mirror_policy},
    sqlite::{Db, Obj},
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString, PyTuple};
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Tuple<'py> = Bound<'py, PyTuple>;
type Pair<'py> = (Obj<'py>, Obj<'py>);
type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Four<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);

#[pyfunction]
pub(super) fn mirror_new_group<'py>(db: &Obj<'py>, uid: &Obj<'py>) -> PyResult<Obj<'py>> {
    db.run("INSERT INTO mirror_groups(user_id) VALUES(?)", (uid,))?
        .getattr("lastrowid")
}

#[pyfunction]
pub(super) fn mirror_set_policy<'py>(
    db: &Obj<'py>,
    grp: i64,
    paths: &List<'py>,
    patterns: Option<List<'py>>,
    config: Four<'py>,
) -> PyResult<()> {
    let (marker, unseal, seal, invalid) = config;
    let patterns = match patterns {
        Some(given) => given,
        None => match mirror_exclusion_policy(db, grp, &unseal) {
            Ok((_, existing)) => existing.cast_into()?,
            Err(e) if e.is_instance(db.py(), &invalid) => PyList::empty(db.py()),
            Err(e) => return Err(e),
        },
    };
    mirror_write_policy(db, grp, paths, &patterns, &marker, &seal)
}

#[pyfunction]
pub(super) fn mirror_save_revisions<'py>(
    db: &Obj<'py>,
    cid: i64,
    confirmed: &Obj<'py>,
    seal: &Obj<'py>,
) -> PyResult<()> {
    let blob = seal.call1((confirmed.is_truthy()?.then_some(confirmed),))?;
    db.run(
        "UPDATE mirror_copies SET file_revisions=? WHERE id=?",
        (blob, cid),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn mirror_read_pair<'py>(
    db: &Obj<'py>,
    x: i64,
    y: i64,
    decode: &Obj<'py>,
    factory: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let row = db.one(
        "SELECT * FROM mirror_pairs WHERE a=? AND b=?",
        (x.min(y), x.max(y)),
    )?;
    mirror_pair_view(&row, x, decode, factory)
}

#[pyfunction]
pub(super) fn mirror_last_sync<'py>(db: &Obj<'py>, x: i64, y: i64) -> PyResult<Option<Obj<'py>>> {
    let row = db.one(
        "SELECT synced FROM mirror_pairs WHERE a=? AND b=?",
        (x.min(y), x.max(y)),
    )?;
    if row.is_none() {
        Ok(None)
    } else {
        Ok(Some(row.get_item(0)?))
    }
}

#[pyfunction]
pub(super) fn mirror_decode_versions<'py>(
    blobs: &List<'py>,
    state: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let py = state.py();
    let decode = |blob: Obj<'py>| -> PyResult<Obj<'py>> {
        let value = state.call1((blob,))?;
        Ok(if value.is_truthy()? {
            value
        } else {
            PyDict::new(py).into_any()
        })
    };
    let kept = decode(blobs.get_item(0)?)?;
    collect_versions(py, kept.cast()?, blobs.iter().skip(1).map(decode))
}

#[pyfunction]
pub(super) fn mirror_read_snapshot<'py>(db: &Obj<'py>, x: i64, y: i64) -> PyResult<Tuple<'py>> {
    let (sql, args) = mirror_snapshot_query(x, y);
    let row = db.one(&sql, args)?;
    (
        row.get_item(0)?,
        row.get_item(1)?,
        row.get_item(2)?,
        row.get_item(3)?,
    )
        .into_pyobject(db.py())
}

#[pyfunction]
pub(super) fn mirror_write_snapshot<'py>(
    db: &Obj<'py>,
    ids: (i64, i64),
    values: (Dict<'py>, Dict<'py>),
    synced: &Obj<'py>,
    first: bool,
    codec: (Obj<'py>, Obj<'py>, usize),
) -> PyResult<()> {
    let (x, y) = ids;
    let snap = mirror_read_snapshot(db, x, y)?;
    let bytes = mirror_seal_states(&snap, &values.0, &values.1, &codec.0, &codec.1, codec.2)?;
    mirror_commit_pair(db, x, y, &snap, bytes.extract()?, synced, first)?;
    Ok(())
}

#[pyfunction]
pub(super) fn mirror_display_name<'py>(
    row: &Obj<'py>,
    location: &Obj<'py>,
    invalid: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let py = row.py();
    let result = PyDict::new(py);
    let info = match location.call1((row,)) {
        Err(e) if e.is_instance(py, invalid) => return Ok(result),
        other => other?,
    };
    if !info.is_none() {
        let name = info.call_method1("get", ("name",))?;
        if name.is_instance_of::<PyString>() {
            result.set_item("name", name)?;
        }
    }
    Ok(result)
}

#[pyfunction]
pub(super) fn mirror_project_list<'py>(
    db: &Obj<'py>,
    aid: i64,
    pid: &Obj<'py>,
    links: &Dict<'py>,
    jobs: &Dict<'py>,
    checks: Triple<'py>,
) -> PyResult<Dict<'py>> {
    let (place, read, invalid) = checks;
    let mine = mirror_find_copy(db, aid, pid, None)?;
    let policy = if mine.is_none() {
        None
    } else {
        match read.call1((mine.get_item("grp")?,)) {
            Ok(data) => Some(data.extract()?),
            Err(e) if e.is_instance(db.py(), &invalid) => None,
            Err(e) => return Err(e),
        }
    };
    mirror_list_copies(db, aid, &mine, links, jobs, &place, policy)
}

#[pyfunction]
pub(super) fn mirror_pair_access<'py>(
    db: &Obj<'py>,
    request: &Obj<'py>,
    aid: i64,
    pid: &Obj<'py>,
    cid: i64,
    owner: &Obj<'py>,
) -> PyResult<Option<Pair<'py>>> {
    let mine = mirror_find_copy(db, aid, pid, None)?;
    let other = mirror_get_copy(db, cid, true)?;
    if !mirror_pair_ok(&mine, &other)? {
        return Ok(None);
    }
    owner.call1((request, other.get_item("agent")?))?;
    Ok(Some((mine, other)))
}

#[pyfunction]
pub(super) fn mirror_owned_copy<'py>(
    db: &Obj<'py>,
    request: &Obj<'py>,
    cid: i64,
    owner: &Obj<'py>,
    http: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let row = mirror_get_copy(db, cid, true)?;
    if row.is_none() {
        return Ok(None);
    }
    if let Err(e) = owner.call1((request, row.get_item("agent")?)) {
        if e.is_instance(db.py(), http) {
            return Ok(None);
        }
        return Err(e);
    }
    Ok(Some(row))
}

#[pyfunction]
pub(super) fn mirror_is_busy<'py>(
    row: &Obj<'py>,
    transfers: &Dict<'py>,
    jobs: &Dict<'py>,
) -> PyResult<bool> {
    Ok(transfers.contains(row.get_item("agent")?)?
        || mirror_running(jobs, row.get_item("id")?.extract()?, false)?)
}

#[pyfunction]
pub(super) fn mirror_transfer_policy<'py>(
    agents: &Obj<'py>,
    exclude: &Obj<'py>,
    patterns: &Obj<'py>,
    limit: usize,
    names: Pair<'py>,
    require: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let policy = mirror_policy(exclude, patterns, limit)?;
    mirror_check_policy(
        agents,
        None,
        (exclude.clone(), patterns.clone()),
        names,
        require,
    )?;
    Ok(policy)
}

#[pyfunction]
pub(super) fn mirror_validate_policy<'py>(
    db: &Obj<'py>,
    grp: i64,
    transfers: &Dict<'py>,
    policy: Pair<'py>,
    names: Pair<'py>,
    require: &Obj<'py>,
) -> PyResult<bool> {
    let agents = PyList::empty(db.py());
    for row in mirror_group_members(db, grp)?.try_iter()? {
        agents.append(row?.get_item("agent")?)?;
    }
    mirror_check_policy(agents.as_any(), Some(transfers), policy, names, require)
}

#[pyfunction]
pub(super) fn mirror_target_id<'py>(target: &Obj<'py>) -> PyResult<Option<Obj<'py>>> {
    let pid = target.call_method1("get", ("pid",))?;
    Ok(hex_id(&pid, 16).then_some(pid))
}

#[pyfunction]
pub(super) fn mirror_private<'py>(db: &Obj<'py>, aid: &Obj<'py>, pid: &Obj<'py>) -> PyResult<bool> {
    Ok(db
        .one(
            "SELECT 1 FROM project_members WHERE agent_id=? AND project=? LIMIT 1",
            (aid, pid),
        )?
        .is_none())
}

#[pyfunction]
pub(super) fn mirror_compare_scope<'py>(
    mine: &Obj<'py>,
    other: &Obj<'py>,
    target: &Obj<'py>,
    to: &Obj<'py>,
    links: &Dict<'py>,
    checks: Pair<'py>,
) -> PyResult<Four<'py>> {
    let (pid, private) = checks;
    let project = pid.call1((target,))?;
    let destination = other.get_item("agent")?;
    private.call1((&destination, &project))?;
    let aid = mine.get_item("agent")?;
    let platform = |agent: &Obj<'py>| -> PyResult<Obj<'py>> {
        let link = links
            .get_item(agent)?
            .ok_or_else(|| PyValueError::new_err("offline"))?;
        link.getattr("hello")?.call_method1("get", ("platform",))
    };
    let dest = platform(&destination)?;
    let source = platform(&aid)?;
    let scope = (
        mine.get_item("id")?,
        aid,
        mine.get_item("project")?,
        other.get_item("id")?,
        to,
        &project,
    )
        .into_pyobject(mine.py())?;
    Ok((project, scope.into_any(), dest, source))
}

#[pyfunction]
pub(super) fn mirror_update_folder<'py>(
    db: &Obj<'py>,
    row: &Obj<'py>,
    project: &Obj<'py>,
    found: &Dict<'py>,
    jobs: (Dict<'py>, Dict<'py>),
    callbacks: Triple<'py>,
) -> PyResult<()> {
    let (private, key, place) = callbacks;
    let latest = mirror_get_copy(db, row.get_item("id")?.extract()?, false)?;
    if !mirror_same_address(row, &latest)? {
        return Err(PyValueError::new_err("changed"));
    }
    if mirror_is_busy(row, &jobs.0, &jobs.1)? {
        return Err(PyValueError::new_err("busy"));
    }
    private.call1((row.get_item("agent")?, project))?;
    if !mirror_reassign(db, row, project, found, &key, &place)? {
        return Err(PyValueError::new_err("exists"));
    }
    Ok(())
}

#[pyfunction]
pub(super) fn mirror_agent_record<'py>(
    db: &Obj<'py>,
    aid: &Obj<'py>,
    name_only: bool,
) -> PyResult<Obj<'py>> {
    let query = if name_only {
        "SELECT name FROM agents WHERE id=?"
    } else {
        "SELECT id, name, user_id, has_pin FROM agents WHERE id=?"
    };
    db.one(query, (aid,))
}

#[pyfunction]
pub(super) fn mirror_after_work<'py>(
    db: &Obj<'py>,
    request: &Obj<'py>,
    aid: i64,
    pid: &Obj<'py>,
    jobs: (Dict<'py>, Dict<'py>),
    options: (usize, usize, bool),
    checks: Triple<'py>,
) -> PyResult<Option<Pair<'py>>> {
    let (owner, http, session) = checks;
    let mine = mirror_find_copy(db, aid, pid, None)?;
    if mine.is_none()
        || !(mine.get_item("auto")?.is_truthy()?
            || mine.get_item("review_after_turn")?.is_truthy()?)
    {
        return Ok(None);
    }
    if let Err(e) = owner.call1((request, aid)) {
        if e.is_instance(db.py(), &http) {
            return Ok(None);
        }
        return Err(e);
    }
    let live = session
        .call1((request.getattr("state")?.getattr("digest")?, true))?
        .is_truthy()?;
    let rows = mirror_group_members(db, mine.get_item("grp")?.extract()?)?;
    let pending = mirror_after_turn(
        &mine,
        rows.cast()?,
        &jobs.0,
        &jobs.1,
        (options.0, options.1),
        live,
        options.2,
    )?;
    Ok(Some((mine, pending.into_any())))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(mirror_new_group, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_set_policy, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_save_revisions, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_read_pair, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_last_sync, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_decode_versions, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_read_snapshot, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_write_snapshot, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_display_name, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_project_list, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_pair_access, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_owned_copy, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_is_busy, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_transfer_policy, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_validate_policy, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_target_id, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_private, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_compare_scope, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_update_folder, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_agent_record, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_after_work, m)?)?;
    Ok(())
}
