//! Правки моделей, сопоставление подключений и сохранение разделов прежних выпусков.
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;

use crate::agent_json::default_json;
use crate::section_links::model_local;
use pyo3::exceptions::PyValueError;
use std::collections::{BTreeMap, BTreeSet};

#[pyfunction]
pub(super) fn connection_key_change(
    conn: &Value<'_>,
    row: &Value<'_>,
    address: &Value<'_>,
) -> PyResult<Option<&'static str>> {
    if row.is_none() || !row.get_item("user_id")?.eq(conn.getattr("owner_id")?)? {
        return Ok(Some("deleted"));
    }
    if !row.get_item("kind")?.eq(conn.getattr("kind")?)? {
        return Ok(Some("changed"));
    }
    for key in ["cleaner", "s06", "via_cleaner"] {
        if row.get_item(key)?.is_truthy()? != conn.getattr(key)?.is_truthy()? {
            return Ok(Some("changed"));
        }
    }
    let old = address.call1((row.get_item("base_url")?,))?;
    Ok((!old.eq(address.call1((conn.getattr("base_url")?,))?)?).then_some("changed"))
}

#[pyfunction]
pub(super) fn connection_reachable(
    reachable: bool,
    chosen: &Value<'_>,
    sections: &Value<'_>,
    kept: bool,
    server_only: &Value<'_>,
) -> PyResult<bool> {
    if !reachable {
        for section in chosen.try_iter()? {
            let s = section?;
            if server_only.contains(&s)? && (!kept || !sections.contains(&s)?) {
                return Ok(false);
            }
        }
    }
    Ok(true)
}

#[pyfunction]
pub(super) fn linked_sections<'py>(
    rows: &Value<'py>,
    sections: &Value<'py>,
) -> PyResult<List<'py>> {
    let linked = pyo3::types::PySet::empty(rows.py())?;
    for row in rows.try_iter()? {
        linked.add(row?.get_item("section")?)?;
    }
    let selected = PyList::empty(rows.py());
    for s in sections.try_iter()? {
        let s = s?;
        if linked.contains(&s)? {
            selected.append(s)?;
        }
    }
    Ok(selected)
}

#[pyfunction]
pub(super) fn adopt_links<'py>(
    uid: i64,
    section: &str,
    connections: &Value<'py>,
    rows: &Value<'py>,
    kinds: &Value<'py>,
) -> PyResult<List<'py>> {
    let by_id = PyDict::new(rows.py());
    for c in connections.try_iter()? {
        let c = c?;
        by_id.set_item(c.getattr("id")?, c)?;
    }
    let result = PyList::empty(rows.py());
    for row in rows.try_iter()? {
        let row = row?;
        let id = row.get_item("connection_id")?;
        if let Some(conn) = by_id.get_item(&id)? {
            if conn.getattr("proxied")?.is_truthy()?
                && kinds.get_item(conn.getattr("kind")?)?.contains(section)?
            {
                result.append(("INSERT OR IGNORE INTO section_links(user_id, section, connection_id, models, created) \
                    VALUES (?, ?, ?, ?, ?)",(uid,section,id,row.get_item("models")?,row.get_item("created")?)))?;
            }
        }
    }
    Ok(result)
}

#[pyfunction]
pub(super) fn legacy_links<'py>(rows: &Value<'py>, legacy: &Value<'py>) -> PyResult<List<'py>> {
    let mut groups = BTreeMap::<i64, BTreeSet<String>>::new();
    for row in rows.try_iter()? {
        let row = row?;
        let linked = groups.entry(row.get_item(0)?.extract()?).or_default();
        let name = row.get_item(1)?;
        if legacy.contains(&name)? {
            linked.insert(name.extract()?);
        }
    }
    let out = PyList::empty(rows.py());
    for (cid, names) in groups {
        out.append((default_json(PyList::new(rows.py(), names)?.as_any())?, cid))?;
    }
    Ok(out)
}

#[pyfunction]
pub(super) fn edit_model<'py>(
    conn: &Value<'py>,
    section: &str,
    model: &Value<'py>,
    fields: Option<&Dict<'py>>,
    limit: usize,
    admin: bool,
    external: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let py = conn.py();
    let all = conn.getattr("model_options")?.cast::<PyDict>()?.copy()?;
    let entries = match all.get_item(section)? {
        Some(v) => v.cast::<PyDict>()?.copy()?,
        None => PyDict::new(py),
    };
    let prior = entries
        .get_item(model)?
        .map(|v| v.cast_into::<PyDict>())
        .transpose()?
        .unwrap_or_else(|| PyDict::new(py));
    let empty = PyDict::new(py);
    let next = fields.unwrap_or(&empty);
    if let Some(route) = next.get_item("route")? {
        if route.is_truthy()?
            && (section != "speech"
                || !conn.getattr("kind")?.eq("srvllm")?
                || !route.extract::<&str>()?.starts_with("/speech/"))
        {
            return Err(PyValueError::new_err(
                "путь озвучки должен начинаться с /speech/",
            ));
        }
    }
    if !admin {
        let changed = |k: &str| -> PyResult<bool> {
            Ok(!next
                .call_method1("get", (k,))?
                .eq(prior.call_method1("get", (k,))?)?)
        };
        if changed("local")?
            || changed("transcript")?
            || (matches!(section, "chat" | "translate")
                && model_local(conn, model, section)?
                && changed("api_id")?)
        {
            return Err(PyValueError::new_err((
                "только администратор может менять доверенные параметры модели",
                403,
            )));
        }
    }
    if fields.is_some() {
        if !entries.contains(model)? && entries.len() >= limit {
            return Err(PyValueError::new_err(format!(
                "настроено больше {limit} моделей"
            )));
        }
        if next.call_method1("get", ("transcript",))?.is_truthy()?
            && (!conn.getattr("proxied")?.is_truthy()? || external.call1((conn,))?.is_truthy()?)
        {
            return Err(PyValueError::new_err(
                "передача расшифровки доступна только внутреннему подключению через сервер",
            ));
        }
        entries.set_item(model, next)?;
    } else if entries.contains(model)? {
        entries.del_item(model)?;
    }
    all.set_item(section, entries)?;
    Ok(all)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(connection_key_change, m)?)?;
    m.add_function(wrap_pyfunction!(connection_reachable, m)?)?;
    m.add_function(wrap_pyfunction!(linked_sections, m)?)?;
    m.add_function(wrap_pyfunction!(adopt_links, m)?)?;
    m.add_function(wrap_pyfunction!(legacy_links, m)?)?;
    m.add_function(wrap_pyfunction!(edit_model, m)?)?;
    Ok(())
}
