//! Снимок версии, статические импорты и шаблоны из одного набора байтов.
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict};
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;

use crate::http_views::static_entry;
use crate::prompt_rules::static_targets;
use pyo3::exceptions::PyValueError;
use sha2::{Digest, Sha256};
use std::collections::{BTreeSet, HashMap};

#[pyfunction]
fn static_snapshot<'py>(entries: &Value<'py>, guess: &Value<'py>) -> PyResult<(String, Dict<'py>)> {
    let out = PyDict::new(entries.py());
    let mut digest = Sha256::new();
    for row in entries.try_iter()? {
        let row = row?;
        let path = row.get_item(0)?;
        let name = path.extract::<&str>()?;
        let bytes = row.get_item(1)?;
        let raw = bytes.cast::<PyBytes>()?;
        digest.update(name.as_bytes());
        digest.update([0]);
        digest.update(raw.as_bytes());
        let kind = if name.ends_with(".js") || name.ends_with(".mjs") {
            Some("text/javascript".to_owned())
        } else {
            guess
                .call1((name,))?
                .get_item(0)?
                .extract::<Option<String>>()?
        };
        out.set_item(name, static_entry(raw, kind.as_deref())?)?;
    }
    Ok((format!("{:x}", digest.finalize())[..12].to_owned(), out))
}

#[pyfunction]
fn snapshot_text(assets: &Dict<'_>, name: &str) -> PyResult<String> {
    let record = assets.as_any().get_item(name)?;
    let raw = record.get_item(0)?;
    let source = std::str::from_utf8(raw.extract::<&[u8]>()?)?;
    Ok(source.replace("\r\n", "\n").replace('\r', "\n"))
}

fn invalid() -> PyErr {
    PyValueError::new_err("Invalid local module dependency")
}

// Разрешаем импорты в пространстве имён снимка, без повторного чтения дерева
// после возможной смены каталога при выкладке.
fn child_path(parent: &str, absolute: bool, target: &str) -> PyResult<String> {
    if target.starts_with('/') {
        return Err(invalid());
    }
    let mut parts = Vec::new();
    if !absolute {
        parts.extend(parent.split('/'));
        parts.pop();
    }
    for part in target.split('/') {
        match part {
            "" | "." => {}
            ".." => {
                parts.pop().ok_or_else(invalid)?;
            }
            _ => parts.push(part),
        }
    }
    Ok(parts.join("/"))
}

#[pyfunction]
fn snapshot_preloads<'py>(assets: &Dict<'py>, sections: Vec<String>) -> PyResult<Dict<'py>> {
    let mut cache = HashMap::<String, Vec<String>>::new();
    let mut visit = |entries: &[&str]| -> PyResult<BTreeSet<String>> {
        let mut pending = entries
            .iter()
            .map(|name| format!("js/{name}.js"))
            .collect::<Vec<_>>();
        let mut found = BTreeSet::new();
        while let Some(name) = pending.pop() {
            if !found.insert(name.clone()) {
                continue;
            }
            if let Some(children) = cache.get(&name) {
                pending.extend(children.iter().cloned());
                continue;
            }
            if !assets.contains(&name)? {
                return Err(invalid());
            }
            let source = snapshot_text(assets, &name)?;
            let children = static_targets(&source)
                .into_iter()
                .map(|(absolute, target)| child_path(&name, absolute, &target))
                .collect::<PyResult<Vec<_>>>()?;
            pending.extend(children.iter().cloned());
            cache.insert(name, children);
        }
        Ok(found)
    };
    let shell = visit(&["app", "lock-start"])?;
    let out = PyDict::new(assets.py());
    out.set_item("shell", shell.iter().collect::<Vec<_>>())?;
    for name in sections {
        let group = visit(&[&name])?;
        out.set_item(name, group.difference(&shell).collect::<Vec<_>>())?;
    }
    out.set_item(
        "markdown",
        vec![
            "vendor/marked.min.js",
            "vendor/purify.min.js",
            "vendor/highlight.min.js",
        ],
    )?;
    Ok(out)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(static_snapshot, m)?)?;
    m.add_function(wrap_pyfunction!(snapshot_text, m)?)?;
    m.add_function(wrap_pyfunction!(snapshot_preloads, m)?)?;
    Ok(())
}
