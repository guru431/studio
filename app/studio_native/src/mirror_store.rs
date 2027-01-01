//! Запись копий и пар в текущей транзакции. Ключ остаётся в обработчиках сервера.
use crate::{
    mirror_catalog::COLUMNS,
    mirror_changes::{
        merge_copy_writes, mirror_legacy_pair, mirror_pair_write, mirror_snapshot_query,
    },
    mirror_transfer::{mirror_relink, mirror_rules},
    mirrors::merge_versions,
    sqlite::{Db, Obj, apply},
};
use pyo3::exceptions::{PyException, PyLookupError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};

type List<'py> = Bound<'py, PyList>;
type Dict<'py> = Bound<'py, PyDict>;
type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);

#[pyfunction]
pub(super) fn mirror_insert_copy<'py>(
    db: &Obj<'py>,
    grp: i64,
    agent: i64,
    project: &Obj<'py>,
    location: Triple<'py>,
    name_key: &Obj<'py>,
    seal: &Obj<'py>,
) -> PyResult<i64> {
    let (root, name, folder) = location;
    let (key, address) = if root.is_none() {
        (None, None)
    } else {
        let key = name_key.call1((&name,))?;
        let addr = seal.call1((obj!(db.py(), "name" => name, "folder" => folder),))?;
        (Some(key), Some(addr))
    };
    db.run("INSERT INTO mirror_copies(grp, agent, project, root, name_key, location) VALUES(?,?,?,?,?,?)",
        (grp, agent, project, root, key, address))?.getattr("lastrowid")?.extract()
}

#[pyfunction]
pub(super) fn mirror_exclusion_policy<'py>(
    db: &Obj<'py>,
    grp: i64,
    unseal: &Obj<'py>,
) -> PyResult<(Obj<'py>, Obj<'py>)> {
    let row = db.one(
        "SELECT exclude, exclude_patterns FROM mirror_groups WHERE id=?",
        (grp,),
    )?;
    if row.is_none() {
        return Err(PyLookupError::new_err(grp));
    }
    let patterns = row.get_item(1)?;
    if !patterns.is_none() {
        let values = unseal.call1((patterns,))?;
        if values.len()? != 2 {
            return Err(PyValueError::new_err("mirror policy"));
        }
        return Ok((values.get_item(0)?, values.get_item(1)?));
    }
    let blob = row.get_item(0)?;
    let paths = if blob.is_none() {
        PyList::empty(db.py()).into_any()
    } else {
        unseal.call1((blob,))?
    };
    Ok((paths, PyList::empty(db.py()).into_any()))
}

