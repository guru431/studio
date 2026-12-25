//! Счётчики диалога и статистика по дням в часовом поясе учётки.
use crate::schema::{at, items};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyInt, PyList};
use std::cmp::Reverse;
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;

fn total<'py>(out: &Dict<'py>, key: &str, n: Option<Value<'py>>) -> PyResult<()> {
    if let Some(value) = n.filter(|v| v.is_instance_of::<PyInt>()) {
        let old = out
            .get_item(key)?
            .filter(|v| !v.is_none())
            .unwrap_or(0i32.into_pyobject(out.py())?.into_any());
        out.set_item(key, old.add(value)?)?;
    }
    Ok(())
}

#[pyfunction]
pub fn chat_stats<'py>(
    rows: &Value<'py>,
    projects: &Dict<'py>,
    by: &str,
    zone: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let py = rows.py();
    let datetime = py.import("datetime")?.getattr("datetime")?;
    let loads = py.import("json")?.getattr("loads")?;
    let groups = PyDict::new(py);
    let mut ordered = Vec::new();
    for row in rows.try_iter()? {
        let row = row?;
        let day = datetime
            .call_method1("fromtimestamp", (row.get_item("created")?, zone))?
            .call_method0("date")?
            .call_method0("isoformat")?
            .extract::<String>()?;
        let (key, label) = if by == "project" {
            let id = row.get_item("project_id")?;
            if let Some(name) = projects.get_item(&id)? {
                (id, name.extract::<String>()?)
            } else {
                (pyo3::types::PyString::new(py, "").into_any(), String::new())
            }
        } else {
            let model = row
                .get_item("model")?
                .extract::<Option<String>>()?
                .unwrap_or_default();
            (pyo3::types::PyString::new(py, &model).into_any(), model)
        };
        let group = match groups.get_item((&day, &key))? {
            Some(group) => group.cast_into::<PyDict>()?,
            None => {
                let g = obj!(py, "date" => &day, "answers" => 0, "in" => py.None(),
                    "out" => py.None(), "gen_ms" => py.None());
                g.set_item(by, &label)?;
                groups.set_item((&day, key), &g)?;
                ordered.push((Reverse(day), label, g.clone()));
                g
            }
        };
        let raw = row.get_item("usage")?;
        if raw.is_truthy()? {
            let usage = loads.call1((raw,))?;
            for key in ["in", "out"] {
                total(&group, key, at(&usage, &[key]))?;
            }
        }
        total(&group, "gen_ms", Some(row.get_item("gen_ms")?))?;
        group.set_item("answers", group.as_any().get_item("answers")?.add(1)?)?;
    }
    ordered.sort_by(|a, b| (&a.0, &a.1).cmp(&(&b.0, &b.1)));
    Ok(obj!(py, "days" => PyList::new(py, ordered.into_iter().map(|(_, _, group)|group))?))
}

#[pyfunction]
pub fn prior_dialog<'py>(
    messages: &Value<'py>,
    attachments: &Value<'py>,
    fields: &Dict<'py>,
    running: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let py = messages.py();
    let json = py.import("json")?;
    let usage = PyDict::new(py);
    let sources = PyDict::new(py);
    let names = PyDict::new(py);
    let scans = PyList::empty(py);
    let mut count = 0usize;
    let mut tokens: Option<Value<'py>> = None;
    for row in messages.try_iter()? {
        let row = row?;
        count += usize::from(!row.get_item("unchosen")?.is_truthy()?);
        if !row.get_item("role")?.eq("assistant")? {
            continue;
        }
        let raw = row.get_item("usage")?;
        if raw.is_truthy()? && !row.get_item("status")?.eq("streaming")? {
            let values = json.call_method1("loads", (raw,))?;
            for k in ["in", "out", "cached"] {
                total(&usage, k, at(&values, &[k]))?;
            }
            let amount = |k: &str| at(&values, &[k]).filter(|v| v.is_instance_of::<PyInt>());
            if let (Some(a), Some(b)) = (amount("in"), amount("out")) {
                let n = a.add(b)?;
                tokens = Some(if let Some(prev) = tokens {
                    prev.add(n)?
                } else {
                    n
                });
            }
        }
        let raw = row.get_item("tools")?;
        if !raw.is_truthy()? {
            continue;
        }
        for step in items(Some(json.call_method1("loads", (raw,))?)) {
            if ["error", "refused", "waiting"]
                .iter()
                .any(|key| at(&step, &[key]).is_some_and(|v| v.is_truthy().unwrap_or(false)))
            {
                continue;
            }
            let Some(kind) = at(&step, &["kind"]) else {
                continue;
            };
            let Some(keys) = fields.get_item(&kind)? else {
                continue;
            };
            if !keys.is_truthy()? {
                continue;
            }
            let item = obj!(py, "kind" => kind);
            for k in keys.try_iter()? {
                let k = k?;
                if step.contains(&k)? {
                    item.set_item(&k, step.get_item(&k)?)?;
                }
            }
            sources.set_item(json.call_method1("dumps", (&item,))?, item)?;
        }
    }
    for attachment in attachments.try_iter()? {
        let a = attachment?;
        names.set_item(a.get_item("name")?, py.None())?;
        if running.contains(a.get_item("state")?)? {
            scans.append(a.get_item("id")?)?;
        }
    }
    Ok(
        obj!(py, "count" => count, "usage" => usage, "tokens" => tokens,
            "sources" => sources.values(), "names" => names.keys(), "scans" => scans),
    )
}
