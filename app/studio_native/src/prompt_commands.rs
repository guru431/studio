//! Публикация шаблона и операции локального каталога.
use crate::agent_json::json_bytes;
use crate::assets::effective_prompt;
use crate::prompt_editions::{prompt_publish, prompt_read, version_files};
use crate::prompt_rules::{prompt_fields, prompt_history};
use crate::sqlite::Obj;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyString};
use std::path::PathBuf;
type Dict<'py> = Bound<'py, PyDict>;
type Readers<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);

#[pyfunction]
pub(super) fn prompt_save<'py>(
    name: &str,
    value: &Obj<'py>,
    rules: &Dict<'py>,
    directory: &Obj<'py>,
    parse: &Obj<'py>,
    token: &Obj<'py>,
) -> PyResult<String> {
    let py = value.py();
    if !value.is_none() {
        let (allowed, required) = rules.as_any().get_item(name)?.extract()?;
        effective_prompt(value, allowed, required, parse)?;
    }
    let folder = directory.call0()?;
    folder.call_method(
        "mkdir",
        (),
        Some(&obj!(py,"mode"=>0o700,"parents"=>true,"exist_ok"=>true)),
    )?;
    let root = folder.extract::<PathBuf>()?;
    let (_, next) = py.detach(|| prompt_history(version_files(&root, name)))?;
    let content = json_bytes(value, false, false, None, true)?;
    prompt_publish(
        root,
        name,
        &next,
        content.as_bytes(),
        token.call1((8,))?.extract()?,
        rules,
    )?;
    Ok(next)
}

#[pyfunction]
pub(super) fn prompt_command<'py>(
    args: &Obj<'py>,
    rules: &Dict<'py>,
    directory: &Obj<'py>,
    handlers: Readers<'py>,
) -> PyResult<Vec<String>> {
    let py = args.py();
    let (save, stdin, error) = handlers;
    let action = args.getattr("action")?.extract::<String>()?;
    if action == "list" {
        return rules
            .iter()
            .map(|(key, spec)| {
                let (fields, required) = spec.extract()?;
                Ok(format!("{key} {}", prompt_fields(fields, required)))
            })
            .collect();
    }
    let key = args.getattr("name")?;
    let version = args.getattr("version")?;
    if !key.is_truthy()?
        || (matches!(action.as_str(), "restore" | "diff") && !version.is_truthy()?)
    {
        error.call1(("specify name and required version",))?;
        return Ok(vec![]);
    }
    let name = key.extract::<&str>()?;
    let none = py.None().into_bound(py);
    let read = |v: &Obj<'py>| -> PyResult<_> {
        Ok(prompt_read(name, v, rules, directory)?.unwrap_or_else(|| none.clone()))
    };
    let text = |v: &Obj<'py>| -> PyResult<_> {
        let value = read(v)?;
        Ok(if value.is_truthy()? {
            value
        } else {
            PyString::new(py, "").into_any()
        })
    };
    let single = match action.as_str() {
        "history" => {
            let root = directory.call0()?.extract::<PathBuf>()?;
            return py
                .detach(|| prompt_history(version_files(&root, name)))
                .map(|x| x.0);
        }
        "show" => text(&version)?.str()?.extract()?,
        "diff" => {
            let previous = text(&version)?.call_method1("splitlines", (true,))?;
            let active = text(&none)?.call_method1("splitlines", (true,))?;
            let diff = py
                .import("difflib")?
                .call_method1("unified_diff", (previous, active, version, "current"))?;
            PyString::new(py, "")
                .call_method1("join", (diff,))?
                .extract()?
        }
        _ => {
            let value = match action.as_str() {
                "restore" => read(&version)?,
                "set" => stdin
                    .getattr("buffer")?
                    .call_method1("read", (64001,))?
                    .call_method1("decode", ("utf-8-sig",))?,
                _ => none,
            };
            save.call1((name, value))?.extract()?
        }
    };
    Ok(vec![single])
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(prompt_save, m)?)?;
    m.add_function(wrap_pyfunction!(prompt_command, m)?)?;
    Ok(())
}
