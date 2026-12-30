//! Слияние состояний пар, запуск передачи зеркала и режим после хода.
use crate::{
    copies::copy_candidates,
    mirror_plan::{mirror_confirmed, mirror_union},
    mirrors::{next_baseline, source_state},
    schema::{at, is, string},
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyList, PyString};
use std::collections::HashSet;

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Rules<'py> = (List<'py>, List<'py>);
type Relink<'py> = (
    List<'py>,
    Option<(i64, Value<'py>)>,
    Option<(i64, Value<'py>, Value<'py>, Value<'py>)>,
);

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(mirror_rules, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_relink, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_listing, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_probe, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_states, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_auto_action, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_started, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_running, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_targets, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_same_address, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_destination, m)?)?;
    Ok(())
}

#[pyfunction]
pub(super) fn mirror_rules<'py>(
    left: Option<Rules<'py>>,
    right: Option<Rules<'py>>,
    maximum: usize,
) -> PyResult<Option<Rules<'py>>> {
    let Some(left) = left else {
        return Ok(right);
    };
    let Some(right) = right else {
        return Ok(None);
    };
    Ok(Some((
        mirror_union(&left.0, &right.0, maximum)?,
        mirror_union(&left.1, &right.1, maximum)?,
    )))
}

pub(super) fn sides<'py>(pair: &Value<'py>, cid: i64) -> PyResult<(Value<'py>, Value<'py>)> {
    let a = pair.get_item("state_a")?;
    let b = pair.get_item("state_b")?;
    Ok(if pair.get_item("a")?.eq(cid)? {
        (a, b)
    } else {
        (b, a)
    })
}

// Передаются только ссылки на шифротекст. Состояния вытесненной пары остаются в истории обеих сторон.
#[pyfunction]
pub(super) fn mirror_relink<'py>(
    keep: i64,
    drop: i64,
    row: &Value<'py>,
    current: &Value<'py>,
) -> PyResult<Relink<'py>> {
    let other = row
        .get_item(if row.get_item("a")?.eq(drop)? {
            "b"
        } else {
            "a"
        })?
        .extract::<i64>()?;
    let (mine, theirs) = sides(row, drop)?;
    let held = PyList::new(row.py(), [&mine])?;
    if other == keep {
        held.append(theirs)?;
        return Ok((held, None, None));
    }
    let synced = row.get_item("synced")?;
    if current.is_none() {
        return Ok((held, None, Some((other, mine, theirs, synced))));
    }
    let existing = current.get_item("synced")?;
    if !synced.is_none() && (existing.is_none() || synced.gt(existing)?) {
        let (own, peer) = sides(current, keep)?;
        held.append(own)?;
        return Ok((
            held,
            Some((other, peer)),
            Some((other, mine, theirs, synced)),
        ));
    }
    Ok((held, Some((other, theirs)), None))
}

#[pyfunction]
pub(super) fn mirror_listing<'py>(
    mine: &Value<'py>,
    items: &List<'py>,
    policy: Option<Rules<'py>>,
    pending: bool,
) -> PyResult<Dict<'py>> {
    let py = mine.py();
    if mine.is_none() {
        return Ok(
            obj!(py,"copy"=>py.None(),"items"=>PyList::empty(py),"exclude"=>PyList::empty(py),"pending"=>pending),
        );
    }
    let result = obj!(py,"copy"=>mine.get_item("id")?,"pending"=>mine.get_item("root")?.is_none(),
                    "auto"=>mine.get_item("auto")?.is_truthy()?,"items"=>items);
    if mine.get_item("review_after_turn")?.is_truthy()? {
        result.set_item("review", true)?;
    }
    if let Some((paths, patterns)) = policy {
        result.set_item("exclude", paths)?;
        if !patterns.is_empty() {
            result.set_item("patterns", patterns)?;
        }
    } else {
        result.set_item("exclude", PyList::empty(py))?;
        result.set_item("exclude_reenter", true)?;
    }
    Ok(result)
}

#[pyfunction]
pub(super) fn mirror_probe<'py>(
    agent: &Value<'py>,
    status: &Value<'py>,
    data: &Value<'py>,
    groups: (Dict<'py>, Dict<'py>, Dict<'py>),
    shared: &Value<'py>,
    own: &Value<'py>,
    name_key: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let py = agent.py();
    let aid = agent.get_item("id")?.extract::<i64>()?;
    let result = obj!(py,"id"=>aid,"computer"=>agent.get_item("name")?);
    if data.is_none() {
        let reason = at(status, &["code"])
            .and_then(string)
            .or_else(|| string(status.clone()));
        let stage = match reason.as_deref() {
            Some("closed" | "pin_needed" | "pin_locked") => "locked",
            Some("offline") => "offline",
            Some("unsupported") if status.eq("unsupported")? => "unsupported",
            _ => "error",
        };
        result.set_item("items", PyList::empty(py))?;
        result.set_item("state", stage)?;
    } else {
        result.set_item(
            "items",
            copy_candidates(data, aid, groups, shared, own, name_key)?,
        )?;
        result.set_item("state", "ready")?;
        result.set_item(
            "complete",
            at(data, &["complete"]).is_some_and(|x| x.is(PyBool::new(py, true))),
        )?;
    }
    Ok(result)
}

