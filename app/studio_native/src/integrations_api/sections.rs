//! Связи разделов, выбор и смена моделей, выдача данных для настроек.
use super::providers::validated;
use super::{Dict, List, Obj, Task, Value, db};
use crate::history_sources::{linked_default, linked_models, linked_section_rows};
use crate::models::discovered_models;
use crate::provider_policy::{
    provider_catalog, provider_discovered, provider_edit_options, provider_local_models,
    provider_readiness, provider_section_card, provider_summary,
};
use crate::provider_sections::{provider_choice, provider_link_card, provider_overview_rows};
use crate::provider_validation::{provider_link_issue, provider_supported_sections};
use crate::section_actions::{
    section_choose, section_connection, section_default_change, section_models_change,
};
use crate::section_edits::linked_sections;
use crate::section_links::model_local;
use crate::section_runtime::{
    section_catalogue_result, section_cleanup, section_inherit, section_membership,
    section_replace_links, section_restore_defaults, section_visible_links, section_visible_rows,
};
use crate::sections::checked_models;
use crate::tool_models::{model_api_id, model_operation};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyDict;

type Pair<'py> = (Obj<'py>, Obj<'py>);

fn access<'py>(app: &Bound<'py, PyModule>) -> PyResult<Pair<'py>> {
    Ok((
        app.getattr("check_section")?,
        app.py().import("connections")?.getattr("get")?,
    ))
}

#[pyfunction]
fn section_require_known(section: &Obj<'_>) -> PyResult<()> {
    let app = section.py().import("sections")?;
    if !app.getattr("SECTIONS")?.contains(section)? {
        return Err(PyErr::from_value(
            app.call_method1("_bad", ("section", "такого раздела нет", 404))?,
        ));
    }
    Ok(())
}

#[pyfunction]
#[pyo3(signature=(user_id,section,*,include_shared=true,gate=true))]
fn section_link_rows<'py>(
    user_id: &Obj<'py>,
    section: &Obj<'py>,
    include_shared: bool,
    gate: bool,
) -> PyResult<Obj<'py>> {
    let py = user_id.py();
    section_visible_rows(
        &db(py)?,
        user_id,
        section,
        include_shared,
        gate,
        &py.import("access")?.getattr("shared_filter")?,
    )
}

#[pyfunction]
#[pyo3(signature=(user_id,section,*,gate=true))]
fn section_user_links<'py>(user_id: &Obj<'py>, section: &str, gate: bool) -> PyResult<List<'py>> {
    let py = user_id.py();
    let app = py.import("sections")?;
    let rows = app.call_method("_rows", (user_id, section), Some(&obj!(py,"gate"=>gate)))?;
    section_visible_links(
        rows.cast()?,
        user_id,
        section,
        gate,
        &py.import("connections")?.getattr("list_for")?,
        &app.getattr("Link")?,
    )
}

#[pyfunction]
fn section_links_for<'py>(user_id: &Obj<'py>, conn_id: &Obj<'py>) -> PyResult<List<'py>> {
    let py = user_id.py();
    let rows = linked_section_rows(&db(py)?, user_id, conn_id)?;
    linked_sections(&rows, &py.import("sections")?.getattr("SECTIONS")?)
}

#[pyfunction]
fn section_default_row<'py>(user_id: &Obj<'py>, section: &Obj<'py>) -> PyResult<Obj<'py>> {
    if user_id.is_none() {
        return Ok(user_id.clone());
    }
    linked_default(&db(user_id.py())?, user_id, section)
}

#[pyfunction]
#[pyo3(signature=(user_id,section,available=None))]
fn section_user_default<'py>(
    user_id: &Obj<'py>,
    section: &Obj<'py>,
    available: Option<Obj<'py>>,
) -> PyResult<Option<Pair<'py>>> {
    let py = user_id.py();
    let app = py.import("sections")?;
    let links = match available {
        Some(links) => links,
        None => app.call_method1("links", (user_id, section))?,
    };
    let row = app.call_method1("_default_row", (user_id, section))?;
    provider_choice(&links, &row, &py.import("connections")?.getattr("dropped")?)
}

#[pyfunction]
#[pyo3(signature=(conn,model,section="chat"))]
fn section_local_model(conn: &Obj<'_>, model: &Obj<'_>, section: &str) -> PyResult<bool> {
    model_local(conn, model, section)
}

