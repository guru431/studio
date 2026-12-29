//! Изменения рабочего места и расчёт плана копий. Владельца и транзакцию проверяет сервер.
use crate::agent_json::{default_json, json_decode, mirror_digest};
use crate::mirror_plan::{mirror_result, mirror_revised};
use crate::tab_state::{tab_close, tab_move, tab_open, workspace_pins};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet, PyString, PyTuple};
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Scope<'py> = Bound<'py, PyTuple>;
type Change<'py> = (String, Scope<'py>);
type Comparison<'py> = (Dict<'py>, Dict<'py>, List<'py>);

#[pyfunction]
pub(super) fn workspace_tabs<'py>(
    table: &str,
    scope: &Scope<'py>,
    row: &Value<'py>,
    op: &str,
    chat: &str,
    index: usize,
    now: &Value<'py>,
) -> PyResult<Option<Change<'py>>> {
    if !matches!(table, "code_tabs" | "code_member_tabs") {
        return Err(PyValueError::new_err("table"));
    }
    let py = scope.py();
    let (tabs, active) = if row.is_none() {
        (PyList::empty(py), py.None().into_bound(py))
    } else {
        (
            json_decode(&row.get_item("tabs")?)?.cast_into::<PyList>()?,
            row.get_item("active")?,
        )
    };
    let filter = " WHERE user_id = ? AND agent_id = ? AND project = ?";
    let mut args = vec![];
    let sql = match op {
        "open" => {
            tab_open(&tabs, chat, index)?;
            args.extend(scope.iter());
            args.extend([
                default_json(&tabs)?,
                PyString::new(py, chat).into_any(),
                now.clone(),
            ]);
            format!(
                "INSERT INTO {table}(user_id, agent_id, project, tabs, active, touched) VALUES (?, ?, ?, ?, ?, ?) \
                ON CONFLICT DO UPDATE SET tabs = excluded.tabs, active = excluded.active, touched = excluded.touched"
            )
        }
        "move" => {
            if !tab_move(&tabs, chat, index)? {
                return Ok(None);
            }
            args.push(default_json(&tabs)?);
            args.extend(scope.iter());
            format!("UPDATE {table} SET tabs = ?{filter}")
        }
        "close" => {
            let (changed, active) = tab_close(&tabs, chat, &active)?;
            if !changed {
                return Ok(None);
            }
            if tabs.is_empty() {
                return Ok(Some((
                    format!("DELETE FROM {table}{filter}"),
                    scope.clone(),
                )));
            }
            args.push(default_json(&tabs)?);
            args.push(active.unwrap_or_else(|| py.None().into_bound(py)));
            args.extend(scope.iter());
            format!("UPDATE {table} SET tabs = ?, active = ?{filter}")
        }
        _ => return Err(PyValueError::new_err("op")),
    };
    Ok(Some((sql, PyTuple::new(py, args)?)))
}

#[pyfunction]
pub(super) fn workspace_pin_data<'py>(
    row: &Value<'py>,
    aid: i64,
    pid: &str,
    pinned: bool,
    limit: usize,
) -> PyResult<Value<'py>> {
    let projects = if row.is_none() {
        PyList::empty(row.py())
    } else {
        json_decode(&row.get_item(0)?)?.cast_into::<PyList>()?
    };
    let pins = workspace_pins(&projects, aid, pid, pinned, limit)?;
    default_json(&pins)
}

#[pyfunction]
pub(super) fn workspace_stale<'py>(
    rows: &Value<'py>,
    uid: &Value<'py>,
) -> PyResult<Vec<Change<'py>>> {
    let mut result = vec![];
    for row in rows.try_iter()? {
        let row = row?;
        let table = if row.get_item(0)?.is_truthy()? {
            "code_member_tabs"
        } else {
            "code_tabs"
        };
        result.push((
            format!("DELETE FROM {table} WHERE user_id = ? AND rowid = ?"),
            (uid, row.get_item(1)?).into_pyobject(uid.py())?,
        ));
    }
    Ok(result)
}

#[pyfunction]
pub(super) fn mirror_candidates<'py>(
    copies: &Value<'py>,
    own: &Value<'py>,
    agents: &Value<'py>,
) -> PyResult<List<'py>> {
    let grouped = PySet::empty(own.py())?;
    for row in copies.try_iter()? {
        let row = row?;
        if row.get_item("grp")?.eq(own)? {
            grouped.add(row.get_item("agent")?)?;
        }
    }
    let out = PyList::empty(own.py());
    for agent in agents.try_iter()? {
        let agent = agent?;
        if !grouped.contains(agent.get_item("id")?)? {
            out.append(agent)?;
        }
    }
    Ok(out)
}