#[pyfunction]
pub(super) fn mirror_write_policy<'py>(
    db: &Obj<'py>,
    grp: i64,
    paths: &List<'py>,
    patterns: &List<'py>,
    marker: &Obj<'py>,
    seal: &Obj<'py>,
) -> PyResult<()> {
    // Старый сервер не понимает шаблонов. Нечитаемая метка остановит опасную передачу.
    let (old, new) = if !patterns.is_empty() {
        (
            Some(marker.clone()),
            Some(seal.call1((PyList::new(db.py(), [paths, patterns])?,))?),
        )
    } else if !paths.is_empty() {
        (Some(seal.call1((paths,))?), None)
    } else {
        (None, None)
    };
    db.run(
        "UPDATE mirror_groups SET exclude=?, exclude_patterns=? WHERE id=?",
        (old, new, grp),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn mirror_merge_groups<'py>(
    db: &Obj<'py>,
    into: i64,
    other: i64,
    read: &Obj<'py>,
    write: &Obj<'py>,
    errors: (Obj<'py>, Obj<'py>),
    maximum: usize,
) -> PyResult<()> {
    if into == other {
        return Ok(());
    }
    let (invalid, overflow) = errors;
    let policy = |grp: i64| match read.call1((grp,)) {
        Ok(value) => value.extract(),
        Err(e) if e.is_instance(db.py(), &invalid) => Ok(None),
        Err(e) => Err(e),
    };
    match mirror_rules(policy(into)?, policy(other)?, maximum) {
        Ok(Some((paths, patterns))) => {
            write.call1((into, paths, patterns))?;
        }
        Ok(None) => {}
        Err(e) if e.is_instance_of::<PyValueError>(db.py()) => {
            return Err(PyErr::from_value(overflow.call0()?));
        }
        Err(e) => return Err(e),
    }
    db.run("UPDATE mirror_copies SET grp=? WHERE grp=?", (into, other))?;
    db.run("DELETE FROM mirror_groups WHERE id=?", (other,))?;
    Ok(())
}

#[pyfunction]
pub(super) fn mirror_remove_copy(db: &Obj<'_>, cid: i64, prune: bool) -> PyResult<()> {
    let row = db.one("DELETE FROM mirror_copies WHERE id=? RETURNING grp", (cid,))?;
    if prune && !row.is_none() {
        let grp = row.get_item(0)?;
        db.run("DELETE FROM mirror_groups WHERE id=? AND (SELECT count(*) FROM mirror_copies WHERE grp=?) < 2", (&grp, &grp))?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn mirror_held_blobs<'py>(db: &Obj<'py>, cid: i64) -> PyResult<List<'py>> {
    let rows = db.run(
        "SELECT (SELECT held FROM mirror_copies WHERE id=?) \
         UNION ALL SELECT CASE WHEN a=? THEN state_a ELSE state_b END FROM mirror_pairs WHERE a=? OR b=?",
         (cid, cid, cid, cid))?;
    let result = PyList::empty(db.py());
    for row in rows.try_iter()? {
        result.append(row?.get_item(0)?)?;
    }
    Ok(result)
}

#[pyfunction]
pub(super) fn mirror_commit_pair<'py>(
    db: &Obj<'py>,
    x: i64,
    y: i64,
    snap: &Bound<'py, PyTuple>,
    blobs: (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>),
    synced: &Obj<'py>,
    only_new: bool,
) -> PyResult<Option<bool>> {
    let (sql, args) = mirror_snapshot_query(x, y);
    let current = db.one(&sql, args)?;
    if snap.len() != 4 {
        return Ok(None);
    }
    for (i, expected) in snap.iter().enumerate() {
        if current.get_item(i)?.ne(expected)? {
            return Ok(None);
        }
    }
    let (pair_x, pair_y, held_x, held_y) = blobs;
    let (sql, args) = mirror_pair_write(x, y, &pair_x, &pair_y, synced, only_new)?;
    if db.run(&sql, args)?.getattr("rowcount")?.le(0)? {
        return Ok(Some(false));
    }
    db.batch(
        "UPDATE mirror_copies SET held=? WHERE id=?",
        ((held_x, x), (held_y, y)),
    )?;
    Ok(Some(true))
}

