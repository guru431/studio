//! Параметры инструментов разделов, защищённые материалы и выдача результата.
use super::{Dict, List, Obj, Task, Value, db};
use crate::arguments::{check_bounds, media_arguments, restrict_tools, select_model};
use crate::catalog::uploaded_artifact;
use crate::integration_flows::mcp_section_status;
use crate::mcp_activity::mcp_trash_gallery;
use crate::mcp_catalog_state::{mcp_catalog_offers, mcp_model_selection};
use crate::mcp_permissions::{mcp_create_ticket, mcp_redeem_ticket, mcp_repeat_target};
use crate::mcp_section_media::mcp_media_target;
use crate::mcp_source_rules::{mcp_media_header, mcp_read_restriction, mcp_section_names};
use crate::mcp_store::mcp_history_listing;
use crate::mcp_work::mcp_present_files;
use crate::preferences::media_source;
use crate::result_files::present_files;
use crate::schema::{field_limits, fit_chat_text, model_catalog};
use crate::tool_policy::contract_path;
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyTuple};

fn limits(py: Python<'_>) -> PyResult<(usize, usize, usize)> {
    let app = py.import("mcp_sections")?;
    Ok((
        app.getattr("LIMIT_MAX")?.extract()?,
        app.getattr("ENUM_MAX")?.extract()?,
        app.getattr("ENUM_TEXT")?.extract()?,
    ))
}

fn checked<T>(py: Python<'_>, value: PyResult<T>) -> PyResult<T> {
    match value {
        Err(err) if err.is_instance_of::<PyValueError>(py) => Err(PyErr::from_value(
            py.import("mcp_client")?
                .call_method1("refused", (err.value(py).str()?, "invalid", 422))?,
        )),
        result => result,
    }
}

#[pyfunction]
fn mcp_section_choices<'py>(section: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = section.py();
    mcp_section_names(
        section,
        &py.import("mcp_sections")?.getattr("TOOLS")?,
        &py.import("mcp_client")?.getattr("refused")?,
    )
}

#[pyfunction]
fn mcp_supported_tools<'py>(
    section: &str,
    tools: &Obj<'py>,
    uid: Obj<'py>,
    sid: Obj<'py>,
    item: Obj<'py>,
) -> PyResult<List<'py>> {
    let py = tools.py();
    let app = py.import("mcp_sections")?;
    let sources = py.import("mcp_sources")?;
    let fields = app
        .getattr("FILE_FIELDS")?
        .call_method1("get", (section, PyDict::new(py)))?;
    let options = (
        app.getattr("TOOLS")?.get_item(section)?,
        fields,
        app.getattr("PHOTO_EDIT_TOOLS")?,
    );
    let checks = (
        py.import("cleaner_route")?.getattr("web_only")?,
        sources.getattr("policy")?,
        py.import("access")?.getattr("tool_allowed")?,
        sources.getattr("effective")?,
    );
    mcp_catalog_offers(
        section,
        tools,
        (uid, sid, item),
        options,
        &app.getattr("TRANSCRIBE_PART_MAX")?,
        checks,
    )
}

#[pyfunction]
fn mcp_available_models<'py>(payload: &Obj<'py>) -> PyResult<Dict<'py>> {
    let py = payload.py();
    let app = py.import("mcp_sections")?;
    model_catalog(
        py,
        payload,
        app.getattr("MODEL_ID_MAX")?.extract()?,
        app.getattr("MODEL_CHOICES_MAX")?.extract()?,
    )
}

#[pyfunction]
fn mcp_section_model_filter<'py>(sid: &Obj<'py>, section: &Obj<'py>) -> PyResult<Option<Obj<'py>>> {
    mcp_model_selection(&db(sid.py())?, sid, section)
}

#[pyfunction]
fn mcp_restrict_tools<'py>(tools: &List<'py>, chosen: &Obj<'py>) -> PyResult<List<'py>> {
    let app = tools.py().import("mcp_sections")?;
    restrict_tools(
        tools,
        chosen,
        app.getattr("MODEL_ID_MAX")?.extract()?,
        app.getattr("MODEL_CHOICES_MAX")?.extract()?,
    )
}

