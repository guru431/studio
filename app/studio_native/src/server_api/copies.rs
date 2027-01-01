//! Хранилище групп зеркал. Кодек и лимиты общие для ручного и автоматического переноса.
use super::{Dict, db};
use crate::{
    agent_json::{json_decode, mirror_json},
    mirror_catalog::{
        mirror_copy_data, mirror_find_copy, mirror_get_copy, mirror_group_clashes,
        mirror_group_members, mirror_project_counts, mirror_unknown_copies,
    },
    mirror_changes::mirror_seal_states,
    mirror_operations::{
        mirror_decode_versions, mirror_last_sync, mirror_new_group, mirror_read_pair,
        mirror_read_snapshot, mirror_save_revisions, mirror_set_policy, mirror_write_snapshot,
    },
    mirror_plan::mirror_union,
    mirror_store::{
        mirror_adopt, mirror_adopt_row, mirror_combine_copies, mirror_commit_pair,
        mirror_exclusion_policy, mirror_held_blobs, mirror_insert_copy, mirror_merge_groups,
        mirror_place, mirror_remove_copy,
    },
    mirror_sync::mirror_address,
    request_state::scope,
    sqlite::Obj,
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyList, PyTuple};
use std::collections::BTreeSet;

type List<'py> = Bound<'py, PyList>;
type Tuple<'py> = Bound<'py, PyTuple>;
type Blobs<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
fn groups(py: Python<'_>) -> PyResult<Bound<'_, PyModule>> {
    py.import("mirror_groups")
}
fn codec(py: Python<'_>) -> PyResult<(Obj<'_>, Obj<'_>, usize)> {
    let m = groups(py)?;
    Ok((
        m.getattr("_state")?,
        m.getattr("_seal")?,
        m.getattr("HELD_MAX")?.extract()?,
    ))
}

#[pyfunction]
fn copy_name_key<'py>(name: &Obj<'py>) -> PyResult<Obj<'py>> {
    name.py()
        .import("security")?
        .call_method1("digest", (name.call_method0("casefold")?,))
}

#[pyfunction]
fn copy_find<'py>(aid: i64, pid: &Obj<'py>) -> PyResult<Obj<'py>> {
    mirror_find_copy(&db(pid.py())?, aid, pid, None)
}

#[pyfunction]
fn copy_project_counts(py: Python<'_>, aid: i64) -> PyResult<Dict<'_>> {
    mirror_project_counts(&db(py)?, aid)
}

#[pyfunction]
fn copy_get(py: Python<'_>, cid: i64) -> PyResult<Obj<'_>> {
    mirror_get_copy(&db(py)?, cid, false)
}

#[pyfunction]
fn copy_members(py: Python<'_>, grp: i64) -> PyResult<Obj<'_>> {
    mirror_group_members(&db(py)?, grp)
}

#[pyfunction(signature=(aid,*,names=true,projects=true))]
fn copy_unlocated(py: Python<'_>, aid: i64, names: bool, projects: bool) -> PyResult<Obj<'_>> {
    mirror_unknown_copies(&db(py)?, aid, names, projects)
}

#[pyfunction]
fn copy_unseal<'py>(blob: &Obj<'py>) -> PyResult<Obj<'py>> {
    json_decode(
        &blob
            .py()
            .import("security")?
            .call_method1("decrypt", (blob,))?,
    )
}

#[pyfunction]
fn copy_seal_value<'py>(value: &Obj<'py>) -> PyResult<Obj<'py>> {
    if value.is_none() {
        return Ok(value.clone());
    }
    value
        .py()
        .import("security")?
        .call_method1("encrypt", (mirror_json(value)?,))
}

#[pyfunction]
fn copy_saved_state<'py>(blob: &Obj<'py>) -> PyResult<Obj<'py>> {
    if blob.is_none() {
        return Ok(blob.clone());
    }
    let py = blob.py();
    match copy_unseal(blob) {
        Err(e) if e.is_instance(py, &groups(py)?.getattr("InvalidToken")?) => {
            Ok(py.None().into_bound(py))
        }
        other => other,
    }
}

#[pyfunction]
fn copy_location<'py>(row: &Obj<'py>) -> PyResult<Option<Dict<'py>>> {
    mirror_address(row, &row.py().import("security")?.getattr("decrypt")?)
}

#[pyfunction]
fn copy_create_group<'py>(user_id: &Obj<'py>) -> PyResult<Obj<'py>> {
    mirror_new_group(&db(user_id.py())?, user_id)
}

#[pyfunction]
fn copy_add<'py>(
    grp: i64,
    agent: i64,
    project: &Obj<'py>,
    root: Obj<'py>,
    name: Obj<'py>,
    folder: Obj<'py>,
) -> PyResult<i64> {
    let py = project.py();
    let m = groups(py)?;
    mirror_insert_copy(
        &db(py)?,
        grp,
        agent,
        project,
        (root, name, folder),
        &m.getattr("name_key")?,
        &m.getattr("_seal")?,
    )
}

