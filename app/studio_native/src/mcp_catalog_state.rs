//! Сохранение каталогов и отбор инструментов и моделей MCP для разделов.
use crate::agent_json::{json_decode, json_encode, mirror_digest, mirror_json};
use crate::dialog_rules::mcp_section_gate;
use crate::digests::sha256_hex;
use crate::mcp_catalogue::mcp_tool_names;
use crate::mcp_exchange::{mcp_policy_rows, mcp_saved_models};
use crate::mcp_models::{section_candidates, section_declarations};
use crate::mcp_pipeline::{mcp_model_settings, mcp_section_models, mcp_selected_models};
use crate::mcp_session::mcp_section_tools;
use crate::section_tools::section_offer;
use crate::sqlite::{Db, Obj};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList};

type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Candidates<'py> = (List<'py>, List<'py>);
type Pending<'py> = (String, List<'py>, Candidates<'py>);
type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);

// Опрос панели общий для разделов и llm_ask. Ошибка services_list не
// отменяет явные модели схемы и не приводит к повторной попытке в этом опросе.
#[pyclass(module = "studio_native._core")]
pub(crate) struct McpModelSurvey {
    #[pyo3(get)]
    pub(crate) sections: Py<PyDict>,
    requested: bool,
    #[pyo3(get, set)]
    pub(crate) declarations: Option<Py<PyAny>>,
    error: Option<Py<PyAny>>,
}

#[pymethods]
impl McpModelSurvey {
    #[new]
    pub(crate) fn new(py: Python<'_>) -> Self {
        Self {
            sections: PyDict::new(py).unbind(),
            requested: false,
            declarations: None,
            error: None,
        }
    }

    pub(crate) fn request_services(&mut self) -> bool {
        !std::mem::replace(&mut self.requested, true)
    }

    pub(crate) fn failed(&mut self, error: &Obj<'_>) -> PyResult<()> {
        let detail = if error.is_instance_of::<pyo3::exceptions::PyTimeoutError>() {
            obj!(error.py(), "message" => "MCP не успел вернуть список инструментов").into_any()
        } else {
            error.getattr("detail")?
        };
        self.error = Some(detail.unbind());
        Ok(())
    }

    pub(crate) fn finish<'py>(
        &self,
        db: &Obj<'py>,
        sid: &Obj<'py>,
        tools: &Dict<'py>,
        chat: &Obj<'py>,
    ) -> PyResult<Dict<'py>> {
        let py = db.py();
        let sections = self.sections.bind(py);
        if chat.is_truthy()? {
            sections.set_item("chat", chat)?;
        }
        let all = mcp_catalog_choices(db, sid, tools, sections)?;
        Ok(obj!(py, "sections" => all, "error" => self.error.as_ref().map(|err| err.bind(py))))
    }
}

#[pyfunction]
pub(super) fn mcp_catalog_sources<'py>(
    rows: &Obj<'py>,
    internal: bool,
    cleaner: &Obj<'py>,
) -> PyResult<List<'py>> {
    let restricted = internal || cleaner.call_method0("forced")?.is_truthy()?;
    let result = PyList::empty(rows.py());
    for row in rows.try_iter()? {
        let row = row?;
        if !restricted
            || !cleaner
                .call_method1("is_external_url", (row.get_item("url")?,))?
                .is_truthy()?
        {
            result.append(row)?;
        }
    }
    Ok(result)
}

#[pyfunction]
pub(crate) fn mcp_service_targets<'py>(
    section: &str,
    tools: &List<'py>,
    listed: &Obj<'py>,
    uid: &Obj<'py>,
    sid: &Obj<'py>,
    allowed: &Obj<'py>,
) -> PyResult<Option<Candidates<'py>>> {
    let targets = section_candidates(section, tools)?;
    if targets.0.is_empty() && targets.1.is_empty()
        || !mcp_tool_names(listed)?.contains("services_list")?
        || !allowed.call1((uid, sid, "services_list"))?.is_truthy()?
    {
        return Ok(None);
    }
    Ok(Some(targets))
}