fn or_empty<'py>(obj: Value<'py>) -> PyResult<Dict<'py>> {
    if obj.is_none() {
        Ok(PyDict::new(obj.py()))
    } else {
        Ok(obj.cast_into()?)
    }
}

#[pyfunction]
pub(super) fn mirror_states<'py>(
    comparison: &Value<'py>,
    updates: &Dict<'py>,
    remove: &List<'py>,
    reported: &Value<'py>,
) -> PyResult<(Dict<'py>, Dict<'py>, Dict<'py>)> {
    let py = comparison.py();
    let pair = comparison.getattr("pair")?;
    let state_y = next_baseline(
        py,
        comparison.getattr("entries")?.cast()?,
        &or_empty(comparison.getattr("current")?)?,
        &or_empty(pair.getattr("state_y")?)?,
        updates,
        remove.extract()?,
    )?;
    let revisions = comparison
        .getattr("revisions")?
        .extract::<Option<Dict<'py>>>()?;
    let (pending, confirmed) = mirror_confirmed(
        comparison.getattr("result")?.get_item("changes")?.cast()?,
        updates,
        remove,
        &state_y,
        revisions.as_ref(),
        reported,
    )?;
    let state_x = source_state(
        py,
        comparison.getattr("raw")?.cast()?,
        &or_empty(pair.getattr("state_x")?)?,
        &pending,
    )?;
    Ok((state_x, state_y, confirmed))
}

#[pyfunction]
pub(super) fn mirror_auto_action(
    mine: &Value<'_>,
    source: &Value<'_>,
    comparison: &Value<'_>,
) -> PyResult<&'static str> {
    if source.is_none()
        || !(source.get_item("auto")?.is_truthy()?
            || source.get_item("review_after_turn")?.is_truthy()?)
    {
        return Ok("done");
    }
    let plan = comparison.getattr("result")?;
    let review = mine.get_item("review_after_turn")?.is_truthy()?
        || source.get_item("review_after_turn")?.is_truthy()?;
    let exists = plan.get_item("exists")?.is_truthy()?;
    Ok(
        if review
            && exists
            && !comparison.getattr("updates")?.is_truthy()?
            && !comparison.getattr("remove")?.is_truthy()?
        {
            "reviewed"
        } else if review
            || !exists
            || plan.get_item("conflicts")?.is_truthy()?
            || plan.get_item("deletions")?.is_truthy()?
        {
            "differs"
        } else {
            "sync"
        },
    )
}

#[pyfunction]
pub(super) fn mirror_started<'py>(
    results: &Dict<'py>,
    source: i64,
    target: i64,
    maximum: usize,
    extra: &Dict<'py>,
) -> PyResult<Dict<'py>> {
    let progress = obj!(results.py(),"state"=>"running");
    progress.update(extra.as_mapping())?;
    if results.len() >= maximum {
        let oldest = results.iter().find(|(_, v)| !is(v, &["state"], "running"));
        if let Some((key, _)) = oldest {
            results.del_item(key)?;
        }
    }
    results.set_item((source, target), &progress)?;
    Ok(progress)
}

#[pyfunction]
pub(super) fn mirror_running(results: &Dict<'_>, cid: i64, outgoing: bool) -> PyResult<bool> {
    for (key, job) in results {
        let (a, b) = key.extract::<(i64, i64)>()?;
        if (a == cid || !outgoing && b == cid) && is(&job, &["state"], "running") {
            return Ok(true);
        }
    }
    Ok(false)
}

#[pyfunction]
pub(super) fn mirror_targets<'py>(
    mine: &Value<'py>,
    rows: &List<'py>,
    transfers: &Dict<'py>,
    limit: usize,
    running: bool,
) -> PyResult<List<'py>> {
    let targets = PyList::empty(mine.py());
    let mut occupied = HashSet::new();
    for (agent, _) in transfers {
        occupied.insert(agent.extract::<i64>()?);
    }
    let id = mine.get_item("id")?;
    for row in rows {
        if occupied.len() >= limit {
            break;
        }
        let destination = row.get_item("agent")?.extract::<i64>()?;
        if row.get_item("id")?.eq(&id)? || occupied.contains(&destination) {
            continue;
        }
        targets.append(row)?;
        if running {
            occupied.insert(destination);
        }
    }
    Ok(targets)
}

#[pyfunction]
pub(super) fn mirror_same_address(row: &Value<'_>, latest: &Value<'_>) -> PyResult<bool> {
    if latest.is_none() {
        return Ok(false);
    }
    for key in ["grp", "project", "root", "name_key", "location"] {
        if !row.get_item(key)?.eq(latest.get_item(key)?)? {
            return Ok(false);
        }
    }
    Ok(true)
}

#[pyfunction]
pub(super) fn mirror_destination<'py>(
    target: &Value<'py>,
    metadata: bool,
) -> PyResult<(Value<'py>, bool)> {
    let invalid = || PyValueError::new_err("folder");
    let folder = at(target, &["folder"])
        .filter(|s| s.is_instance_of::<PyString>())
        .ok_or_else(invalid)?;
    if !(1..=4096).contains(&folder.len()?) {
        return Err(invalid());
    }
    let exists = if metadata {
        at(target, &["exists"]).is_some_and(|v| v.is(PyBool::new(target.py(), true)))
    } else {
        at(target, &["entries"]).is_some_and(|v| !v.is_none())
    };
    Ok((folder, exists))
}
