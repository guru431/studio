//! Правила и версии системных подсказок, пресеты личной библиотеки.
use super::{Dict, List, db, or_none, uid};
use crate::conversation_services::settings::{
    chat_preset_remove, chat_preset_save, chat_prompt_text,
};
use crate::prompt_commands::{prompt_command, prompt_save};
use crate::prompt_editions::{prompt_read, prompt_version_files};
use crate::provider_validation::provider_saved_presets;
use crate::sqlite::Obj;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyTuple};

#[pyfunction]
fn chat_prompt_rules(py: Python<'_>) -> PyResult<(Dict<'_>, Bound<'_, PyTuple>)> {
    let rules = PyDict::new(py);
    let mut public = Vec::new();
    let mut add =
        |name: &'static str, allowed: &[&str], required: &[&str], visible: bool| -> PyResult<()> {
            rules.set_item(
                name,
                (PyTuple::new(py, allowed)?, PyTuple::new(py, required)?),
            )?;
            if visible {
                public.push(name);
            }
            Ok(())
        };
    for name in [
        "image_prompt",
        "image_prompt_snofs",
        "image_prompt_chroma",
        "image_prompt_fineview",
    ] {
        add(name, &[], &[], true)?;
    }
    add("video_prompt", &["framing", "light", "seconds"], &[], false)?;
    add("dub_shorten_system", &[], &[], false)?;
    add(
        "dub_shorten_task",
        &["max_chars", "length", "text"],
        &["max_chars", "text"],
        false,
    )?;
    add("protocol", &[], &[], true)?;
    add("protocol_notes", &["part"], &["part"], true)?;
    add("ocr", &[], &[], false)?;
    add("translate_text", &["lang", "source"], &["lang"], false)?;
    for name in ["subs_translate", "subs_ru_hint", "kb_scenarios"] {
        add(name, &[], &[], false)?;
    }
    Ok((rules, PyTuple::new(py, public)?))
}

#[pyfunction]
fn chat_prompt_effective(name: &str, text: &Obj<'_>) -> PyResult<String> {
    let app = text.py().import("prompt_catalog")?;
    let (allowed, required) = app.getattr("RULES")?.get_item(name)?.extract()?;
    crate::assets::effective_prompt(
        text,
        allowed,
        required,
        &app.call_method0("Formatter")?.getattr("parse")?,
    )
}

#[pyfunction]
fn chat_prompt_versions<'py>(py: Python<'py>, name: &str) -> PyResult<List<'py>> {
    let app = py.import("prompt_catalog")?;
    prompt_version_files(
        name,
        app.getattr("RULES")?.cast()?,
        &app.getattr("directory")?,
    )
}

#[pyfunction]
#[pyo3(signature=(name,version=None))]
fn chat_prompt_read<'py>(
    py: Python<'py>,
    name: &str,
    version: Option<Obj<'py>>,
) -> PyResult<Option<Obj<'py>>> {
    let app = py.import("prompt_catalog")?;
    prompt_read(
        name,
        &or_none(py, version),
        app.getattr("RULES")?.cast()?,
        &app.getattr("directory")?,
    )
}

#[pyfunction]
#[pyo3(signature=(name,**values))]
fn chat_prompt_render<'py>(
    py: Python<'py>,
    name: &str,
    values: Option<Dict<'py>>,
) -> PyResult<Option<Obj<'py>>> {
    chat_prompt_text(name, &values.unwrap_or_else(|| PyDict::new(py)))
}

#[pyfunction]
fn chat_prompt_save(name: &str, value: &Obj<'_>) -> PyResult<String> {
    let app = value.py().import("prompt_catalog")?;
    prompt_save(
        name,
        value,
        app.getattr("RULES")?.cast()?,
        &app.getattr("directory")?,
        &app.call_method0("Formatter")?.getattr("parse")?,
        &app.getattr("secrets")?.getattr("token_hex")?,
    )
}

#[pyfunction]
fn chat_prompt_command<'py>(
    args: &Obj<'py>,
    stdin: Obj<'py>,
    error: Obj<'py>,
) -> PyResult<Vec<String>> {
    let app = args.py().import("prompt_catalog")?;
    let handlers = (app.getattr("save")?, stdin, error);
    prompt_command(
        args,
        app.getattr("RULES")?.cast()?,
        &app.getattr("directory")?,
        handlers,
    )
}

#[pyfunction]
fn chat_preset_items<'py>(uid: &Obj<'py>, section: &Obj<'py>) -> PyResult<List<'py>> {
    provider_saved_presets(&db(uid.py())?, uid, section)
}

#[pyfunction]
fn chat_put_preset<'py>(
    uid: i64,
    section: &str,
    name: &Obj<'py>,
    values: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    chat_preset_save(uid, section, name, values)
}

#[pyfunction]
fn chat_drop_preset<'py>(
    uid: &Obj<'py>,
    section: &Obj<'py>,
    preset_id: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    chat_preset_remove(uid, section, preset_id)
}

#[pyfunction]
fn chat_preset_rows<'py>(request: &Obj<'py>) -> PyResult<Dict<'py>> {
    let py = request.py();
    let section = py.import("presets")?.getattr("SECTION")?;
    Ok(obj!(py,"items"=>chat_preset_items(&uid(request)?,&section)?))
}

#[pyfunction]
fn chat_preset_delete<'py>(request: &Obj<'py>, preset_id: &Obj<'py>) -> PyResult<Obj<'py>> {
    let section = request.py().import("presets")?.getattr("SECTION")?;
    chat_preset_remove(&uid(request)?, &section, preset_id)
}
pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(chat_prompt_rules, m)?)?;
    m.add_function(wrap_pyfunction!(chat_prompt_effective, m)?)?;
    m.add_function(wrap_pyfunction!(chat_prompt_versions, m)?)?;
    m.add_function(wrap_pyfunction!(chat_prompt_read, m)?)?;
    m.add_function(wrap_pyfunction!(chat_prompt_render, m)?)?;
    m.add_function(wrap_pyfunction!(chat_prompt_save, m)?)?;
    m.add_function(wrap_pyfunction!(chat_prompt_command, m)?)?;
    m.add_function(wrap_pyfunction!(chat_preset_items, m)?)?;
    m.add_function(wrap_pyfunction!(chat_put_preset, m)?)?;
    m.add_function(wrap_pyfunction!(chat_drop_preset, m)?)?;
    m.add_function(wrap_pyfunction!(chat_preset_rows, m)?)?;
    m.add_function(wrap_pyfunction!(chat_preset_delete, m)?)?;
    Ok(())
}