// Прерываем обход только при первом разрешённом запросе services_list.
// Не вычисляем права для остальных разделов до возврата ответа.
#[pyfunction]
pub(crate) fn mcp_model_inventory<'py>(
    names: &Obj<'py>,
    listed: &Obj<'py>,
    owner: (Obj<'py>, Obj<'py>),
    sections: &Dict<'py>,
    limits: (usize, usize),
    checks: (Obj<'py>, Obj<'py>),
    reply: Option<(Pending<'py>, Obj<'py>)>,
) -> PyResult<Option<Pending<'py>>> {
    let (uid, sid) = owner;
    let (supported, allowed) = checks;
    let (limit, maximum) = limits;
    let record = |name: &str, tools: &List<'py>| -> PyResult<()> {
        let models = mcp_section_models(tools, limit, maximum)?;
        if !models.is_empty() {
            sections.set_item(name, models)?;
        }
        Ok(())
    };
    let declarations = if let Some(((name, tools, (models, describers)), data)) = reply {
        section_declarations(&name, &models, &describers, &data, limit, maximum)?;
        record(&name, &tools)?;
        Some(data)
    } else {
        None
    };
    let kwargs = obj!(uid.py(),"uid"=>&uid,"sid"=>&sid);
    for name in names.try_iter()? {
        let name = name?.extract::<String>()?;
        if name == "chat" {
            continue;
        }
        let tools = PyList::empty(uid.py());
        let offers = supported.call((&name, listed), Some(&kwargs))?;
        tools.call_method1("extend", (offers,))?;
        if let Some(targets) = mcp_service_targets(&name, &tools, listed, &uid, &sid, &allowed)? {
            let Some(data) = &declarations else {
                return Ok(Some((name, tools, targets)));
            };
            section_declarations(&name, &targets.0, &targets.1, data, limit, maximum)?;
        }
        record(&name, &tools)?;
    }
    Ok(None)
}

#[pyfunction]
pub(super) fn mcp_model_selection<'py>(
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
pub(super) fn mcp_choose_models<'py>(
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
pub(super) fn mcp_read_policy<'py>(db: &Obj<'py>, sid: &Obj<'py>) -> PyResult<Dict<'py>> {
    mcp_policy_rows(&db.run(
        "SELECT tool, open_world, confirm FROM mcp_tool_policy WHERE server_id = ?",
        (sid,),
    )?)
}

#[pyfunction]
pub(super) fn mcp_cipher_stamp(secret_enc: &Obj<'_>) -> PyResult<String> {
    if let Ok(bytes) = secret_enc.cast::<PyBytes>() {
        // Шифр Fernet состоит из ASCII. Сохраняем отказ на повреждённой записи.
        if !bytes.as_bytes().is_ascii() {
            bytes.call_method1("decode", ("ascii",))?;
        }
        sha256_hex(bytes)
    } else {
        sha256_hex(&secret_enc.call_method0("encode")?)
    }
}

#[pyfunction]
pub(super) fn mcp_rotated_stamp<'py>(
    db: &Obj<'py>,
    prefix: &str,
    digest: &str,
) -> PyResult<String> {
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
pub(super) fn mcp_catalog_offers<'py>(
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
fn mcp_catalog_version<'py>(
    catalog: &Obj<'py>,
    endpoint: &Obj<'py>,
    approved: &Obj<'py>,
) -> PyResult<String> {
    let values = PyList::new(catalog.py(), [catalog, endpoint, approved])?;
    mirror_digest(&values)
}

#[pyfunction]
pub(super) fn mcp_observe_catalog<'py>(
    db: &Obj<'py>,
    sid: &Obj<'py>,
    catalog: &Dict<'py>,
) -> PyResult<bool> {
    let catalog = mirror_json(catalog)?;
    db.run(
        "INSERT INTO mcp_catalog_reviews(server_id, observed) VALUES (?, ?) ON CONFLICT(server_id) \
        DO UPDATE SET observed = excluded.observed WHERE observed IS NOT excluded.observed",
        (sid, catalog),
    )?
    .getattr("rowcount")?
    .is_truthy()
}

#[pyfunction]
pub(super) fn mcp_approve_catalog<'py>(
    db: &Obj<'py>,
    sid: &Obj<'py>,
    catalog: &Dict<'py>,
) -> PyResult<()> {
    let catalog = mirror_json(catalog)?;
    db.run(
        "INSERT INTO mcp_catalog_reviews(server_id, approved, observed) VALUES (?, ?, ?) ON \
        CONFLICT(server_id) DO UPDATE SET approved = excluded.approved, observed = excluded.observed",
        (sid, &catalog, &catalog),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn mcp_delete_server<'py>(
    db: &Obj<'py>,
    sid: &Obj<'py>,
    uid: &Obj<'py>,
) -> PyResult<()> {
    db.run(
        "DELETE FROM mcp_servers WHERE id=? AND user_id IS ?",
        (sid, uid),
    )?;
    Ok(())
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<McpModelSurvey>()?;
    m.add_function(wrap_pyfunction!(mcp_catalog_version, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_cipher_stamp, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_catalog_sources, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_service_targets, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_model_inventory, m)?)?;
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