#[pyfunction]
pub(super) fn mirror_combine_copies<'py>(
    db: &Obj<'py>,
    keep: &Obj<'py>,
    drop: &Obj<'py>,
    merge: &Obj<'py>,
    codec: Triple<'py>,
    maximum: usize,
) -> PyResult<()> {
    let (kept_for, decode, seal) = codec;
    let (into, other) = (keep.get_item("grp")?, drop.get_item("grp")?);
    if into.ne(&other)? {
        merge.call1((into, other))?;
    }
    let (k, d) = (
        keep.get_item("id")?.extract::<i64>()?,
        drop.get_item("id")?.extract::<i64>()?,
    );
    let history = |cid: i64| -> PyResult<Dict<'py>> { Ok(kept_for.call1((cid,))?.cast_into()?) };
    let kept = history(k)?;
    merge_versions(db.py(), &kept, &history(d)?, true, maximum)?;
    let absorb = |data: &Dict<'py>, blob: Obj<'py>| -> PyResult<()> {
        let state = decode.call1((blob,))?;
        if state.is_truthy()? {
            merge_versions(db.py(), data, state.cast::<PyDict>()?, false, maximum)?;
        }
        Ok(())
    };
    let store = |cid: i64, data: Dict<'py>| -> PyResult<()> {
        let blob = if data.is_empty() {
            None
        } else {
            Some(seal.call1((data,))?)
        };
        db.run("UPDATE mirror_copies SET held=? WHERE id=?", (blob, cid))?;
        Ok(())
    };
    // Снимок пар до первой записи. Переносим сами шифротексты, прежние версии обеих сторон остаются в истории.
    for row in db
        .all("SELECT * FROM mirror_pairs WHERE a=? OR b=?", (d, d))?
        .try_iter()?
    {
        let row = row?;
        let peer_id = row
            .get_item(if row.get_item("a")?.eq(d)? { "b" } else { "a" })?
            .extract::<i64>()?;
        let current = if peer_id == k {
            db.py().None().into_bound(db.py())
        } else {
            db.one(
                "SELECT * FROM mirror_pairs WHERE a=? AND b=?",
                (k.min(peer_id), k.max(peer_id)),
            )?
        };
        let (own, peer, replacement) = mirror_relink(k, d, &row, &current)?;
        for blob in own.iter() {
            absorb(&kept, blob)?;
        }
        if let Some((cid, blob)) = peer {
            let theirs = history(cid)?;
            absorb(&theirs, blob)?;
            store(cid, theirs)?;
        }
        if let Some((cid, mine, theirs, synced)) = replacement {
            let (sql, args) = mirror_pair_write(k, cid, &mine, &theirs, &synced, false)?;
            db.run(&sql, args)?;
        }
    }
    store(k, kept)?;
    apply(db, merge_copy_writes(keep, drop)?)
}

#[pyfunction]
pub(super) fn mirror_place<'py>(
    db: &Obj<'py>,
    mut cid: i64,
    project: &Obj<'py>,
    location: Triple<'py>,
    name_key: &Obj<'py>,
    seal: &Obj<'py>,
    combine: &Obj<'py>,
) -> PyResult<i64> {
    let select = format!("SELECT {COLUMNS} FROM mirror_copies c WHERE id=?");
    let lookup = format!(
        "SELECT {COLUMNS} FROM mirror_copies c \
        WHERE agent=? AND id<>? AND (project=? OR root=? AND name_key=?) ORDER BY id LIMIT 1"
    );
    let mut row = db.one(&select, (cid,))?;
    if row.is_none() {
        return Err(PyLookupError::new_err(cid));
    }
    let (root, name, folder) = location;
    let key = if root.is_none() {
        None
    } else {
        Some(name_key.call1((&name,))?)
    };
    loop {
        let duplicate = db.one(&lookup, (row.get_item("agent")?, cid, project, &root, &key))?;
        if duplicate.is_none() {
            break;
        }
        let (keep, drop) = if row.get_item("root")?.is_none() {
            (duplicate, row)
        } else {
            (row, duplicate)
        };
        combine.call1((&keep, drop))?;
        cid = keep.get_item("id")?.extract()?;
        row = db.one(&select, (cid,))?;
    }
    if !project.is_none() {
        db.run(
            "UPDATE mirror_copies SET project=? WHERE id=?",
            (project, cid),
        )?;
    }
    if !root.is_none() {
        let address = seal.call1((obj!(db.py(), "name" => name, "folder" => folder),))?;
        db.run(
            "UPDATE mirror_copies SET root=?, name_key=?, location=? WHERE id=?",
            (root, key, address, cid),
        )?;
    }
    Ok(cid)
}

