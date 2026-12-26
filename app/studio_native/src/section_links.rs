//! Связи разделов, модели и умолчания после отбора подключений на сервере.
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};

type Dict<'py> = Bound<'py, PyDict>;
type Value<'py> = Bound<'py, PyAny>;
type List<'py> = Bound<'py, PyList>;

use crate::{
    schema::at,
    sections::{section_caps, section_fields},
    tool_models::model_api_id,
};
use std::collections::HashSet;

#[pyfunction]
pub fn section_links<'py>(
    rows: &List<'py>,
    connections: &List<'py>,
    section: &str,
    link: &Value<'py>,
) -> PyResult<List<'py>> {
    let py = rows.py();
    let by_id = PyDict::new(py);
    for conn in connections {
        by_id.set_item(conn.getattr("id")?, conn)?;
    }
    let out = PyList::empty(py);
    let loads = py.import("json")?.getattr("loads")?;
    for row in rows {
        if let Some(conn) = by_id.get_item(row.get_item("connection_id")?)? {
            let models = loads
                .call1((row.get_item("models")?,))?
                .cast_into::<PyList>()?;
            out.append(link.call1((section, conn, models.to_tuple()))?)?;
        }
    }
    Ok(out)
}

fn options<'py>(conn: &Value<'py>, section: &str) -> PyResult<Dict<'py>> {
    Ok(
        match conn
            .getattr("model_options")?
            .cast::<PyDict>()?
            .get_item(section)?
        {
            Some(d) => d.cast_into()?,
            None => PyDict::new(conn.py()),
        },
    )
}

#[pyfunction]
pub fn model_local(conn: &Value<'_>, model: &Value<'_>, section: &str) -> PyResult<bool> {
    if !conn.getattr("proxied")?.is_truthy()? {
        return Ok(false);
    }
    let current = options(conn, section)?;
    let specific = |d: &Dict<'_>| -> PyResult<Option<bool>> {
        let Some(item) = d.get_item(model)? else {
            return Ok(None);
        };
        at(&item, &["local"]).map(|v| v.is_truthy()).transpose()
    };
    if let Some(value) = specific(&current)? {
        return Ok(value);
    }
    if section == "translate" {
        let chat = options(conn, "chat")?;
        if model_api_id(&current, model)?.eq(model_api_id(&chat, model)?)? {
            if let Some(value) = specific(&chat)? {
                return Ok(value);
            }
        }
    }
    conn.getattr("local_models")?.is_truthy()
}

#[pyfunction]
pub fn transcript_choices<'py>(
    conn: &Value<'py>,
    models: &Value<'py>,
    spark: bool,
) -> PyResult<List<'py>> {
    let out = PyList::empty(conn.py());
    let chat = options(conn, "chat")?;
    for model in models.try_iter()? {
        let model = model?;
        let active = match chat.get_item(&model)?.and_then(|v| at(&v, &["transcript"])) {
            Some(v) => v.is_truthy()?,
            None => spark || model_local(conn, &model, "chat")?,
        };
        if active {
            out.append(model)?;
        }
    }
    Ok(out)
}

#[pyfunction]
pub fn accepted_sections<'py>(
    sections: &Value<'py>,
    kinds: &Value<'py>,
    routed: bool,
    cleaner: &Value<'py>,
) -> PyResult<List<'py>> {
    let out = PyList::empty(sections.py());
    for section in sections.try_iter()? {
        let section = section?;
        if kinds.contains(&section)? && (!routed || cleaner.contains(&section)?) {
            out.append(section)?;
        }
    }
    Ok(out)
}

#[pyfunction]
pub fn section_denial(
    conn: &Value<'_>,
    section: &str,
    accepts: &List<'_>,
    names: &Value<'_>,
    server: &Value<'_>,
) -> PyResult<Option<(&'static str, String)>> {
    let flag = |name: &str| conn.getattr(name)?.is_truthy();
    if !accepts.contains(section)? {
        let words = if flag("cleaner")? {
            "Cleaner поддерживает чат и перевод".into()
        } else if flag("routed")? {
            "через Cleaner работают чат и перевод".into()
        } else if flag("s06")? {
            "шлюз s06 поддерживает чат, перевод, расшифровку, сканы и голосовой ввод".into()
        } else {
            format!(
                "раздел «{}» — только через шлюз srvllm",
                names.get_item(section)?
            )
        };
        return Ok(Some(("kind", words)));
    }
    if !flag("proxied")? && (server.contains(section)? || flag("shared")?) {
        return Ok(Some((
            "server",
            format!(
                "раздел «{}» — только через сервер: попросите администратора внести адрес в список разрешённых",
                names.get_item(section)?
            ),
        )));
    }
    Ok(None)
}

#[pyfunction]
pub fn section_kept(row: &Value<'_>, links: &List<'_>) -> PyResult<bool> {
    let loads = row.py().import("json")?.getattr("loads")?;
    let id = row.get_item("connection_id")?;
    let model = row.get_item("model")?;
    for link in links {
        if link.get_item("connection_id")?.eq(&id)?
            && loads.call1((link.get_item("models")?,))?.contains(&model)?
        {
            return Ok(true);
        }
    }
    Ok(false)
}

#[pyfunction]
pub fn section_first<'py>(links: &List<'py>) -> PyResult<Option<(Value<'py>, Value<'py>)>> {
    let loads = links.py().import("json")?.getattr("loads")?;
    for link in links {
        let models = loads.call1((link.get_item("models")?,))?;
        if models.is_truthy()? {
            return Ok(Some((link.get_item("connection_id")?, models.get_item(0)?)));
        }
    }
    Ok(None)
}

#[pyfunction]
pub fn section_link_view<'py>(
    conn: &Value<'py>,
    section: &str,
    item: &Dict<'py>,
    models: &Bound<'py, PyTuple>,
    catalog: &Value<'py>,
    inherited: bool,
    options: &Dict<'py>,
) -> PyResult<Dict<'py>> {
    let py = conn.py();
    let local = PyList::empty(py);
    for model in models {
        if model_local(conn, &model, section)? {
            local.append(model)?;
        }
    }
    let out = obj!(py,"connection"=>item,"models"=>models.to_list(),"catalog"=>(!inherited).then_some(catalog),"local_models"=>local);
    if !inherited {
        out.set_item("model_options", options)?;
    }
    let fields = section_fields(
        section,
        models.extract()?,
        options,
        conn.getattr("kind")?.extract()?,
        conn.getattr("proxied")?.is_truthy()?,
        conn.getattr("s06")?.is_truthy()?,
    )?;
    out.update(fields.as_mapping())?;
    Ok(out)
}

#[pyfunction]
pub fn granted_capabilities<'py>(
    checked: &Value<'py>,
    models: Vec<String>,
    options: &Dict<'py>,
) -> PyResult<Dict<'py>> {
    let granted = PyList::empty(checked.py());
    let allowed: HashSet<_> = models.iter().map(String::as_str).collect();
    if let Some(entries) = at(checked, &["models"]) {
        for row in entries.try_iter()? {
            let row = row?;
            if row
                .get_item("id")?
                .extract::<&str>()
                .is_ok_and(|id| allowed.contains(id))
            {
                granted.append(row)?;
            }
        }
    }
    section_caps(&granted, models, options)
}
