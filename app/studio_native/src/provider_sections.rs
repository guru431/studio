//! A single ordered read for all section links and defaults. The caller supplies
//! the access predicate, and the connection list is independently filtered for the viewer.
use crate::connection_state::thinking_models;
use crate::record_access::section_rows;
use crate::section_links::{granted_capabilities, section_link_view, section_links};
use crate::section_tools::diarize_models;
use crate::sections::select_default;
use crate::sqlite::{Db, Obj};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};
use std::collections::HashMap;

type Choice<'py> = Option<(Obj<'py>, Obj<'py>)>;
type Inputs<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);

#[pyfunction]
pub(super) fn provider_section_rows<'py>(
    db: &Obj<'py>,
    owner: &Obj<'py>,
    section: &Obj<'py>,
    shared: bool,
    clause: &str,
    args: &Bound<'py, PyTuple>,
) -> PyResult<Obj<'py>> {
    let (sql, args) = section_rows(owner, section, shared, clause, args)?;
    db.all(&sql, args)
}

#[pyfunction]
pub(super) fn provider_choice<'py>(
    available: &Obj<'py>,
    row: &Obj<'py>,
    dropped: &Obj<'py>,
) -> PyResult<Choice<'py>> {
    select_default(available, row, Some(dropped))
}

#[pyfunction]
pub(super) fn provider_overview_rows<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    sections: Vec<String>,
    gate: (String, Bound<'py, PyTuple>),
    connections: &Obj<'py>,
    link: &Obj<'py>,
    dropped: &Obj<'py>,
) -> PyResult<Bound<'py, PyList>> {
    let py = db.py();
    let (clause, args) = gate;
    let mut bind = vec![uid.clone()];
    bind.extend(args.iter());
    let grouped: HashMap<&str, _> = sections
        .iter()
        .map(|s| (s.as_str(), PyList::empty(py)))
        .collect();
    let sql = format!(
        "SELECT section, connection_id, models FROM section_links \
        WHERE (user_id IS ? OR user_id IS NULL) AND {clause} ORDER BY user_id IS NULL, created, rowid"
    );
    for row in db.run(&sql, PyTuple::new(py, bind)?)?.try_iter()? {
        let row = row?;
        if let Some(rows) = grouped.get(row.get_item("section")?.extract::<&str>()?) {
            rows.append(row)?;
        }
    }
    let defaults = PyDict::new(py);
    if !uid.is_none() {
        for row in db
            .run(
                "SELECT section, connection_id, model FROM section_defaults WHERE user_id = ?",
                (uid,),
            )?
            .try_iter()?
        {
            let row = row?;
            defaults.set_item(row.get_item("section")?, row)?;
        }
    }
    let all = if grouped.values().any(|rows| !rows.is_empty()) {
        connections.call1((uid,))?.cast_into::<PyList>()?
    } else {
        PyList::empty(py)
    };
    let result = PyList::empty(py);
    for section in &sections {
        let rows = &grouped[section.as_str()];
        let links = if rows.is_empty() {
            PyList::empty(py)
        } else {
            section_links(rows, &all, section, link)?
        };
        let row = defaults
            .get_item(section)?
            .unwrap_or_else(|| py.None().into_bound(py));
        let chosen = provider_choice(&links, &row, dropped)?;
        result.append((section, links, chosen))?;
    }
    Ok(result)
}

#[pyfunction]
pub(super) fn provider_link_card<'py>(
    uid: &Obj<'py>,
    section: &str,
    link: &Obj<'py>,
    passport: bool,
    fields: Inputs<'py>,
    chat: Inputs<'py>,
) -> PyResult<Bound<'py, PyDict>> {
    let (out, options_for, catalog, read) = fields;
    let conn = link.getattr("connection")?;
    let item = out.call1((&conn, passport))?.cast_into::<PyDict>()?;
    let inherited = conn.getattr("shared")?.is_truthy()? && !uid.is_none();
    let options = options_for.call1((&conn, section))?.cast_into::<PyDict>()?;
    let models = link.getattr("models")?.cast_into::<PyTuple>()?;
    let choices = if inherited {
        uid.py().None().into_bound(uid.py())
    } else {
        catalog.call1((&conn, section))?
    };
    let result = section_link_view(
        &conn, section, &item, &models, &choices, inherited, &options,
    )?;
    if section == "transcribe" {
        result.set_item("diarize_models", diarize_models(&conn, &models, &options)?)?;
    }
    if section == "chat" {
        let (transcripts, url, profile, spark) = chat;
        result.set_item(
            "transcript_local_models",
            transcripts.call1((&conn, &models))?,
        )?;
        let base = conn.getattr("base_url")?;
        let host = url.call1((&base,))?.getattr("host")?;
        let profile = profile.call1((&conn,))?;
        result.set_item(
            "thinking_models",
            thinking_models(
                &conn,
                &models,
                &options,
                host.extract()?,
                profile.extract()?,
                base.eq(spark)?,
            )?,
        )?;
        if passport {
            // Shared connections expose only verified capabilities of explicitly granted models.
            let checked = if inherited {
                read.call1((&conn,))?
            } else {
                item.call_method1("get", ("passport",))?
            };
            result.set_item(
                "capabilities",
                granted_capabilities(&checked, models.extract()?, &options)?,
            )?;
        }
    }
    Ok(result)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(provider_section_rows, m)?)?;
    m.add_function(wrap_pyfunction!(provider_choice, m)?)?;
    m.add_function(wrap_pyfunction!(provider_overview_rows, m)?)?;
    m.add_function(wrap_pyfunction!(provider_link_card, m)?)?;
    Ok(())
}
