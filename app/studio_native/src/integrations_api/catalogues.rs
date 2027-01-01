//! Каталоги моделей, справка, параметры файлового MCP и справочников.
use super::{Dict, List, Obj, Task, Value, db};
use crate::card_snapshot::{card_mark, card_median};
use crate::directory_replies::{mts_local, reference_proxy};
use crate::file_api::file_catalog;
use crate::gateway_transport::gateway_public_ip;
use crate::guides::{guide_text, guide_topics};
use crate::help_resources::not_found;
use crate::integration_services::file_rpc_handle;
use crate::lookup_requests::mts_headers;
use crate::models::{configured_models, model_entry, named_capabilities};
use crate::owner_lists::card_samples;
use crate::queue::card_status;
use crate::record_pages::activity_minutes;
use crate::tool_models::provider_profile;
use pyo3::exceptions::{PyOSError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyString, PyTuple};

#[pyfunction]
fn model_provider_profile<'py>(conn: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = conn.py();
    let get = py.import("builtins")?.getattr("getattr")?;
    let kind = get.call1((conn, "kind", py.None()))?;
    let base = get.call1((conn, "base_url", py.None()))?;
    provider_profile(
        &conn.getattr("s06")?,
        &kind,
        &base,
        py.import("capabilities")?.getattr("PROFILES")?.cast()?,
    )
}

#[pyfunction]
fn model_capabilities_by_name<'py>(
    py: Python<'py>,
    model_id: &str,
) -> PyResult<Bound<'py, PyTuple>> {
    named_capabilities(
        py,
        model_id,
        py.import("capabilities")?
            .getattr("NAME_RULES")?
            .extract()?,
    )
}

#[pyfunction]
fn model_catalog_entry<'py>(raw: &Obj<'py>) -> PyResult<Option<Dict<'py>>> {
    let py = raw.py();
    let app = py.import("capabilities")?;
    model_entry(
        py,
        raw,
        app.getattr("ID_MAX")?.extract()?,
        py.import("connections")?
            .getattr("CONTEXT_FIELDS")?
            .extract()?,
        app.getattr("NAME_RULES")?.extract()?,
    )
}

#[pyfunction]
fn model_capability_list<'py>(
    conn: &Obj<'py>,
    listed: &List<'py>,
    slot_ids: Option<Vec<String>>,
    limit: usize,
) -> PyResult<List<'py>> {
    configured_models(
        conn.py(),
        conn.getattr("model_options")?.cast()?,
        listed,
        slot_ids,
        limit,
    )
}

#[pyfunction]
fn card_recent_rows<'py>(
    table: &str,
    column: Option<&str>,
    model: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = model.py();
    card_samples(
        &db(py)?,
        table,
        column,
        model,
        &py.import("card")?.getattr("RECENT")?,
    )
}

#[pyfunction]
fn card_typical_time(kind: &Obj<'_>, model: &Obj<'_>) -> PyResult<Option<f64>> {
    let py = kind.py();
    let app = py.import("card")?;
    card_median(
        kind,
        model,
        app.getattr("HISTORY")?.cast()?,
        app.getattr("TYPICAL")?.cast()?,
        &py.import("clock")?.getattr("NOW")?,
        app.getattr("TYPICAL_SEC")?.extract()?,
        &app.getattr("_recent")?,
    )
}

#[pyfunction]
fn card_minutes_left(entry: &Obj<'_>) -> PyResult<Option<u64>> {
    let py = entry.py();
    let typical = py
        .import("card")?
        .call_method1("typical", (entry.getattr("kind")?, entry.getattr("model")?))?;
    if typical.is_none() {
        return Ok(None);
    }
    Ok(activity_minutes(
        typical.extract()?,
        py.import("clock")?.call_method0("NOW")?.extract()?,
        entry.getattr("since")?.extract()?,
    ))
}

#[pyfunction]
fn card_queue_status(py: Python<'_>) -> PyResult<Dict<'_>> {
    let app = py.import("card")?;
    card_status(&app.call_method0("_entries")?, &app.getattr("_minutes")?)
}

#[pyfunction]
fn card_forget_tick(tick: &Obj<'_>) -> PyResult<()> {
    let py = tick.py();
    let app = py.import("card")?;
    if app.getattr("_TICK")?.is(tick) {
        app.setattr("_TICK", py.None())?;
    }
    Ok(())
}

#[pyfunction]
fn card_mark_job<'py>(item: Dict<'py>, section: &Obj<'py>, row: &Obj<'py>) -> PyResult<Dict<'py>> {
    let info = item.py().import("card")?.getattr("info")?;
    card_mark(item, section, row, &info)
}

#[pyfunction]
fn help_plain_links(py: Python<'_>, text: &str) -> String {
    guide_text(py, text, false)
}

#[pyfunction]
fn help_studio_text(py: Python<'_>, text: &str) -> String {
    guide_text(py, text, true)
}

fn read(path: &Obj<'_>) -> PyResult<String> {
    path.call_method("read_text", (), Some(&obj!(path.py(),"encoding"=>"utf-8")))?
        .extract()
}