#[pyfunction]
fn mcp_require_model_argument(tool: &Dict<'_>, args: &Dict<'_>) -> PyResult<()> {
    checked(tool.py(), select_model(tool, args))
}

#[pyfunction]
fn mcp_require_chat_policy(py: Python<'_>) -> PyResult<()> {
    if py
        .import("cleaner_route")?
        .call_method0("forced")?
        .is_truthy()?
    {
        return Err(PyErr::from_value(py.import("mcp_client")?.call_method1(
            "refused",
            (
                "Ответы через MCP недоступны при обязательном Cleaner",
                "cleaner_forced",
            ),
        )?));
    }
    Ok(())
}

#[pyfunction]
fn mcp_fit_messages<'py>(
    messages: &List<'py>,
    layout: (Option<i64>, Option<usize>, usize),
) -> PyResult<List<'py>> {
    let py = messages.py();
    if let Some(fitted) = fit_chat_text(py, messages, layout)? {
        return Ok(fitted);
    }
    Err(PyErr::from_value(py.import("mcp_client")?.call_method1(
        "refused",
        (
            "Текст сообщения превышает предел схемы модели MCP",
            "too_large",
            413,
        ),
    )?))
}

#[pyfunction]
fn mcp_read_media_source<'py>(request: &Obj<'py>) -> PyResult<Option<Obj<'py>>> {
    let py = request.py();
    let app = py.import("mcp_sections")?;
    mcp_media_header(
        &request
            .getattr("headers")?
            .call_method1("get", ("x-studio-mcp",))?,
        app.getattr("PARAMS_MAX")?.extract()?,
        &app.getattr("unquote")?,
        &app.getattr("MediaSource")?.getattr("model_validate_json")?,
        &app.getattr("ValidationError")?,
        &py.import("mcp_client")?.getattr("refused")?,
    )
}

#[pyfunction]
#[pyo3(signature=(uid, section, source, *, tool=None, args=None))]
fn mcp_checked_media_source<'py>(
    uid: i64,
    section: &Obj<'py>,
    source: &Dict<'py>,
    tool: Option<Obj<'py>>,
    args: Option<Obj<'py>>,
) -> PyResult<Obj<'py>> {
    let py = source.py();
    let app = py.import("mcp_sections")?;
    let mcp = py.import("mcp_client")?;
    let checks = (
        app.getattr("section_tools")?,
        py.import("access")?.getattr("tool_allowed")?,
        py.import("mcp_sources")?.getattr("stamp")?,
        mcp.getattr("has_url")?,
    );
    let invocation = (
        tool.into_bound_py_any(py)?,
        args.into_bound_py_any(py)?,
        app.getattr("selected_model_argument")?,
    );
    mcp_media_target(uid, section, source, mcp.as_any(), checks, invocation)
}

#[pyfunction]
fn mcp_public_media_source<'py>(raw: &Obj<'py>) -> PyResult<Option<Dict<'py>>> {
    if !raw.is_truthy()? {
        return Ok(None);
    }
    let protected = raw
        .py()
        .import("protected_policy")?
        .call_method1("source", (raw,))?
        .extract()?;
    media_source(raw, protected).map(Some)
}

fn protected_source(py: Python<'_>) -> PyResult<()> {
    Err(PyErr::from_value(py.import("mcp_client")?.call_method1(
        "refused",
        ("Защищённый источник MCP", "protected"),
    )?))
}

#[pyfunction]
fn mcp_require_media_share(row: &Obj<'_>) -> PyResult<()> {
    let py = row.py();
    if py
        .import("protected_policy")?
        .call_method1("source", (row.get_item("mcp_source")?,))?
        .is_truthy()?
    {
        return protected_source(py);
    }
    Ok(())
}

#[pyfunction]
#[pyo3(signature=(uid, table, record_id, target, *media_ids))]
fn mcp_require_repeat_target<'py>(
    uid: i64,
    table: &Obj<'py>,
    record_id: &Obj<'py>,
    target: &Obj<'py>,
    media_ids: Bound<'py, PyTuple>,
) -> PyResult<()> {
    let py = table.py();
    if !mcp_repeat_target(
        uid,
        table,
        record_id,
        target,
        media_ids.as_any(),
        py.import("protected_policy")?.as_any(),
        &py.import("mcp_client")?.getattr("row")?,
    )? {
        return protected_source(py);
    }
    Ok(())
}