#[pyfunction]
pub(super) fn mirror_source_info<'py>(source: &Dict<'py>) -> PyResult<(Value<'py>, Value<'py>)> {
    let bad = || PyValueError::new_err("project");
    let name = source.get_item("name")?.ok_or_else(bad)?;
    let repos = source.get_item("repositories")?.ok_or_else(bad)?;
    if !name.is_instance_of::<PyString>()
        || !(1..=120).contains(&name.len()?)
        || !crate::mirror_view::copy_repositories(&repos)
    {
        return Err(bad());
    }
    Ok((name, repos))
}

#[pyfunction]
pub(super) fn mirror_policy<'py>(
    exclude: &Value<'py>,
    patterns: &Value<'py>,
    limit: usize,
) -> PyResult<Dict<'py>> {
    if patterns.len()? > limit {
        return Err(PyValueError::new_err(
            "после объединения слишком много шаблонов исключений",
        ));
    }
    let args = PyDict::new(patterns.py());
    if exclude.is_truthy()? {
        args.set_item("exclude", exclude)?;
    }
    if patterns.is_truthy()? {
        args.set_item("patterns", patterns)?;
    }
    Ok(args)
}

#[pyfunction]
pub(super) fn mirror_member<'py>(
    members: &Value<'py>,
    aid: &Value<'py>,
) -> PyResult<Option<Value<'py>>> {
    for row in members.try_iter()? {
        let row = row?;
        if row.get_item("agent")?.eq(aid)? {
            return Ok(Some(row));
        }
    }
    Ok(None)
}

#[pyfunction]
pub(super) fn mirror_compare<'py>(
    scope: &Scope<'py>,
    entries: &Dict<'py>,
    current: Option<Dict<'py>>,
    pair: &Value<'py>,
    windows: bool,
    held: Option<Dict<'py>>,
    history: (Option<Dict<'py>>, Dict<'py>, Dict<'py>),
) -> PyResult<Comparison<'py>> {
    let py = scope.py();
    let (revisions, known, reasons) = history;
    let revised = mirror_revised(current.as_ref(), revisions.as_ref(), &known)?;
    let baseline = pair.getattr("state_y")?;
    let empty = PyDict::new(py);
    let previous = if baseline.is_none() {
        &empty
    } else {
        baseline.cast::<PyDict>()?
    };
    let plan = crate::mirrors::mirror_plan(
        py,
        entries,
        current.as_ref().unwrap_or(&empty),
        previous,
        windows,
        held.as_ref().unwrap_or(&empty),
        &revised,
    )?;
    let updates = plan.0.clone();
    let remove = PyList::new(py, plan.1)?;
    // Отметка защищает от подмены состояния между предпросмотром и применением.
    let marker = if !baseline.is_none() && (!updates.is_empty() || !remove.is_empty()) {
        Some(pair.getattr("mark")?)
    } else {
        None
    };
    let key = PyList::new(py, scope.iter())?;
    key.append(pair.getattr("synced")?)?;
    key.append(marker)?;
    key.append(entries)?;
    key.append(&current)?;
    key.append(revisions)?;
    let token = PyString::new(py, &mirror_digest(&key)?);
    let value = current.into_pyobject(py)?;
    let result = mirror_result(
        &token,
        &value,
        &scope.as_any().get_item(-1)?,
        (plan.0, remove.clone(), plan.2, plan.3, plan.4),
        &reasons,
    )?;
    Ok((result, updates, remove))
}

#[pyfunction]
pub(super) fn mirror_pair_ok(mine: &Value<'_>, other: &Value<'_>) -> PyResult<bool> {
    Ok(!mine.is_none()
        && !other.is_none()
        && other.get_item("grp")?.eq(mine.get_item("grp")?)?
        && !other.get_item("id")?.eq(mine.get_item("id")?)?)
}

#[pyfunction]
pub(super) fn mirror_settings<'py>(
    cid: &Value<'py>,
    auto: bool,
    review: Option<bool>,
) -> PyResult<Dict<'py>> {
    let result = obj!(cid.py(),"id"=>cid,"auto"=>auto);
    if let Some(review) = review {
        result.set_item("review", review)?;
    }
    Ok(result)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(workspace_tabs, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_pin_data, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_stale, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_candidates, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_source_info, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_policy, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_member, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_compare, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_pair_ok, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_settings, m)?)?;
    Ok(())
}