#[pyfunction]
fn section_local_transcripts<'py>(conn: &Obj<'py>, models: &Obj<'py>) -> PyResult<List<'py>> {
    let py = conn.py();
    provider_local_models(
        conn,
        models,
        &py.import("state")?
            .getattr("CFG")?
            .getattr("spark_chat_url")?,
        &py.import("cleaner_route")?.getattr("is_external")?,
    )
}

#[pyfunction]
fn section_provider_snapshot<'py>(user_id: &Obj<'py>) -> PyResult<List<'py>> {
    let py = user_id.py();
    let app = py.import("sections")?;
    let connections = py.import("connections")?;
    let gate = py
        .import("access")?
        .call_method1("shared_filter", (user_id, "connection", "connection_id"))?
        .extract()?;
    provider_overview_rows(
        &db(py)?,
        user_id,
        app.getattr("SECTIONS")?.extract()?,
        gate,
        &connections.getattr("list_for")?,
        &app.getattr("Link")?,
        &connections.getattr("dropped")?,
    )
}

#[pyfunction]
fn section_capabilities<'py>(user_id: &Obj<'py>) -> PyResult<Dict<'py>> {
    let py = user_id.py();
    let app = py.import("sections")?;
    provider_readiness(
        &app.call_method1("_snapshot", (user_id,))?,
        &app.getattr("SERVER_ONLY")?,
        &py.import("connections")?.getattr("dropped")?,
    )
}

#[pyfunction]
#[pyo3(signature=(user_id,section,connection_id,model,*,gate=true))]
fn section_resolve_model<'py>(
    user_id: i64,
    section: &str,
    connection_id: Obj<'py>,
    model: Obj<'py>,
    gate: bool,
) -> PyResult<Pair<'py>> {
    let py = connection_id.py();
    let app = py.import("sections")?;
    let connections = py.import("connections")?;
    let lookup = (
        app.getattr("check_section")?,
        connections.getattr("get")?,
        app.getattr("links")?,
        app.getattr("default")?,
    );
    let rules = (app.getattr("NAMES")?, app.getattr("SERVER_ONLY")?);
    let checks = (
        connections.getattr("dropped")?,
        app.getattr("unlisted")?,
        py.import("cleaner_route")?.getattr("refuse_forced")?,
    );
    validated(
        &app,
        section_choose(
            user_id,
            section,
            (connection_id, model),
            gate,
            lookup,
            rules,
            checks,
        ),
    )
}

#[pyfunction]
fn section_unlisted_message(conn: &Obj<'_>) -> PyResult<String> {
    Ok(format!(
        "адрес подключения «{}» убран из списка разрешённых — попросите администратора внести его",
        conn.getattr("name")?
    ))
}

#[pyfunction]
fn section_link_row<'py>(
    user_id: &Obj<'py>,
    section: &Obj<'py>,
    conn_id: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    linked_models(&db(user_id.py())?, user_id, section, conn_id)
}

#[pyfunction]
fn section_accepted_by<'py>(conn: &Obj<'py>) -> PyResult<List<'py>> {
    let py = conn.py();
    let app = py.import("sections")?;
    let connections = py.import("connections")?;
    provider_supported_sections(
        conn,
        &app.getattr("SECTIONS")?,
        &connections.getattr("NATIVE_SECTIONS")?,
        &connections.getattr("KINDS")?,
        &app.getattr("CLEANER")?,
    )
}

#[pyfunction]
fn section_validate_link(conn: &Obj<'_>, section: &str) -> PyResult<()> {
    let py = conn.py();
    let app = py.import("sections")?;
    if let Some(issue) = provider_link_issue(
        conn,
        section,
        &app.getattr("CLEANER")?,
        &app.getattr("NAMES")?,
        &app.getattr("SERVER_ONLY")?,
        &py.import("cleaner_route")?.getattr("refuse_forced")?,
        &app.getattr("accepts")?,
    )? {
        return Err(PyErr::from_value(app.call_method1("_bad", issue)?));
    }
    Ok(())
}

fn edit_link(py: Python<'_>, uid: Option<i64>, section: &str, cid: i64, add: bool) -> PyResult<()> {
    let app = py.import("sections")?;
    let hooks = if add {
        (
            app.getattr("check_link")?,
            py.import("clock")?.getattr("NOW")?,
            app.getattr("log")?,
        )
    } else {
        (
            py.None().into_bound(py),
            py.None().into_bound(py),
            app.getattr("log")?,
        )
    };
    section_connection(
        &db(py)?,
        uid,
        section,
        cid,
        &app.getattr("LEGACY")?,
        access(&app)?,
        hooks,
    )
}