#[pyfunction]
#[pyo3(signature=(session,section,kind,*payload))]
fn mcp_issue_ticket<'py>(
    session: &Obj<'py>,
    section: &Obj<'py>,
    kind: &Obj<'py>,
    payload: Bound<'py, PyTuple>,
) -> PyResult<Obj<'py>> {
    let py = session.py();
    let security = py.import("security")?;
    let codecs = (security.getattr("encrypt")?, security.getattr("digest")?);
    mcp_create_ticket(
        session,
        section,
        kind,
        payload.as_any(),
        codecs,
        &py.import("clock")?.getattr("NOW")?,
    )
}

#[pyfunction]
fn mcp_use_ticket<'py>(
    request: &Obj<'py>,
    section: &Obj<'py>,
    encoded: &Obj<'py>,
    kind: &Obj<'py>,
) -> PyResult<(Obj<'py>, Obj<'py>)> {
    let py = request.py();
    let app = py.import("mcp_sections")?;
    let security = py.import("security")?;
    let codecs = (
        security.getattr("decrypt")?,
        security.getattr("digest")?,
        app.getattr("InvalidToken")?,
    );
    let clock = (
        py.import("clock")?.getattr("NOW")?,
        app.getattr("TICKET_AGE")?,
    );
    mcp_redeem_ticket(
        request,
        section,
        encoded,
        kind,
        clock,
        codecs,
        py.import("mcp_client")?.as_any(),
    )
}

#[pyfunction]
fn mcp_result_card<'py>(
    session: &Obj<'py>,
    section: &str,
    result: &Dict<'py>,
) -> PyResult<Dict<'py>> {
    let py = session.py();
    let app = py.import("mcp_sections")?;
    let (text, files, downloads) = present_files(
        result,
        section == "jobs",
        &app.getattr("INLINE_MIME")?,
        &app.getattr("TICKET_MIME")?,
    )?;
    let ticket = py.import("functools")?.call_method1(
        "partial",
        (app.getattr("ticket")?, session, section, "file"),
    )?;
    mcp_present_files(
        &text.into_bound_py_any(py)?,
        &files,
        &downloads.into_bound_py_any(py)?,
        section,
        &ticket,
    )
}

#[pyfunction]
fn mcp_media_parameters<'py>(
    section: &str,
    tool: &Dict<'py>,
    values: &Dict<'py>,
    supplied: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let py = tool.py();
    checked(
        py,
        media_arguments(section, tool, values, supplied, limits(py)?),
    )
}

#[pyfunction]
fn mcp_require_artifact<'py>(reply: &Obj<'py>) -> PyResult<Dict<'py>> {
    if let Some(item) = uploaded_artifact(reply)? {
        return Ok(item);
    }
    Err(PyErr::from_value(
        reply
            .py()
            .import("mcp_client")?
            .call_method1("refused", ("MCP не вернул идентификатор файла",))?,
    ))
}

#[pyfunction]
fn mcp_upload_file(
    session: Value,
    kind: Value,
    file: Value,
    named: bool,
    original_size: bool,
    transfer: Value,
) -> Task {
    Task::new(move |io| async move {
        let prepared = io
            .wait(|py| {
                let options = obj!(py, "named"=>named, "original_size"=>original_size);
                py.import("mcp_sections")?.call_method(
                    "prepare_upload",
                    (&session, kind, file),
                    Some(&options),
                )
            })
            .await?;
        let uploaded = io
            .wait(|py| {
                let (data, mime, name) = prepared.extract::<(Value, Value, Value)>(py)?;
                py.import("mcp_sections")?.call_method(
                    "upload_artifact",
                    (session, data, mime, name),
                    Some(&obj!(py, "transfer"=>transfer)),
                )
            })
            .await?;
        Python::attach(|py| uploaded.bind(py).get_item("id").map(Bound::unbind))
    })
}

