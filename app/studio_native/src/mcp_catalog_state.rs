//! Сохранение каталогов и отбор инструментов и моделей MCP для разделов.
use crate::agent_json::{json_decode, json_encode};
use crate::dialog_rules::mcp_section_gate;
use crate::mcp_exchange::{mcp_policy_rows, mcp_saved_models};
use crate::mcp_pipeline::{mcp_model_settings, mcp_selected_models};
use crate::mcp_session::mcp_section_tools;
use crate::section_tools::section_offer;
use crate::sqlite::{Db, Obj};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

type Dict<'py> = Bound<'py, PyDict>;
type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);

#[pyfunction]
fn mcp_model_selection<'py>(
    db: &Obj<'py>,
    sid: &Obj<'py>,
    section: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let saved = db.one(
        "SELECT models FROM mcp_section_models WHERE server_id=? AND section=?",
        (sid, section),
    )?;
    if saved.is_none() {
        Ok(None)
    } else {
        json_decode(&saved.get_item("models")?).map(Some)
    }
}

#[pyfunction]
fn mcp_catalog_choices<'py>(
    db: &Obj<'py>,
    sid: &Obj<'py>,
    tools: &Dict<'py>,
    sections: &Dict<'py>,
) -> PyResult<Dict<'py>> {
    let rows = db.run(
        "SELECT section, models FROM mcp_section_models WHERE server_id=?",
        (sid,),
    )?;
    mcp_model_settings(tools, sections, &mcp_saved_models(&rows)?)
}

#[pyfunction]
fn mcp_choose_models<'py>(
    db: &Obj<'py>,
    sid: &Obj<'py>,
    section: &str,
    models: &Obj<'py>,
    limit: usize,
) -> PyResult<bool> {
    if models.is_none() {
        db.run(
            "DELETE FROM mcp_section_models WHERE server_id=? AND section=?",
            (sid, section),
        )?;
    } else {
        let Some(chosen) = mcp_selected_models(models.cast()?, section, limit)? else {
            return Ok(false);
        };
        let packed = json_encode(
            PyList::new(db.py(), chosen)?.as_any(),
            false,
            true,
            false,
            None,
            None,
        )?;
        db.run(
            "INSERT INTO mcp_section_models(server_id,section,models) VALUES(?,?,?) \
            ON CONFLICT(server_id,section) DO UPDATE SET models=excluded.models",
            (sid, section, packed),
        )?;
    }
    Ok(true)
}

#[pyfunction]
fn mcp_read_policy<'py>(db: &Obj<'py>, sid: &Obj<'py>) -> PyResult<Dict<'py>> {
    mcp_policy_rows(&db.run(
        "SELECT tool, open_world, confirm FROM mcp_tool_policy WHERE server_id = ?",
        (sid,),
    )?)
}

#[pyfunction]
fn mcp_rotated_stamp<'py>(db: &Obj<'py>, prefix: &str, digest: &str) -> PyResult<String> {
    let row = db.one(
        "SELECT value FROM settings WHERE key = ?",
        (format!("{prefix}{digest}"),),
    )?;
    if row.is_none() {
        Ok(digest.to_owned())
    } else {
        row.get_item(0)?.extract()
    }
}

#[pyfunction]
fn mcp_catalog_offers<'py>(
    section: &str,
    tools: &Obj<'py>,
    source: Triple<'py>,
    options: Triple<'py>,
    maximum: &Obj<'py>,
    checks: (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>),
) -> PyResult<Bound<'py, PyList>> {
    let py = tools.py();
    let (uid, sid, item) = source;
    let (allowed_tools, fields, edits) = options;
    let (web_only, policy, allowed, effective) = checks;
    let (selected, upload, jobs) = mcp_section_tools(tools, &allowed_tools)?;
    let closed = !item.is_none() && web_only.call0()?.is_truthy()?;
    let rules = if closed && item.get_item("user_id")?.is_none() {
        policy
            .call1((item.get_item("id")?,))?
            .cast_into::<PyDict>()?
    } else {
        PyDict::new(py)
    };
    let declarations =
        mcp_section_gate(&selected, &uid, &sid, closed, &rules, &allowed, &effective)?;
    let out = PyList::empty(py);
    for declaration in declarations {
        if let Some(card) = section_offer(
            section,
            declaration.extract()?,
            fields.cast()?,
            upload,
            jobs,
            &edits,
            maximum,
        )? {
            out.append(card)?;
        }
    }
    Ok(out)
}

#[pyfunction]
fn mcp_observe_catalog<'py>(db: &Obj<'py>, sid: &Obj<'py>, catalog: &Obj<'py>) -> PyResult<i64> {
    db.run(
        "INSERT INTO mcp_catalog_reviews(server_id, observed) VALUES (?, ?) ON CONFLICT(server_id) \
        DO UPDATE SET observed = excluded.observed WHERE observed IS NOT excluded.observed",
        (sid, catalog),
    )?
    .getattr("rowcount")?
    .extract()
}

#[pyfunction]
fn mcp_approve_catalog<'py>(db: &Obj<'py>, sid: &Obj<'py>, catalog: &Obj<'py>) -> PyResult<()> {
    db.run(
        "INSERT INTO mcp_catalog_reviews(server_id, approved, observed) VALUES (?, ?, ?) ON \
        CONFLICT(server_id) DO UPDATE SET approved = excluded.approved, observed = excluded.observed",
        (sid, catalog, catalog),
    )?;
    Ok(())
}

#[pyfunction]
fn mcp_delete_server<'py>(db: &Obj<'py>, sid: &Obj<'py>, uid: &Obj<'py>) -> PyResult<()> {
    db.run(
        "DELETE FROM mcp_servers WHERE id=? AND user_id IS ?",
        (sid, uid),
    )?;
    Ok(())
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(mcp_model_selection, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_catalog_choices, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_choose_models, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_read_policy, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_rotated_stamp, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_catalog_offers, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_observe_catalog, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_approve_catalog, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_delete_server, m)?)?;
    Ok(())
}