#[pyfunction]
fn section_add_link(
    py: Python<'_>,
    user_id: Option<i64>,
    section: &str,
    conn_id: i64,
) -> PyResult<()> {
    edit_link(py, user_id, section, conn_id, true)
}

#[pyfunction]
fn section_remove_link(
    py: Python<'_>,
    user_id: Option<i64>,
    section: &str,
    conn_id: i64,
) -> PyResult<()> {
    edit_link(py, user_id, section, conn_id, false)
}

#[pyfunction]
fn section_validate_models(models: &Obj<'_>) -> PyResult<Vec<String>> {
    let py = models.py();
    let app = py.import("sections")?;
    match checked_models(
        models,
        app.getattr("MODEL_MAX")?.extract()?,
        app.getattr("MODELS_MAX")?.extract()?,
    ) {
        Err(err) if err.is_instance_of::<PyValueError>(py) => Err(PyErr::from_value(
            app.call_method1("_bad", ("model", err.value(py).str()?))?,
        )),
        result => result,
    }
}

#[pyfunction]
fn section_set_models(
    user_id: Option<i64>,
    section: &str,
    conn_id: i64,
    models: &Obj<'_>,
) -> PyResult<()> {
    let py = models.py();
    let app = py.import("sections")?;
    let hooks = (
        app.getattr("_clean")?,
        app.getattr("_link_row")?,
        app.getattr("_bad")?,
        app.getattr("LEGACY")?,
    );
    let count = section_models_change(
        &db(py)?,
        user_id,
        section,
        conn_id,
        models,
        access(&app)?,
        hooks,
    )?;
    app.getattr("log")?.call_method1(
        "info",
        (
            "владелец %s: раздел %s, подключение %d — отмечено моделей %d",
            user_id,
            section,
            conn_id,
            count,
        ),
    )?;
    Ok(())
}

#[pyfunction]
fn section_set_default(
    user_id: i64,
    section: &Obj<'_>,
    conn_id: i64,
    model: &Obj<'_>,
) -> PyResult<()> {
    let py = section.py();
    let app = py.import("sections")?;
    let (check, get) = access(&app)?;
    let hooks = (
        check,
        get,
        py.import("connections")?.getattr("dropped")?,
        app.getattr("unlisted")?,
    );
    validated(
        &app,
        section_default_change(
            &db(py)?,
            user_id,
            section,
            conn_id,
            model,
            &app.getattr("LEGACY")?,
            hooks,
        ),
    )?;
    app.getattr("log")?.call_method1(
        "info",
        (
            "пользователь %d: раздел %s — умолчание у подключения %d",
            user_id,
            section,
            conn_id,
        ),
    )?;
    Ok(())
}

#[pyfunction]
fn section_set_links(user_id: &Obj<'_>, conn_id: &Obj<'_>, wanted: &Obj<'_>) -> PyResult<()> {
    let py = user_id.py();
    let app = py.import("sections")?;
    let checks = (app.getattr("check_section")?, app.getattr("sections_of")?);
    let handlers = (app.getattr("unlink")?, app.getattr("link")?);
    section_replace_links(
        &db(py)?,
        user_id,
        conn_id,
        wanted,
        app.getattr("SECTIONS")?.extract()?,
        checks,
        handlers,
    )
}

#[pyfunction]
fn section_fix_defaults(py: Python<'_>, user_id: Option<i64>) -> PyResult<()> {
    let app = py.import("sections")?;
    section_restore_defaults(
        &db(py)?,
        user_id,
        &app.getattr("SECTIONS")?,
        &app.getattr("LEGACY")?,
    )
}

#[pyfunction]
fn section_cleaner_cleanup(py: Python<'_>) -> PyResult<()> {
    let app = py.import("sections")?;
    section_cleanup(
        &db(py)?,
        &app.getattr("CLEANER")?,
        &app.getattr("LEGACY")?,
        &app.getattr("log")?,
    )
}

#[pyfunction]
fn section_adopt_links(py: Python<'_>, section: &str, source: &str) -> PyResult<()> {
    let connections = py.import("connections")?;
    let hooks = (
        connections.getattr("list_for")?,
        connections.getattr("KINDS")?,
        py.import("sections")?.getattr("log")?,
    );
    section_inherit(&db(py)?, section, source, hooks)
}