#[pyfunction]
pub(super) fn mirror_adopt_row<'py>(
    db: &Obj<'py>,
    row: &Obj<'py>,
    codec: (Obj<'py>, Obj<'py>),
    invalid: &Obj<'py>,
    policy: (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>),
) -> PyResult<()> {
    let (unseal, seal) = codec;
    let (exclusions, union, write, merge) = policy;
    let aid = row.get_item("source")?;
    let project = row.get_item("project")?;
    let source = db.one(
        "SELECT grp,id FROM mirror_copies WHERE agent=? AND project=? ORDER BY id LIMIT 1",
        (&aid, &project),
    )?;
    let (grp, sid) = if source.is_none() {
        let group = db
            .run(
                "INSERT INTO mirror_groups(user_id) VALUES(?)",
                (row.get_item("user_id")?,),
            )?
            .getattr("lastrowid")?;
        let id = db
            .run(
                "INSERT INTO mirror_copies(grp, agent, project) VALUES(?,?,?)",
                (&group, aid, project),
            )?
            .getattr("lastrowid")?;
        (group, id)
    } else {
        (source.get_item(0)?, source.get_item(1)?)
    };
    let address = row.get_item("location")?;
    let blob = match unseal.call1((&address,)) {
        Ok(data) => {
            let exclude = data.call_method1("pop", ("exclude", db.py().None()))?;
            let blob = seal.call1((data,))?;
            if exclude.is_truthy()? {
                match exclusions
                    .call1((&grp,))
                    .and_then(|current| union.call1((current, exclude)))
                {
                    Ok(joined) => {
                        if joined.is_truthy()? {
                            write.call1((&grp, joined))?;
                        }
                    }
                    Err(e) if e.is_instance(db.py(), invalid) => {}
                    Err(e) => return Err(e),
                }
            }
            blob
        }
        Err(e) if e.is_instance(db.py(), invalid) => address,
        Err(e) => return Err(e),
    };
    let dest = row.get_item("destination")?;
    let root = row.get_item("root")?;
    let key = row.get_item("name_key")?;
    let target = db.one(
        "SELECT id,grp FROM mirror_copies WHERE agent=? AND root=? AND name_key=?",
        (&dest, &root, &key),
    )?;
    let did = if target.is_none() {
        db.run(
            "INSERT INTO mirror_copies(grp, agent, root, name_key, location) VALUES(?,?,?,?,?)",
            (grp, dest, root, key, blob),
        )?
        .getattr("lastrowid")?
    } else {
        merge.call1((grp, target.get_item("grp")?))?;
        target.get_item("id")?
    };
    apply(db, mirror_legacy_pair(sid.extract()?, did.extract()?, row)?)
}

#[pyfunction]
pub(super) fn mirror_adopt(db: &Obj<'_>, adopt: &Obj<'_>) -> PyResult<(usize, Vec<String>)> {
    let mut moved = 0;
    let mut failed = Vec::new();
    let rows = db.all(
        "SELECT m.*, a.user_id FROM project_mirrors m JOIN agents a ON a.id=m.source \
        WHERE m.id NOT IN (SELECT id FROM mirror_legacy) ORDER BY m.id",
        (),
    )?;
    for row in rows.try_iter()? {
        db.run("SAVEPOINT adopt_row", ())?;
        match adopt.call1((row?,)) {
            Ok(_) => moved += 1,
            Err(error) if error.is_instance_of::<PyException>(db.py()) => {
                db.run("ROLLBACK TO adopt_row", ())?;
                failed.push(error.get_type(db.py()).getattr("__name__")?.extract()?);
            }
            Err(error) => return Err(error),
        }
        db.run("RELEASE adopt_row", ())?;
    }
    db.run(
        "DELETE FROM mirror_groups WHERE id NOT IN (SELECT grp FROM mirror_copies)",
        (),
    )?;
    Ok((moved, failed))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(mirror_insert_copy, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_exclusion_policy, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_write_policy, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_merge_groups, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_remove_copy, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_held_blobs, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_commit_pair, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_combine_copies, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_place, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_adopt_row, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_adopt, m)?)?;
    Ok(())
}
