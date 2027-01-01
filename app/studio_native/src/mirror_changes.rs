//! Ориентация пары зеркал, подготовка записи и сохранение полей при объединении копий.
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Tuple<'py> = Bound<'py, PyTuple>;
use crate::copies::copy_state;
use crate::digests::sha256_hex;
use crate::mirror_transfer::sides;
use crate::mirror_view::mirror_overview;
use crate::mirrors::grown_versions;

#[pyfunction]
pub(super) fn mirror_pair_write<'py>(
    x: i64,
    y: i64,
    blob_x: &Value<'py>,
    blob_y: &Value<'py>,
    when: &Value<'py>,
    only_new: bool,
) -> PyResult<(String, Tuple<'py>)> {
    let (a, b, left, right) = if x < y {
        (x, y, blob_x, blob_y)
    } else {
        (y, x, blob_y, blob_x)
    };
    let update = if only_new {
        let col = if y == b { "state_b" } else { "state_a" };
        format!(
            "state_a=excluded.state_a, state_b=excluded.state_b WHERE mirror_pairs.{col} IS NULL"
        )
    } else {
        "state_a=excluded.state_a, state_b=excluded.state_b, synced=excluded.synced".to_owned()
    };
    Ok((
        format!(
            "INSERT INTO mirror_pairs(a, b, state_a, state_b, synced) SELECT ?,?,?,?,? \
        WHERE (SELECT count(*) FROM mirror_copies WHERE id IN (?, ?)) = 2 \
        ON CONFLICT(a, b) DO UPDATE SET {update}"
        ),
        (a, b, left, right, when, a, b).into_pyobject(when.py())?,
    ))
}

#[pyfunction]
pub(super) fn mirror_pair_view<'py>(
    row: &Value<'py>,
    cid: i64,
    decode: &Value<'py>,
    factory: &Value<'py>,
) -> PyResult<Value<'py>> {
    if row.is_none() {
        let none = row.py().None();
        return factory.call1((&none, &none, &none, &none));
    }
    let (mine, theirs) = sides(row, cid)?;
    let own = decode.call1((mine,))?;
    let peer = decode.call1((&theirs,))?;
    let mark = if theirs.is_none() {
        None
    } else {
        Some(sha256_hex(&theirs)?)
    };
    factory.call1((own, peer, row.get_item("synced")?, mark))
}

#[pyfunction]
pub(super) fn mirror_snapshot_query(x: i64, y: i64) -> (String, (i64, i64, i64, i64)) {
    let (mine, theirs) = if x < y {
        ("state_a", "state_b")
    } else {
        ("state_b", "state_a")
    };
    (
        format!(
            "SELECT p.{mine}, p.{theirs}, \
        (SELECT held FROM mirror_copies WHERE id=?), (SELECT held FROM mirror_copies WHERE id=?) \
        FROM (SELECT 1) LEFT JOIN mirror_pairs p ON p.a=? AND p.b=?"
        ),
        (x, y, x.min(y), x.max(y)),
    )
}

#[pyfunction]
pub(super) fn mirror_seal_states<'py>(
    snap: &Tuple<'py>,
    x: &Dict<'py>,
    y: &Dict<'py>,
    decode: &Value<'py>,
    seal: &Value<'py>,
    limit: usize,
) -> PyResult<Tuple<'py>> {
    let py = x.py();
    let opened = |i: usize| -> PyResult<Dict<'py>> {
        let data = decode.call1((snap.get_item(i)?,))?;
        if data.is_truthy()? {
            Ok(data.cast_into::<PyDict>()?)
        } else {
            Ok(PyDict::new(py))
        }
    };
    let grown = |i: usize, current: &Dict<'py>| -> PyResult<Value<'py>> {
        let data = grown_versions(py, &opened(i + 2)?, &opened(i)?, current, limit)?;
        if data.is_empty() {
            Ok(py.None().into_bound(py))
        } else {
            seal.call1((data,))
        }
    };
    (
        seal.call1((x,))?,
        seal.call1((y,))?,
        grown(0, x)?,
        grown(1, y)?,
    )
        .into_pyobject(py)
}