fn membership<'py>(
    uid: &Obj<'py>,
    section: &Obj<'py>,
    cid: &Obj<'py>,
) -> PyResult<(Obj<'py>, bool)> {
    let py = uid.py();
    let app = py.import("sections")?;
    section_membership(
        &db(py)?,
        uid,
        section,
        cid,
        access(&app)?,
        &app.getattr("_bad")?,
    )
}

#[pyfunction]
fn section_set_options(
    user_id: &Obj<'_>,
    section: &Obj<'_>,
    conn_id: &Obj<'_>,
    body: &Obj<'_>,
) -> PyResult<()> {
    let py = user_id.py();
    let app = py.import("sections")?;
    let (conn, _) = membership(user_id, section, conn_id)?;
    let hooks = (
        app.getattr("_clean")?,
        py.import("connections")?.getattr("admin_controls")?,
        py.import("cleaner_route")?.getattr("is_external")?,
    );
    validated(
        &app,
        provider_edit_options(
            &db(py)?,
            &conn,
            section.extract()?,
            body,
            app.getattr("MODELS_MAX")?.extract()?,
            hooks,
        ),
    )
}

#[pyfunction]
fn section_model_catalog(conn: &Obj<'_>, section: &str) -> PyResult<Option<Vec<String>>> {
    provider_catalog(
        conn,
        section,
        &conn.py().import("model_options")?.getattr("for_section")?,
    )
}

#[pyfunction]
fn section_discovered<'py>(conn: &Obj<'py>, section: &str, ids: Obj<'py>) -> PyResult<Vec<String>> {
    let options = conn.py().import("model_options")?;
    provider_discovered(
        conn,
        section,
        ids,
        &options.getattr("for_section")?,
        &options.getattr("discovered")?,
    )
}

#[pyfunction]
fn section_link_card<'py>(
    user_id: &Obj<'py>,
    section: &str,
    link: &Obj<'py>,
    passport: bool,
) -> PyResult<Dict<'py>> {
    let py = user_id.py();
    let app = py.import("sections")?;
    let connections = py.import("connections")?;
    let fields = (
        connections.getattr("out")?,
        py.import("model_options")?.getattr("for_section")?,
        app.getattr("catalog")?,
        connections.getattr("passport_of")?,
    );
    let cfg = py.import("state")?.getattr("CFG")?;
    let spark = py
        .import("builtins")?
        .call_method1("getattr", (cfg, "spark_chat_url", py.None()))?;
    let chat = (
        app.getattr("transcript_local_models")?,
        py.import("httpx")?.getattr("URL")?,
        py.import("capabilities")?.getattr("profile")?,
        spark,
    );
    provider_link_card(user_id, section, link, passport, fields, chat)
}

#[pyfunction]
#[pyo3(signature=(user_id,section,passport=true))]
fn section_provider_card<'py>(
    user_id: &Obj<'py>,
    section: &str,
    passport: bool,
) -> PyResult<Dict<'py>> {
    let app = user_id.py().import("sections")?;
    let links = app.call_method1("links", (user_id, section))?;
    let chosen = app.call_method1("default", (user_id, section, &links))?;
    provider_section_card(
        user_id,
        section,
        &links,
        &chosen,
        passport,
        app.getattr("NAMES")?.cast()?,
        &app.getattr("_link_out")?,
    )
}

#[pyfunction]
#[pyo3(signature=(user_id,passport=true))]
fn section_cards<'py>(user_id: &Obj<'py>, passport: bool) -> PyResult<Dict<'py>> {
    let py = user_id.py();
    let app = py.import("sections")?;
    let snapshot = app.call_method1("_snapshot", (user_id,))?;
    provider_summary(
        user_id,
        &snapshot,
        passport,
        app.getattr("NAMES")?.cast()?,
        &app.getattr("_link_out")?,
        &app.getattr("CLEANER")?,
        &py.import("cleaner_route")?.getattr("configured")?,
    )
}

#[pyfunction]
fn section_find_models(user_id: Value, section: Value, conn_id: Value) -> Task {
    Task::new(move |io| async move {
        let (conn, slot) = Python::attach(|py| {
            membership(user_id.bind(py), section.bind(py), conn_id.bind(py))
                .map(|(conn, slot)| (conn.unbind(), slot))
        })?;
        let models = io
            .wait(|py| {
                py.import("connections")?.call_method(
                    "fetch_models",
                    (&conn,),
                    Some(&obj!(py,"slot"=>slot)),
                )
            })
            .await?;
        Python::attach(|py| {
            let handler = py.import("sections")?.getattr("discovered")?;
            let result = section_catalogue_result(
                conn.bind(py),
                section.bind(py),
                models.bind(py),
                &handler,
            )?;
            Ok(result.into_any().unbind())
        })
    })
}

