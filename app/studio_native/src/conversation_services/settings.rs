//! Профили подключений, личные пресеты и разрешённые переопределения подсказок.
use super::library::read_form;
use super::{db, new_id, uid};
use crate::async_task::{Task, Value};
use crate::chat_submission::rejected;
use crate::diagnostics::profile_refusal;
use crate::generation::rejected_param;
use crate::history_sources::provider_remove_preset;
use crate::prompt_editions::{prompt_public, prompt_render};
use crate::provider_checks::provider_profile_document;
use crate::provider_validation::provider_write_preset;
use crate::sqlite::Obj;
use crate::tool_policy::profile_tool_count;
use pyo3::exceptions::{PyKeyError, PyOSError, PyRecursionError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PySlice};

type Dict<'py> = Bound<'py, PyDict>;

#[pyfunction]
fn chat_profile<'py>(owner: &Obj<'py>, id: &Obj<'py>, body: &Obj<'py>) -> PyResult<Dict<'py>> {
    let py = owner.py();
    let app = py.import("profiles")?;
    let conn =
        app.getattr("connections")?
            .call_method("get", (owner, id), Some(&obj!(py,"own"=>true)))?;
    if conn.getattr("cleaner")?.is_truthy()? {
        return Err(rejected(
            &app,
            422,
            "cleaner",
            "у подключения Cleaner профиля нет",
        )?);
    }
    let view = provider_profile_document(
        &db(py)?,
        &conn,
        body,
        &app.getattr("clock")?.getattr("NOW")?,
        &app.getattr("capabilities")?.getattr("profile")?,
    )?;
    if !body.is_none() {
        app.getattr("log")?.call_method1(
            "info",
            ("подключение %d: профиль сохранён", conn.getattr("id")?),
        )?;
    }
    Ok(view)
}

#[pyfunction]
fn chat_profile_capacity<'py>(
    conn: &Obj<'py>,
    model: &Obj<'py>,
    tools: bool,
) -> PyResult<Obj<'py>> {
    let py = conn.py();
    let app = py.import("profiles")?;
    let values = app.call_method1("model_params", (conn, model))?;
    if !tools {
        return values.call_method1("get", ("max_images", app.getattr("DEFAULT_MAX_IMAGES")?));
    }
    let client = py.import("mcp_client")?;
    let saved = values.call_method1("get", ("max_tools",))?;
    profile_tool_count(
        conn,
        model,
        &saved,
        &client.getattr("LOCAL_MAX_TOOLS")?,
        &client.getattr("MAX_TOOLS")?,
        &app.getattr("sections")?.getattr("is_local")?,
    )
}

#[pyfunction]
fn chat_profile_refusal<'py>(
    text: &str,
    params: &Dict<'py>,
    sampling: &Obj<'py>,
) -> PyResult<Option<String>> {
    let py = params.py();
    let app = py.import("profiles")?;
    let name = rejected_param(text, params, app.getattr("REJECTED")?.extract()?);
    let messages = (
        app.getattr("EFFORT_REFUSED")?,
        app.getattr("SAMPLING_REFUSED")?,
        app.getattr("REFUSED")?,
    )
        .into_pyobject(py)?;
    profile_refusal(
        name.as_deref(),
        sampling,
        &app.getattr("EFFORT_PARAMS")?,
        messages.as_any(),
    )
}

#[pyfunction]
pub(crate) fn chat_preset_save<'py>(
    user: i64,
    section: &str,
    name: &Obj<'py>,
    values: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = name.py();
    let app = py.import("presets")?;
    let maximum = app.getattr("PRESETS_MAX")?.extract()?;
    let hooks = (
        app.getattr("clock")?.getattr("NOW")?,
        wrap_pyfunction!(new_id, py)?.into_any(),
    );
    let Some(item) = provider_write_preset(&db(py)?, user, section, name, values, maximum, hooks)?
    else {
        return Err(rejected(
            &app,
            409,
            "presets",
            format!("не больше {maximum} пресетов — удалите ненужные"),
        )?);
    };
    let prefix = item.get_item("id")?.get_item(PySlice::new(py, 0, 8, 1))?;
    app.getattr("log")?
        .call_method1("info", ("пресет %s сохранён", prefix))?;
    Ok(item)
}