#[pyfunction]
fn copy_exclusion_policy(py: Python<'_>, grp: i64) -> PyResult<(Obj<'_>, Obj<'_>)> {
    mirror_exclusion_policy(&db(py)?, grp, &groups(py)?.getattr("_unseal")?)
}

#[pyfunction]
fn copy_exclusions(py: Python<'_>, grp: i64) -> PyResult<Obj<'_>> {
    Ok(copy_exclusion_policy(py, grp)?.0)
}

#[pyfunction(signature=(grp,paths,patterns=None))]
fn copy_write_exclusions<'py>(
    grp: i64,
    paths: &List<'py>,
    patterns: Option<List<'py>>,
) -> PyResult<()> {
    let py = paths.py();
    let m = groups(py)?;
    mirror_set_policy(
        &db(py)?,
        grp,
        paths,
        patterns,
        (
            m.getattr("PATTERN_POLICY")?,
            m.getattr("_unseal")?,
            m.getattr("_seal")?,
            m.getattr("InvalidToken")?,
        ),
    )
}

#[pyfunction]
fn copy_clashes(py: Python<'_>, g1: i64, g2: i64) -> PyResult<List<'_>> {
    mirror_group_clashes(&db(py)?, g1, g2)
}

#[pyfunction]
fn copy_union<'py>(left: &List<'py>, right: &List<'py>) -> PyResult<List<'py>> {
    let py = left.py();
    let m = groups(py)?;
    match mirror_union(left, right, m.getattr("EXCLUDE_MAX")?.extract()?) {
        Err(e) if e.is_instance_of::<PyValueError>(py) => {
            Err(PyErr::from_value(m.call_method0("TooManyExclusions")?))
        }
        result => result,
    }
}

#[pyfunction]
fn copy_merge(py: Python<'_>, into: i64, other: i64) -> PyResult<()> {
    let m = groups(py)?;
    mirror_merge_groups(
        &db(py)?,
        into,
        other,
        &m.getattr("exclusion_policy")?,
        &m.getattr("set_exclusions")?,
        (m.getattr("InvalidToken")?, m.getattr("TooManyExclusions")?),
        m.getattr("EXCLUDE_MAX")?.extract()?,
    )
}

#[pyfunction(signature=(cid,*,prune=true))]
fn copy_remove(py: Python<'_>, cid: i64, prune: bool) -> PyResult<()> {
    mirror_remove_copy(&db(py)?, cid, prune)
}

#[pyfunction]
fn copy_revisions(py: Python<'_>, cid: i64) -> PyResult<Obj<'_>> {
    mirror_copy_data(&db(py)?, cid, true, &groups(py)?.getattr("_state")?)
}

#[pyfunction]
fn copy_save_revisions(cid: i64, confirmed: &Obj<'_>) -> PyResult<()> {
    mirror_save_revisions(
        &db(confirmed.py())?,
        cid,
        confirmed,
        &groups(confirmed.py())?.getattr("_seal")?,
    )
}

#[pyfunction]
fn copy_pair(py: Python<'_>, x: i64, y: i64) -> PyResult<Obj<'_>> {
    let m = groups(py)?;
    mirror_read_pair(&db(py)?, x, y, &m.getattr("_state")?, &m.getattr("Pair")?)
}

#[pyfunction]
fn copy_synced(py: Python<'_>, x: i64, y: i64) -> PyResult<Option<Obj<'_>>> {
    mirror_last_sync(&db(py)?, x, y)
}

#[pyfunction]
fn copy_kept(py: Python<'_>, cid: i64) -> PyResult<Obj<'_>> {
    mirror_copy_data(&db(py)?, cid, false, &groups(py)?.getattr("_state")?)
}

#[pyfunction]
fn copy_held_blobs(py: Python<'_>, x: i64) -> PyResult<List<'_>> {
    mirror_held_blobs(&db(py)?, x)
}

#[pyfunction]
fn copy_held_from<'py>(blobs: &List<'py>) -> PyResult<Dict<'py>> {
    mirror_decode_versions(blobs, &groups(blobs.py())?.getattr("_state")?)
}

#[pyfunction]
fn copy_held(py: Python<'_>, x: i64) -> PyResult<Dict<'_>> {
    copy_held_from(&copy_held_blobs(py, x)?)
}

#[pyfunction]
fn copy_snapshot(py: Python<'_>, x: i64, y: i64) -> PyResult<Tuple<'_>> {
    mirror_read_snapshot(&db(py)?, x, y)
}

#[pyfunction]
fn copy_compute<'py>(
    snap: &Tuple<'py>,
    state_x: &Dict<'py>,
    state_y: &Dict<'py>,
) -> PyResult<Tuple<'py>> {
    let (read, seal, limit) = codec(snap.py())?;
    mirror_seal_states(snap, state_x, state_y, &read, &seal, limit)
}

#[pyfunction(signature=(x,y,snap,blobs,synced,*,only_new=false))]
fn copy_commit<'py>(
    x: i64,
    y: i64,
    snap: &Tuple<'py>,
    blobs: Blobs<'py>,
    synced: &Obj<'py>,
    only_new: bool,
) -> PyResult<Option<bool>> {
    mirror_commit_pair(&db(snap.py())?, x, y, snap, blobs, synced, only_new)
}

#[pyfunction]
fn copy_save<'py>(
    x: i64,
    y: i64,
    state_x: Dict<'py>,
    state_y: Dict<'py>,
    synced: &Obj<'py>,
) -> PyResult<()> {
    let py = state_x.py();
    mirror_write_snapshot(
        &db(py)?,
        (x, y),
        (state_x, state_y),
        synced,
        false,
        codec(py)?,
    )
}

#[pyfunction]
fn copy_seal_pair<'py>(x: i64, y: i64, state_x: Dict<'py>, state_y: Dict<'py>) -> PyResult<()> {
    let py = state_x.py();
    mirror_write_snapshot(
        &db(py)?,
        (x, y),
        (state_x, state_y),
        py.None().bind(py),
        true,
        codec(py)?,
    )
}

#[pyfunction]
fn copy_combine(keep: &Obj<'_>, drop: &Obj<'_>) -> PyResult<()> {
    let py = keep.py();
    let m = groups(py)?;
    let (read, seal, limit) = codec(py)?;
    mirror_combine_copies(
        &db(py)?,
        keep,
        drop,
        &m.getattr("merge")?,
        (m.getattr("_kept")?, read, seal),
        limit,
    )
}

#[pyfunction(signature=(cid,*,project=None,root=None,name=None,folder=None))]
fn copy_place(
    py: Python<'_>,
    cid: i64,
    project: Option<Py<PyAny>>,
    root: Option<Py<PyAny>>,
    name: Option<Py<PyAny>>,
    folder: Option<Py<PyAny>>,
) -> PyResult<i64> {
    let m = groups(py)?;
    let optional = |v: Option<Py<PyAny>>| v.unwrap_or_else(|| py.None()).into_bound(py);
    mirror_place(
        &db(py)?,
        cid,
        &optional(project),
        (optional(root), optional(name), optional(folder)),
        &m.getattr("name_key")?,
        &m.getattr("_seal")?,
        &m.getattr("_merge_copies")?,
    )
}

#[pyfunction]
fn copy_adopt_row(row: &Obj<'_>) -> PyResult<()> {
    let py = row.py();
    let m = groups(py)?;
    mirror_adopt_row(
        &db(py)?,
        row,
        (m.getattr("_unseal")?, m.getattr("_seal")?),
        &m.getattr("InvalidToken")?,
        (
            m.getattr("exclusions")?,
            m.getattr("_union")?,
            m.getattr("set_exclusions")?,
            m.getattr("merge")?,
        ),
    )
}

#[pyfunction]
fn copy_adopt(py: Python<'_>) -> PyResult<usize> {
    let m = groups(py)?;
    let (moved, failed) = scope(&m.call_method0("transaction")?, |_| {
        mirror_adopt(&db(py)?, &m.getattr("_adopt_row")?)
    })?;
    let log = m.getattr("log")?;
    if moved != 0 {
        log.call_method1("info", ("зеркала: перенесено строк %d", moved))?;
    }
    if !failed.is_empty() {
        let reasons = failed
            .iter()
            .map(String::as_str)
            .collect::<BTreeSet<_>>()
            .into_iter()
            .collect::<Vec<_>>()
            .join(", ");
        log.call_method1(
            "warning",
            (
                "зеркала: не перенесено строк %d (%s)",
                failed.len(),
                reasons,
            ),
        )?;
    }
    Ok(moved)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    functions!(
        m,
        copy_name_key,
        copy_find,
        copy_project_counts,
        copy_get,
        copy_members,
        copy_unlocated,
        copy_unseal,
        copy_seal_value,
        copy_saved_state,
        copy_location,
        copy_create_group,
        copy_add,
        copy_exclusion_policy,
        copy_exclusions,
        copy_write_exclusions,
        copy_clashes,
        copy_union,
        copy_merge,
        copy_remove,
        copy_revisions,
        copy_save_revisions,
        copy_pair,
        copy_synced,
        copy_kept,
        copy_held_blobs,
        copy_held_from,
        copy_held,
        copy_snapshot,
        copy_compute,
        copy_commit,
        copy_save,
        copy_seal_pair,
        copy_combine,
        copy_place,
        copy_adopt_row,
        copy_adopt
    )
}