#[pyfunction]
fn model_section_options<'py>(conn: &Obj<'py>, section: &Obj<'py>) -> PyResult<Dict<'py>> {
    let py = conn.py();
    if conn.is_none() {
        return Ok(PyDict::new(py));
    }
    Ok(conn
        .getattr("model_options")?
        .call_method1("get", (section, PyDict::new(py)))?
        .cast_into()?)
}

#[pyfunction]
fn model_saved_options<'py>(
    conn: &Obj<'py>,
    section: &Obj<'py>,
    model: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    model_section_options(conn, section)?.call_method1("get", (model, PyDict::new(conn.py())))
}

#[pyfunction]
fn model_api_name<'py>(
    conn: &Obj<'py>,
    section: &Obj<'py>,
    model: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    model_api_id(&model_section_options(conn, section)?, model)
}

#[pyfunction]
fn model_named_operation<'py>(
    conn: &Obj<'py>,
    section: &Obj<'py>,
    format: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    model_operation(&model_section_options(conn, section)?, format)
}

#[pyfunction]
fn model_catalog_ids(conn: &Obj<'_>, section: &Obj<'_>, ids: &Obj<'_>) -> PyResult<Vec<String>> {
    discovered_models(&model_section_options(conn, section)?, ids)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(section_require_known, m)?)?;
    m.add_function(wrap_pyfunction!(section_link_rows, m)?)?;
    m.add_function(wrap_pyfunction!(section_user_links, m)?)?;
    m.add_function(wrap_pyfunction!(section_links_for, m)?)?;
    m.add_function(wrap_pyfunction!(section_default_row, m)?)?;
    m.add_function(wrap_pyfunction!(section_user_default, m)?)?;
    m.add_function(wrap_pyfunction!(section_local_model, m)?)?;
    m.add_function(wrap_pyfunction!(section_local_transcripts, m)?)?;
    m.add_function(wrap_pyfunction!(section_provider_snapshot, m)?)?;
    m.add_function(wrap_pyfunction!(section_capabilities, m)?)?;
    m.add_function(wrap_pyfunction!(section_resolve_model, m)?)?;
    m.add_function(wrap_pyfunction!(section_unlisted_message, m)?)?;
    m.add_function(wrap_pyfunction!(section_link_row, m)?)?;
    m.add_function(wrap_pyfunction!(section_accepted_by, m)?)?;
    m.add_function(wrap_pyfunction!(section_validate_link, m)?)?;
    m.add_function(wrap_pyfunction!(section_add_link, m)?)?;
    m.add_function(wrap_pyfunction!(section_remove_link, m)?)?;
    m.add_function(wrap_pyfunction!(section_validate_models, m)?)?;
    m.add_function(wrap_pyfunction!(section_set_models, m)?)?;
    m.add_function(wrap_pyfunction!(section_set_default, m)?)?;
    m.add_function(wrap_pyfunction!(section_set_links, m)?)?;
    m.add_function(wrap_pyfunction!(section_fix_defaults, m)?)?;
    m.add_function(wrap_pyfunction!(section_cleaner_cleanup, m)?)?;
    m.add_function(wrap_pyfunction!(section_adopt_links, m)?)?;
    m.add_function(wrap_pyfunction!(section_set_options, m)?)?;
    m.add_function(wrap_pyfunction!(section_model_catalog, m)?)?;
    m.add_function(wrap_pyfunction!(section_discovered, m)?)?;
    m.add_function(wrap_pyfunction!(section_link_card, m)?)?;
    m.add_function(wrap_pyfunction!(section_provider_card, m)?)?;
    m.add_function(wrap_pyfunction!(section_cards, m)?)?;
    m.add_function(wrap_pyfunction!(section_find_models, m)?)?;
    m.add_function(wrap_pyfunction!(model_section_options, m)?)?;
    m.add_function(wrap_pyfunction!(model_saved_options, m)?)?;
    m.add_function(wrap_pyfunction!(model_api_name, m)?)?;
    m.add_function(wrap_pyfunction!(model_named_operation, m)?)?;
    m.add_function(wrap_pyfunction!(model_catalog_ids, m)?)
}
