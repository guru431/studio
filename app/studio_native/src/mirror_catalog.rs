//! Записи зеркал без тяжёлых полей состояний, привязка папки и автоматические сверки.
use crate::{
    mirror_changes::mirror_map,
    mirror_transfer::{mirror_running, mirror_started, mirror_targets},
    mirror_view::copy_choices,
    project_state::mirror_settings,
    sqlite::{Db, Obj},
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet};
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Devices<'py> = (Option<Obj<'py>>, Option<Obj<'py>>);

pub(super) const COLUMNS: &str =
    "c.id, c.grp, c.agent, c.project, c.root, c.name_key, c.location, c.auto, c.review_after_turn";

#[pyfunction]
pub(super) fn mirror_get_copy<'py>(db: &Obj<'py>, cid: i64, computer: bool) -> PyResult<Obj<'py>> {
    let query = if computer {
        format!(
            "SELECT {COLUMNS}, a.name AS computer FROM mirror_copies c JOIN agents a ON a.id=c.agent WHERE c.id=?"
        )
    } else {
        format!("SELECT {COLUMNS} FROM mirror_copies c WHERE id=?")
    };
    db.one(&query, (cid,))
}

#[pyfunction]
pub(super) fn mirror_find_copy<'py>(
    db: &Obj<'py>,
    aid: i64,
    project: &Obj<'py>,
    location: Option<(Obj<'py>, Obj<'py>)>,
) -> PyResult<Obj<'py>> {
    if let Some((root, key)) = location {
        db.one(
            &format!(
                "SELECT {COLUMNS} FROM mirror_copies c \
            WHERE agent=? AND (root=? AND name_key=? OR project=?) ORDER BY id LIMIT 1"
            ),
            (aid, root, key, project),
        )
    } else {
        db.one(&format!("SELECT {COLUMNS} FROM mirror_copies c WHERE agent=? AND project=? ORDER BY id LIMIT 1"), (aid,project))
    }
}

#[pyfunction]
pub(super) fn mirror_group_members<'py>(db: &Obj<'py>, grp: i64) -> PyResult<Obj<'py>> {
    db.all(&format!("SELECT {COLUMNS}, a.name AS computer FROM mirror_copies c JOIN agents a ON a.id=c.agent \
        WHERE c.grp=? ORDER BY c.id"), (grp,))
}

#[pyfunction]
pub(super) fn mirror_unknown_copies<'py>(
    db: &Obj<'py>,
    aid: i64,
    names: bool,
    projects: bool,
) -> PyResult<Obj<'py>> {
    db.all(
        &format!(
            "SELECT {COLUMNS} FROM mirror_copies c WHERE agent=? AND \
        ((root IS NULL AND ?) OR (root IS NOT NULL AND project IS NULL AND ?)) ORDER BY id"
        ),
        (aid, names, projects),
    )
}

#[pyfunction]
pub(super) fn mirror_project_counts<'py>(db: &Obj<'py>, aid: i64) -> PyResult<Dict<'py>> {
    let counts = PyDict::new(db.py());
    let rows = db.run(
        "SELECT mine.project, (SELECT count(*) - 1 FROM mirror_copies WHERE grp=mine.grp) \
        FROM mirror_copies mine WHERE mine.id IN (SELECT min(id) FROM mirror_copies \
        WHERE agent=? AND project IS NOT NULL GROUP BY project)",
        (aid,),
    )?;
    for row in rows.try_iter()? {
        let row = row?;
        counts.set_item(row.get_item(0)?, row.get_item(1)?)?;
    }
    Ok(counts)
}

#[pyfunction]
pub(super) fn mirror_group_clashes<'py>(
    db: &Obj<'py>,
    first: i64,
    second: i64,
) -> PyResult<List<'py>> {
    let rows = db.run(
        "SELECT a.name FROM agents a WHERE EXISTS (SELECT 1 FROM mirror_copies WHERE grp=? AND agent=a.id) \
         AND EXISTS (SELECT 1 FROM mirror_copies WHERE grp=? AND agent=a.id) ORDER BY a.id", (first,second))?;
    let out = PyList::empty(db.py());
    for row in rows.try_iter()? {
        out.append(row?.get_item(0)?)?;
    }
    Ok(out)
}

#[pyfunction]
pub(super) fn mirror_copy_data<'py>(
    db: &Obj<'py>,
    cid: i64,
    revisions: bool,
    decode: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let sql = if revisions {
        "SELECT file_revisions FROM mirror_copies WHERE id=?"
    } else {
        "SELECT held FROM mirror_copies WHERE id=?"
    };
    let row = db.one(sql, (cid,))?;
    if !row.is_none() {
        let value = decode.call1((row.get_item(0)?,))?;
        if value.is_truthy()? {
            return Ok(value);
        }
    }
    Ok(PyDict::new(db.py()).into_any())
}

#[pyfunction]
pub(super) fn mirror_available_folders<'py>(
    db: &Obj<'py>,
    row: &Obj<'py>,
    name: &Obj<'py>,
    path: &Obj<'py>,
    items: &Dict<'py>,
) -> PyResult<List<'py>> {
    let aid = row.get_item("agent")?;
    let rows = db.run(
        "SELECT project FROM mirror_copies WHERE agent=? AND id<>? \
        UNION SELECT project FROM project_members WHERE agent_id=?",
        (&aid, row.get_item("id")?, &aid),
    )?;
    let reserved = PySet::empty(db.py())?;
    for row in rows.try_iter()? {
        reserved.add(row?.get_item(0)?)?;
    }
    copy_choices(name, path, items, &reserved)
}