#[pyfunction]
pub(super) fn merge_copy_writes<'py>(keep: &Value<'py>, drop: &Value<'py>) -> PyResult<List<'py>> {
    let k = keep.get_item("id")?;
    let result = PyList::empty(keep.py());
    result.append((
        "DELETE FROM mirror_copies WHERE id=?",
        (drop.get_item("id")?,),
    ))?;
    if keep.get_item("project")?.is_none() && !drop.get_item("project")?.is_none() {
        result.append((
            "UPDATE mirror_copies SET project=? WHERE id=?",
            (drop.get_item("project")?, &k),
        ))?;
    }
    if keep.get_item("root")?.is_none() && !drop.get_item("root")?.is_none() {
        result.append((
            "UPDATE mirror_copies SET root=?, name_key=?, location=? WHERE id=?",
            (
                drop.get_item("root")?,
                drop.get_item("name_key")?,
                drop.get_item("location")?,
                &k,
            ),
        ))?;
    }
    if keep.get_item("review_after_turn")?.is_truthy()?
        || drop.get_item("review_after_turn")?.is_truthy()?
    {
        result.append((
            "UPDATE mirror_copies SET auto=0, review_after_turn=1 WHERE id=?",
            (&k,),
        ))?;
    } else if drop.get_item("auto")?.is_truthy()? {
        result.append(("UPDATE mirror_copies SET auto=1 WHERE id=?", (&k,)))?;
    }
    Ok(result)
}

#[pyfunction]
pub(super) fn mirror_legacy_pair<'py>(sid: i64, did: i64, row: &Value<'py>) -> PyResult<List<'py>> {
    let out = PyList::empty(row.py());
    let baseline = row.get_item("baseline")?;
    let (a, b, left, right) = if sid <= did {
        (sid, did, None, Some(baseline))
    } else {
        (did, sid, Some(baseline), None)
    };
    out.append((
        "INSERT OR IGNORE INTO mirror_pairs(a, b, state_a, state_b, synced) VALUES(?,?,?,?,?)",
        (a, b, left, right, row.get_item("synced")?),
    ))?;
    out.append((
        "INSERT INTO mirror_legacy(id) VALUES(?)",
        (row.get_item("id")?,),
    ))?;
    Ok(out)
}

#[pyfunction]
pub(super) fn mirror_peers<'py>(rows: &Value<'py>, source: i64) -> PyResult<List<'py>> {
    let peers = PyList::empty(rows.py());
    for row in rows.try_iter()? {
        let row = row?;
        let aid = row.get_item("agent")?;
        if !aid.eq(source)? && !row.get_item("project")?.is_none() {
            peers.append(row)?;
        }
    }
    Ok(peers)
}

#[pyfunction]
pub(super) fn mirror_status(
    row: &Value<'_>,
    place: &Value<'_>,
    inventories: &Dict<'_>,
    path: &Value<'_>,
    choices: &Value<'_>,
) -> PyResult<(String, bool)> {
    let inventory = inventories.call_method1("get", (row.get_item("agent")?, "unknown"))?;
    let status = copy_state(&row.get_item("project")?, place, &inventory, path)?;
    if status == "missing" {
        for choice in choices
            .call1((row, place, inventory.get_item(0)?))?
            .try_iter()?
        {
            if choice?.get_item("match")?.eq("name")? {
                return Ok((status, true));
            }
        }
    }
    Ok((status, false))
}

#[pyfunction]
pub(super) fn mirror_map<'py>(
    rows: &List<'py>,
    inventories: &Dict<'py>,
    locations: &Value<'py>,
    status: &Value<'py>,
    links: &Dict<'py>,
    pairs: &Value<'py>,
    results: &Dict<'py>,
) -> PyResult<Dict<'py>> {
    let py = rows.py();
    let places = PyDict::new(py);
    let states = PyDict::new(py);
    let times = PyDict::new(py);
    for row in rows.iter() {
        places.set_item(row.get_item("id")?, locations.call1((row,))?)?;
    }
    for row in rows.iter() {
        let id = row.get_item("id")?;
        states.set_item(
            &id,
            status.call1((row, places.as_any().get_item(&id)?, inventories))?,
        )?;
    }
    for pair in pairs.try_iter()? {
        let pair = pair?;
        times.set_item((pair.get_item(0)?, pair.get_item(1)?), pair.get_item(2)?)?;
    }
    mirror_overview(rows, &places, &states, links, &times, results)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(mirror_pair_write, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_pair_view, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_snapshot_query, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_seal_states, m)?)?;
    m.add_function(wrap_pyfunction!(merge_copy_writes, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_legacy_pair, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_peers, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_status, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_map, m)?)?;
    Ok(())
}
