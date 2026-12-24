//! Карта статических зависимостей PWA и правила секций шаблонов.
use crate::text::{lines, trim};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyDict;
use regex::Regex;
use std::collections::{BTreeSet, HashSet};
use std::sync::LazyLock;

#[pyfunction]
pub fn static_imports(source: &str) -> Vec<String> {
    static IMPORT: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r#"(?m)^\s*import\s+(?:[^;]*?\s+from\s+)?['"]([^'"]+)['"]"#).unwrap()
    });
    IMPORT
        .captures_iter(source)
        .map(|m| m[1].to_owned())
        .collect()
}

#[pyfunction]
pub fn module_graph<'py>(
    directory: &Bound<'py, PyAny>,
    dependencies: &Bound<'py, PyAny>,
    sections: Vec<String>,
) -> PyResult<Bound<'py, PyDict>> {
    // Только загрузчик сервера разрешает путь и читает модули из каталога статики.
    let graph = |entries: &[&str]| -> PyResult<BTreeSet<String>> {
        let mut pending = Vec::new();
        for entry in entries.iter().rev() {
            pending.push(directory.call_method1("joinpath", (format!("{entry}.js"),))?);
        }
        let mut found = BTreeSet::new();
        while let Some(path) = pending.pop() {
            let (relative, children): (String, Vec<Bound<'_, PyAny>>) =
                dependencies.call1((path,))?.extract()?;
            if found.insert(relative) {
                pending.extend(children.into_iter().rev());
            }
        }
        Ok(found)
    };
    let shell = graph(&["app", "lock-start"])?;
    let result = PyDict::new(directory.py());
    result.set_item("shell", shell.iter().collect::<Vec<_>>())?;
    for section in sections {
        let found = graph(&[&section])?;
        result.set_item(section, found.difference(&shell).collect::<Vec<_>>())?;
    }
    Ok(result)
}

#[pyfunction]
pub fn effective_prompt(
    text: &Bound<'_, PyAny>,
    allowed: Vec<String>,
    required: Vec<String>,
    parse: &Bound<'_, PyAny>,
) -> PyResult<String> {
    let s = text
        .extract::<&str>()
        .ok()
        .filter(|s| !s.contains('\0') && s.chars().count() <= 16000)
        .ok_or_else(|| PyValueError::new_err("invalid template"))?;
    let mut enabled = true;
    let active = lines(s)
        .filter(|line| {
            if line.starts_with("## ") {
                enabled = !(line.starts_with("## [off] ") || line.starts_with("## [выкл] "));
            }
            enabled
        })
        .collect::<Vec<_>>()
        .join("\n");
    let value = trim(&active);
    let mut missing = required.into_iter().collect::<HashSet<_>>();
    // Тот же разбор скобок, который затем использует str.format.
    for field in parse.call1((value,))?.try_iter()? {
        let field = field?;
        let Some(key) = field.get_item(1)?.extract::<Option<String>>()? else {
            continue;
        };
        if !allowed.contains(&key)
            || field.get_item(2)?.is_truthy()?
            || field.get_item(3)?.is_truthy()?
        {
            return Err(PyValueError::new_err("invalid substitution"));
        }
        missing.remove(&key);
    }
    if !missing.is_empty() {
        return Err(PyValueError::new_err("missing substitution"));
    }
    Ok(value.to_owned())
}