#[pyfunction]
pub(crate) fn chat_preset_remove<'py>(
    user: &Obj<'py>,
    section: &Obj<'py>,
    id: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = user.py();
    let app = py.import("presets")?;
    if !provider_remove_preset(&db(py)?, id, user, section)?.is_truthy()? {
        return Err(rejected(&app, 404, "gone", "такого пресета нет")?);
    }
    app.call_method("Response", (), Some(&obj!(py,"status_code"=>204)))
}

#[pyfunction]
fn chat_preset_request(request: Value) -> Task {
    Task::new(move |io| async move {
        let model =
            Python::attach(|py| py.import("presets")?.getattr("PresetIn").map(Bound::unbind))?;
        let body = read_form(&io, "presets", &request, model).await?;
        Python::attach(|py| {
            let section = py.import("presets")?.getattr("SECTION")?;
            let body = body.bind(py);
            let values = body.getattr("params")?.call_method0("model_dump")?;
            chat_preset_save(
                uid(request.bind(py))?.extract()?,
                section.extract()?,
                &body.getattr("name")?,
                &values,
            )
            .map(Bound::unbind)
        })
    })
}

fn prompt_dir(py: Python<'_>) -> PyResult<Obj<'_>> {
    py.import("os")?
        .call_method1("getenv", ("STUDIO_PROMPT_DIR",))
}

#[pyfunction]
fn chat_prompt_dir(py: Python<'_>) -> PyResult<Obj<'_>> {
    let root = prompt_dir(py)?;
    if root.is_truthy()? {
        let path = py.import("pathlib")?.call_method1("Path", (root,))?;
        if path.call_method0("is_absolute")?.is_truthy()? {
            return Ok(path);
        }
    }
    Err(PyValueError::new_err(
        "set STUDIO_PROMPT_DIR to an absolute path",
    ))
}

#[pyfunction]
pub(crate) fn chat_prompt_text<'py>(name: &str, values: &Dict<'py>) -> PyResult<Option<Obj<'py>>> {
    let py = values.py();
    if !prompt_dir(py)?.is_truthy()? {
        return Ok(None);
    }
    let app = py.import("prompt_catalog")?;
    let parse = app.call_method0("Formatter")?.getattr("parse")?;
    let rules = app.getattr("RULES")?;
    match prompt_render(
        name,
        values,
        rules.cast()?,
        &app.getattr("directory")?,
        &parse,
    ) {
        Err(err)
            if err.is_instance_of::<PyOSError>(py)
                || err.is_instance_of::<PyKeyError>(py)
                || err.is_instance_of::<PyValueError>(py)
                || err.is_instance_of::<PyRecursionError>(py) =>
        {
            Ok(None)
        }
        result => result,
    }
}

#[pyfunction]
fn chat_prompt_public(py: Python<'_>) -> PyResult<Dict<'_>> {
    if !prompt_dir(py)?.is_truthy()? {
        return Ok(PyDict::new(py));
    }
    let app = py.import("prompt_catalog")?;
    prompt_public(&app.getattr("PUBLIC")?, &app.getattr("render")?)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(chat_profile, m)?)?;
    m.add_function(wrap_pyfunction!(chat_profile_capacity, m)?)?;
    m.add_function(wrap_pyfunction!(chat_profile_refusal, m)?)?;
    m.add_function(wrap_pyfunction!(chat_preset_save, m)?)?;
    m.add_function(wrap_pyfunction!(chat_preset_remove, m)?)?;
    m.add_function(wrap_pyfunction!(chat_preset_request, m)?)?;
    m.add_function(wrap_pyfunction!(chat_prompt_dir, m)?)?;
    m.add_function(wrap_pyfunction!(chat_prompt_text, m)?)?;
    m.add_function(wrap_pyfunction!(chat_prompt_public, m)?)?;
    Ok(())
}
