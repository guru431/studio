//! Папки зеркал, исключения и группировка разрешённых копий.
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};
type Dict<'py> = Bound<'py, PyDict>;
type Value<'py> = Bound<'py, PyAny>;
type List<'py> = Bound<'py, PyList>;

use crate::{
    events::valid_path,
    schema::{at, is, items},
};
use pyo3::types::PySet;
use std::collections::{HashMap, HashSet};

#[pyfunction]
pub fn copy_repositories(repositories: &Value<'_>) -> bool {
    repositories.cast::<PyList>().is_ok_and(|list| {
        list.len() <= 16
            && list.iter().all(|v| {
                v.extract::<&str>().is_ok_and(|s| {
                    s.len() == 64
                        && s.bytes()
                            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
                })
            })
    })
}

#[pyfunction]
pub fn copy_choices<'py>(
    name: &Value<'py>,
    path: &Value<'py>,
    catalog: &Dict<'py>,
    reserved: &Value<'py>,
) -> PyResult<List<'py>> {
    let py = name.py();
    let out = PyList::empty(py);
    let folded = if name.is_truthy()? {
        Some(name.call_method0("casefold")?)
    } else {
        None
    };
    let basename = path.getattr("basename")?;
    for (project, item) in catalog {
        let Some(folder) = at(&item, &["dir"]).filter(|v| v.is_instance_of::<PyString>()) else {
            continue;
        };
        if reserved.contains(&project)? || !(1..=4096).contains(&folder.len()?) {
            continue;
        }
        let actual = basename.call1((&folder,))?;
        if actual.is_truthy()? {
            let same = folded.is_some() && actual.call_method0("casefold")?.eq(&folded)?;
            out.append(
                obj!(py,"project"=>project,"folder"=>folder,"match"=>same.then_some("name")),
            )?;
        }
    }
    Ok(out)
}

#[pyfunction]
pub fn copy_matches(choices: &List<'_>, raw: &Value<'_>) -> PyResult<()> {
    let ids = PySet::empty(choices.py())?;
    for row in items(Some(raw.clone())) {
        if is(&row, &["match"], "repository") {
            if let Some(pid) = at(&row, &["pid"]).filter(|v| v.is_instance_of::<PyString>()) {
                ids.add(pid)?;
            }
        }
    }
    for entry in choices {
        if ids.contains(entry.get_item("project")?)? {
            entry.set_item("match", "repository")?;
        }
    }
    Ok(())
}

type Exclusions = (Vec<String>, Option<Vec<String>>);
#[pyfunction]
pub fn mirror_exclusions(
    paths: Vec<String>,
    patterns: Option<Vec<String>>,
    limit: usize,
) -> PyResult<Exclusions> {
    let clean = |values: Vec<String>, trim: bool| -> PyResult<Vec<String>> {
        let mut seen = HashSet::new();
        let mut out = Vec::new();
        for value in values {
            let path = if trim {
                value.trim_matches('/')
            } else {
                value.as_str()
            };
            if trim && path.is_empty() {
                continue;
            }
            if !valid_path(path, limit) {
                return Err(PyValueError::new_err("path"));
            }
            if seen.insert(path.to_owned()) {
                out.push(path.to_owned());
            }
        }
        Ok(out)
    };
    let paths = clean(paths, true)?;
    if paths.iter().any(|p| {
        p.split('/')
            .next()
            .is_some_and(|s| s.eq_ignore_ascii_case(".git"))
    }) {
        return Err(PyValueError::new_err("git"));
    }
    let patterns = patterns.map(|v| clean(v, false)).transpose()?;
    if patterns.iter().flatten().any(|p| {
        let suffix = p.strip_prefix("**/").unwrap_or(p);
        suffix.is_empty() || suffix.contains("**") || p.contains(['[', ']', ':'])
    }) {
        return Err(PyValueError::new_err("pattern"));
    }
    Ok((paths, patterns))
}

#[pyfunction]
pub fn mirror_peer<'py>(
    row: &Value<'py>,
    online: bool,
    place: &Value<'py>,
    synced: &Value<'py>,
    job: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let out = obj!(row.py(),"id"=>row.get_item("id")?,"destination"=>row.get_item("agent")?,
 "computer"=>row.get_item("computer")?,"online"=>online);
    out.call_method1("update", (place,))?;
    out.set_item("synced", synced)?;
    out.set_item("job", job)?;
    Ok(out)
}

#[pyfunction]
pub fn mirror_overview<'py>(
    rows: &List<'py>,
    places: &Value<'py>,
    states: &Value<'py>,
    online: &Value<'py>,
    times: &Dict<'py>,
    jobs: &Dict<'py>,
) -> PyResult<Dict<'py>> {
    let py = rows.py();
    let out = PyList::empty(py);
    let mut groups = HashMap::<i64, Vec<(i64, Dict<'py>)>>::new();
    let mut entries = Vec::with_capacity(rows.len());
    for row in rows {
        let id = row.get_item("id")?.extract::<i64>()?;
        let group = row.get_item("grp")?.extract::<i64>()?;
        let agent = row.get_item("agent")?;
        let live = online.contains(&agent)?;
        let place = places.get_item(id)?;
        let computer = row.get_item("computer")?;
        let base = obj!(py,"id"=>id,"computer"=>&computer,"online"=>live);
        base.call_method1("update", (&place,))?;
        groups.entry(group).or_default().push((id, base));
        let entry = obj!(py,"id"=>id,"agent"=>agent,"computer"=>computer,"online"=>live,"project"=>row.get_item("project")?);
        entry.call_method1("update", (place,))?;
        let (state, suggested) = states.get_item(id)?.extract::<(Value<'_>, bool)>()?;
        entry.set_item("auto", row.get_item("auto")?.is_truthy()?)?;
        entry.set_item("review", row.get_item("review_after_turn")?.is_truthy()?)?;
        entry.set_item("missing", state.eq("missing")?)?;
        entry.set_item("folder_state", state)?;
        entry.set_item("suggested", suggested)?;
        entries.push((id, group, entry));
    }
    for (id, group, entry) in entries {
        let peers = PyList::empty(py);
        for (other, base) in &groups[&group] {
            if id == *other {
                continue;
            }
            let peer = base.copy()?;
            peer.set_item("synced", times.get_item((id.min(*other), id.max(*other)))?)?;
            peer.set_item("job", jobs.get_item((id, *other))?)?;
            peers.append(peer)?;
        }
        entry.set_item("peers", peers)?;
        out.append(entry)?;
    }
    Ok(obj!(py,"items"=>out))
}