#[pyfunction]
fn mcp_field_limits<'py>(prop: &Obj<'py>) -> PyResult<Option<Dict<'py>>> {
    let py = prop.py();
    let (maximum, count, text) = limits(py)?;
    field_limits(py, prop, maximum as f64, count, text)
}

#[pyfunction]
fn mcp_check_bounds(tool: &Dict<'_>, args: &Dict<'_>) -> PyResult<()> {
    let py = tool.py();
    checked(py, check_bounds(tool, args, limits(py)?))
}

#[pyfunction]
fn mcp_check_read_source(uid: &Obj<'_>, origin: &Obj<'_>, url: &Obj<'_>) -> PyResult<()> {
    let py = uid.py();
    if let Some(issue) = mcp_read_restriction(
        uid,
        origin,
        url,
        &py.import("speeches")?.getattr("read_restriction")?,
        &py.import("cleaner_route")?.getattr("is_external_url")?,
    )? {
        return Err(PyErr::from_value(
            py.import("mcp_sections")?
                .call_method1("HTTPException", (409, issue))?,
        ));
    }
    Ok(())
}

#[pyfunction]
fn mcp_view_job_status<'py>(
    section: &Obj<'py>,
    body: &Obj<'py>,
    request: &Obj<'py>,
) -> PyResult<Task> {
    let app = section.py().import("mcp_sections")?;
    app.call_method1("section_tools", (section,))?;
    let (session, [job]): (Value, [Value; 1]) = app
        .call_method1("redeem", (request, section, body.getattr("ticket")?, "job"))?
        .extract()?;
    Ok(mcp_section_status(session, section.clone().unbind(), job))
}

#[pyfunction]
fn mcp_view_history<'py>(
    uid: &Obj<'py>,
    section: &str,
    before: &Obj<'py>,
    without_clips: bool,
) -> PyResult<Dict<'py>> {
    let py = uid.py();
    let app = py.import("mcp_sections")?;
    let options = (
        app.getattr("VIDEO_TOOLS")?,
        py.import("images")?
            .getattr("MCP_PHOTO_RESULT")?
            .extract()?,
        app.getattr("HISTORY_PAGE")?.extract()?,
    );
    let checks = (
        app.getattr("section_tools")?,
        py.import("mcp_client")?.getattr("refused")?,
    );
    mcp_history_listing(
        &db(py)?,
        uid,
        section,
        before,
        without_clips,
        options,
        checks,
    )
}

#[pyfunction]
#[pyo3(signature=(row, section, *, source_id=None))]
fn mcp_recycle_gallery<'py>(
    row: &Obj<'py>,
    section: &Obj<'py>,
    source_id: Option<Obj<'py>>,
) -> PyResult<()> {
    let py = row.py();
    let app = py.import("mcp_sections")?;
    if !mcp_trash_gallery(
        &db(py)?,
        row,
        section,
        &source_id.into_bound_py_any(py)?,
        &app.getattr("GALLERY_ACTIVE")?,
        &py.import("clock")?.getattr("NOW")?,
    )? {
        let detail = obj!(py, "code"=>"running", "message"=>"сначала отмените");
        return Err(PyErr::from_value(
            app.call_method1("HTTPException", (409, detail))?,
        ));
    }
    Ok(())
}

#[pyfunction]
fn mcp_contract_endpoint<'py>(session: &Obj<'py>, path: &str) -> PyResult<Obj<'py>> {
    let py = session.py();
    let raw = contract_path(py, path)?;
    let url = session.getattr("url")?;
    py.import("mcp_client")?
        .call_method1("require_destination", (&url,))?;
    py.import("httpx")?
        .call_method1("URL", (url,))?
        .call_method("copy_with", (), Some(&obj!(py,"raw_path"=>raw)))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(mcp_section_choices, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_supported_tools, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_available_models, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_section_model_filter, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_restrict_tools, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_require_model_argument, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_require_chat_policy, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_fit_messages, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_read_media_source, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_checked_media_source, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_public_media_source, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_require_media_share, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_require_repeat_target, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_issue_ticket, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_use_ticket, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_result_card, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_media_parameters, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_require_artifact, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_upload_file, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_field_limits, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_check_bounds, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_check_read_source, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_view_job_status, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_view_history, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_recycle_gallery, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_contract_endpoint, m)?)
}
