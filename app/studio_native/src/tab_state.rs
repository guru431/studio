//! Порядок вкладок, рабочее место и время хранения квитанций хода.
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

type Dict<'py> = Bound<'py, PyDict>;
type Value<'py> = Bound<'py, PyAny>;
type List<'py> = Bound<'py, PyList>;

#[pyfunction]
pub fn workspace_doc<'py>(
    place: &Value<'py>,
    rows: &Value<'py>,
    allowed: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let py = place.py();
    let loads = py.import("json")?.getattr("loads")?;
    let pins = PyList::empty(py);
    let projects = PyList::empty(py);
    let doc = obj!(py, "panel"=>py.None(),"place"=>py.None(),"projects"=>&projects);
    if place.is_truthy()? {
        for item in loads
            .call1((place.get_item("pinned_projects")?,))?
            .try_iter()?
        {
            let item = item?;
            if allowed
                .call1((item.get_item("aid")?, item.get_item("pid")?))?
                .is_truthy()?
            {
                pins.append(item)?;
            }
        }
        let panel = place.get_item("panel_id")?;
        if allowed.call1((&panel,))?.is_truthy()? {
            doc.set_item("panel", panel)?;
        }
        let aid = place.get_item("agent_id")?;
        let pid = place.get_item("project")?;
        if allowed.call1((&aid, &pid))?.is_truthy()? {
            doc.set_item(
                "place",
                obj!(py,"aid"=>aid,"pid"=>pid,"view"=>place.get_item("view")?),
            )?;
        }
    }
    for row in rows.try_iter()? {
        let row = row?;
        let aid = row.get_item("agent_id")?;
        let pid = row.get_item("project")?;
        if allowed.call1((&aid, &pid))?.is_truthy()? {
            projects.append(obj!(py,"aid"=>aid,"pid"=>pid,"tabs"=>loads.call1((row.get_item("tabs")?,))?,"active"=>row.get_item("active")?))?;
        }
    }
    if !pins.is_empty() {
        doc.set_item("pins", pins)?;
    }
    Ok(doc)
}

#[pyfunction]
pub fn workspace_pins<'py>(
    projects: &List<'py>,
    aid: i64,
    pid: &str,
    pinned: bool,
    maximum: usize,
) -> PyResult<List<'py>> {
    let py = projects.py();
    let project = obj!(py,"aid"=>aid,"pid"=>pid);
    let pins = PyList::empty(py);
    if pinned && maximum > 0 {
        pins.append(&project)?;
    }
    for item in projects {
        if pins.len() >= maximum {
            break;
        }
        if !item.eq(&project)? {
            pins.append(item)?;
        }
    }
    Ok(pins)
}

#[pyfunction]
pub fn tab_open(tabs: &List<'_>, chat: &str, limit: usize) -> PyResult<()> {
    if !tabs.contains(chat)? {
        tabs.append(chat)?;
        if tabs.len() > limit {
            tabs.del_slice(0, tabs.len() - limit)?;
        }
    }
    Ok(())
}

#[pyfunction]
pub fn tab_close<'py>(
    tabs: &List<'py>,
    chat: &str,
    active: &Value<'py>,
) -> PyResult<(bool, Option<Value<'py>>)> {
    for (i, item) in tabs.iter().enumerate() {
        if item.eq(chat)? {
            tabs.del_item(i)?;
            let next = if tabs.is_empty() {
                None
            } else if active.eq(chat)? {
                Some(tabs.get_item(i.min(tabs.len() - 1))?)
            } else {
                Some(active.clone())
            };
            return Ok((true, next));
        }
    }
    Ok((false, Some(active.clone())))
}

#[pyfunction]
pub fn tab_move(tabs: &List<'_>, chat: &str, index: usize) -> PyResult<bool> {
    for (i, item) in tabs.iter().enumerate() {
        if item.eq(chat)? {
            tabs.del_item(i)?;
            tabs.insert(index.min(tabs.len()), chat)?;
            return Ok(true);
        }
    }
    Ok(false)
}

#[pyfunction]
pub fn expire_receipts(
    receipts: &Dict<'_>,
    now: f64,
    seconds: f64,
    maximum: usize,
) -> PyResult<()> {
    // Запущенные ходы защищены от вытеснения. Среди завершённых важен порядок вставки.
    let mut expired = Vec::new();
    let mut done = Vec::new();
    for (key, held) in receipts {
        if held.getattr("task")?.call_method0("done")?.is_truthy()? {
            if now - held.getattr("at")?.extract::<f64>()? > seconds {
                expired.push(key);
            } else {
                done.push(key);
            }
        }
    }
    for key in expired {
        receipts.del_item(key)?;
    }
    for key in done
        .into_iter()
        .take(receipts.len().saturating_sub(maximum))
    {
        receipts.del_item(key)?;
    }
    Ok(())
}