#[pyfunction]
pub(super) fn mirror_account_map<'py>(
    db: &Obj<'py>,
    uid: i64,
    inventories: &Dict<'py>,
    locations: &Obj<'py>,
    status: &Obj<'py>,
    links: &Dict<'py>,
    results: &Dict<'py>,
) -> PyResult<Dict<'py>> {
    let rows = db.all(
        &format!("SELECT {COLUMNS}, a.name AS computer FROM mirror_copies c JOIN agents a ON a.id=c.agent \
         JOIN mirror_groups g ON g.id=c.grp WHERE a.user_id=? AND g.user_id=? ORDER BY a.id, c.id"),(uid,uid))?;
    let pairs = db.run(
        "SELECT p.a,p.b,p.synced FROM mirror_pairs p JOIN mirror_copies c ON c.id=p.a \
         JOIN mirror_copies d ON d.id=p.b AND d.grp=c.grp JOIN mirror_groups g ON g.id=c.grp \
         WHERE g.user_id=?",
        (uid,),
    )?;
    mirror_map(
        rows.cast()?,
        inventories,
        locations,
        status,
        links,
        &pairs,
        results,
    )
}

#[pyfunction]
pub(super) fn mirror_catalog_agents<'py>(db: &Obj<'py>, uid: i64) -> PyResult<Obj<'py>> {
    db.all("SELECT id, name, user_id, has_pin FROM agents WHERE user_id=? AND id IN (SELECT agent FROM mirror_copies) \
        ORDER BY id", (uid,))
}

#[pyfunction]
pub(super) fn mirror_device_pair<'py>(
    db: &Obj<'py>,
    source: i64,
    destination: i64,
) -> PyResult<Devices<'py>> {
    let mut origin = None;
    let mut target = None;
    let rows = db.run(
        "SELECT id, name, user_id, has_pin FROM agents WHERE id IN (?,?)",
        (source, destination),
    )?;
    for row in rows.try_iter()? {
        let row = row?;
        let aid = row.get_item("id")?;
        if aid.eq(source)? {
            origin = Some(row.clone());
        }
        if aid.eq(destination)? {
            target = Some(row);
        }
    }
    Ok((origin, target))
}

#[pyfunction]
pub(super) fn mirror_transfer_config<'py>(
    db: &Obj<'py>,
    results: &Dict<'py>,
    cid: &Obj<'py>,
    auto: bool,
    review: Option<bool>,
) -> PyResult<Dict<'py>> {
    if mirror_running(results, cid.extract()?, true)? {
        return Err(PyValueError::new_err("busy"));
    }
    if auto && review == Some(true) {
        return Err(PyValueError::new_err("mode"));
    }
    db.run(
        "UPDATE mirror_copies SET auto=?, review_after_turn=? WHERE id=?",
        (auto, review.unwrap_or(false), cid),
    )?;
    mirror_settings(cid, auto, review)
}

#[pyfunction]
pub(super) fn mirror_reassign<'py>(
    db: &Obj<'py>,
    row: &Obj<'py>,
    project: &Obj<'py>,
    found: &Dict<'py>,
    key: &Obj<'py>,
    place: &Obj<'py>,
) -> PyResult<bool> {
    let cid = row.get_item("id")?;
    let name = key.call1((found.as_any().get_item("name")?,))?;
    let duplicate = db.one(
        "SELECT 1 FROM mirror_copies WHERE agent=? AND id<>? AND (project=? OR (root=? AND name_key=?))",
        (row.get_item("agent")?,&cid,project,found.as_any().get_item("root")?,name))?;
    if !duplicate.is_none() {
        return Ok(false);
    }
    let params = found.copy()?;
    params.set_item("project", project)?;
    place.call((cid,), Some(&params))?;
    Ok(true)
}

#[pyfunction]
pub(super) fn mirror_after_turn<'py>(
    mine: &Obj<'py>,
    rows: &List<'py>,
    transfers: &Dict<'py>,
    results: &Dict<'py>,
    limits: (usize, usize),
    live: bool,
    expired: bool,
) -> PyResult<List<'py>> {
    let (maximum, remembered) = limits;
    let py = mine.py();
    let out = PyList::empty(py);
    let source = mine.get_item("id")?.extract::<i64>()?;
    let extra = obj!(py,"auto"=>true);
    for other in mirror_targets(mine, rows, transfers, maximum, live && !expired)?.iter() {
        let progress = mirror_started(
            results,
            source,
            other.get_item("id")?.extract()?,
            remembered,
            &extra,
        )?;
        if expired || !live {
            let message = if expired {
                "Срок автоматической сверки истёк"
            } else {
                "Сессия исходного хода завершена"
            };
            progress.set_item("state", "failed")?;
            progress.set_item("error", obj!(py,"code"=>"closed","message"=>message))?;
        } else {
            out.append((other, progress))?;
        }
    }
    Ok(out)
}

#[pyfunction]
pub(super) fn mirror_discovery_shared<'py>(db: &Obj<'py>, uid: i64) -> PyResult<Bound<'py, PySet>> {
    let out = PySet::empty(db.py())?;
    let rows = db.run("SELECT m.agent_id, m.project FROM project_members m JOIN agents a ON a.id=m.agent_id WHERE a.user_id=?", (uid,))?;
    for row in rows.try_iter()? {
        let row = row?;
        out.add((row.get_item(0)?, row.get_item(1)?))?;
    }
    Ok(out)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(mirror_get_copy, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_find_copy, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_group_members, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_unknown_copies, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_project_counts, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_group_clashes, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_copy_data, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_available_folders, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_account_map, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_catalog_agents, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_device_pair, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_transfer_config, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_reassign, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_after_turn, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_discovery_shared, m)?)?;
    Ok(())
}