#[pyfunction]
fn help_load_guide(py: Python<'_>) -> PyResult<String> {
    let path = py.import("help")?.getattr("GUIDE")?;
    Ok(guide_text(py, &read(&path)?, true))
}

#[pyfunction]
fn help_guide(py: Python<'_>) -> PyResult<Obj<'_>> {
    let app = py.import("help")?;
    let path = app.getattr("GUIDE")?;
    let result = path
        .call_method0("stat")
        .and_then(|s| s.getattr("st_mtime_ns"))
        .and_then(|stamp| app.call_method1("_guide", (stamp,)));
    match result {
        Err(err) if err.is_instance_of::<PyOSError>(py) => Err(not_found(py)?),
        other => other,
    }
}

#[pyfunction]
fn help_load_topics<'py>(path: &Obj<'py>) -> PyResult<List<'py>> {
    guide_topics(path.py(), &read(path)?)
}

#[pyfunction]
fn file_rpc_catalogue(py: Python<'_>) -> PyResult<Vec<Dict<'_>>> {
    let app = py.import("aitools_api")?;
    let options = app
        .getattr("PdfOptions")?
        .call_method0("model_json_schema")?;
    file_catalog(
        app.getattr("FILES")?.cast()?,
        app.getattr("PDF")?.cast()?,
        options.cast()?,
    )
}

#[pyfunction]
fn file_rpc_request_body(py: Python<'_>, request: Value) -> PyResult<Task> {
    let enabled = py
        .import("os")?
        .call_method1("getenv", ("STUDIO_AITOOLS_MCP",))?;
    let origin = request
        .bind(py)
        .getattr("headers")?
        .call_method1("get", ("origin", ""))?
        .extract()?;
    let expected = py
        .import("state")?
        .getattr("CFG")?
        .getattr("origin")?
        .extract()?;
    Ok(file_rpc_handle(request, enabled.unbind(), origin, expected))
}

#[pyfunction]
fn reference_proxy_url(py: Python<'_>) -> PyResult<Obj<'_>> {
    let value = py
        .import("os")?
        .call_method1("getenv", ("STUDIO_SERVICES_PROXY", ""))?;
    reference_proxy(&value, &py.import("upstream")?.getattr("is_allowed")?)
}

#[pyfunction]
fn service_public_ip(address: &Obj<'_>) -> PyResult<bool> {
    gateway_public_ip(
        address,
        &address.py().import("ipaddress")?.getattr("ip_address")?,
    )
}

#[pyfunction]
fn mts_directory_query<'py>(
    action: &str,
    query: &Bound<'py, PyString>,
) -> PyResult<Option<Dict<'py>>> {
    mts_local(action, query, query.py().import("mts_codes")?.as_any())
}

#[pyfunction]
fn mts_query_headers<'py>(action: &str, q: &Obj<'py>) -> PyResult<Dict<'py>> {
    let py = q.py();
    match mts_headers(py, action, q.getattr("number")?.extract()?) {
        Err(err) if err.is_instance_of::<PyValueError>(py) => {
            let detail = obj!(py, "code"=>"reference","message"=>err.value(py).str()?);
            Err(PyErr::from_value(
                py.import("mts_tools")?
                    .call_method1("HTTPException", (422, detail))?,
            ))
        }
        result => result,
    }
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(model_provider_profile, m)?)?;
    m.add_function(wrap_pyfunction!(model_capabilities_by_name, m)?)?;
    m.add_function(wrap_pyfunction!(model_catalog_entry, m)?)?;
    m.add_function(wrap_pyfunction!(model_capability_list, m)?)?;
    m.add_function(wrap_pyfunction!(card_recent_rows, m)?)?;
    m.add_function(wrap_pyfunction!(card_typical_time, m)?)?;
    m.add_function(wrap_pyfunction!(card_minutes_left, m)?)?;
    m.add_function(wrap_pyfunction!(card_queue_status, m)?)?;
    m.add_function(wrap_pyfunction!(card_forget_tick, m)?)?;
    m.add_function(wrap_pyfunction!(card_mark_job, m)?)?;
    m.add_function(wrap_pyfunction!(help_plain_links, m)?)?;
    m.add_function(wrap_pyfunction!(help_studio_text, m)?)?;
    m.add_function(wrap_pyfunction!(help_load_guide, m)?)?;
    m.add_function(wrap_pyfunction!(help_guide, m)?)?;
    m.add_function(wrap_pyfunction!(help_load_topics, m)?)?;
    m.add_function(wrap_pyfunction!(file_rpc_catalogue, m)?)?;
    m.add_function(wrap_pyfunction!(file_rpc_request_body, m)?)?;
    m.add_function(wrap_pyfunction!(reference_proxy_url, m)?)?;
    m.add_function(wrap_pyfunction!(service_public_ip, m)?)?;
    m.add_function(wrap_pyfunction!(mts_directory_query, m)?)?;
    m.add_function(wrap_pyfunction!(mts_query_headers, m)?)
}
