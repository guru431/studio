//! Чтение и публикация редакций серверных шаблонов. Работа с диском выполняется без GIL.
use crate::{
    agent_json::decode_str,
    assets::effective_prompt,
    prompt_rules::{prompt_version, valid_version},
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};
use std::fs::{self, File, OpenOptions};
use std::io::{self, Read, Write};
use std::path::{Path, PathBuf};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;

pub(super) fn version_files(root: &Path, name: &str) -> Vec<String> {
    let Ok(files) = fs::read_dir(root) else {
        return Vec::new();
    };
    let mut paths = Vec::new();
    let matches = |a: &str, b: &str| {
        if cfg!(windows) {
            a.eq_ignore_ascii_case(b)
        } else {
            a == b
        }
    };
    for entry in files.flatten() {
        let Ok(file) = entry.file_name().into_string() else {
            continue;
        };
        let Some((template, rest)) = file.split_once('.') else {
            continue;
        };
        let Some((version, ext)) = rest.split_once('.') else {
            continue;
        };
        if matches(template, name) && valid_version(version) && matches(ext, "json") {
            paths.push(file);
        }
    }
    if cfg!(windows) {
        paths.sort_by_key(|s| s.to_ascii_lowercase());
    } else {
        paths.sort();
    }
    paths
}

#[pyfunction]
pub(super) fn prompt_version_files<'py>(
    name: &str,
    rules: &Dict<'py>,
    directory: &Value<'py>,
) -> PyResult<Bound<'py, PyList>> {
    if !rules.contains(name)? {
        return Err(PyValueError::new_err("unknown template"));
    }
    let root = directory.call0()?;
    let path = root.extract::<PathBuf>()?;
    let files = root.py().detach(|| version_files(&path, name));
    let out = PyList::empty(root.py());
    for file in files {
        out.append(root.call_method1("joinpath", (file,))?)?;
    }
    Ok(out)
}

fn read_version(path: &Path, optional: bool) -> PyResult<Option<String>> {
    if optional && !path.exists() {
        return Ok(None);
    }
    let meta = fs::symlink_metadata(path)?;
    if meta.is_symlink() || meta.len() > 100_000 {
        return Err(PyValueError::new_err("invalid file"));
    }
    let mut bytes = Vec::with_capacity(meta.len() as usize);
    File::open(path)?.take(100_001).read_to_end(&mut bytes)?;
    if bytes.len() > 100_000 {
        return Err(PyValueError::new_err("invalid file"));
    }
    String::from_utf8(bytes)
        .map(Some)
        .map_err(|_| PyValueError::new_err("invalid file"))
}

#[pyfunction]
pub(super) fn prompt_read<'py>(
    name: &str,
    version: &Value<'py>,
    rules: &Dict<'py>,
    directory: &Value<'py>,
) -> PyResult<Option<Value<'py>>> {
    if !rules.contains(name)? {
        return Err(PyValueError::new_err("invalid version"));
    }
    let revision = prompt_version(version)?;
    let path = directory
        .call0()?
        .extract::<PathBuf>()?
        .join(format!("{name}.{revision}.json"));
    let optional = version.is_none();
    let py = version.py();
    let value = py.detach(|| read_version(&path, optional))?;
    value.map(|s| decode_str(py, &s)).transpose()
}

#[pyfunction]
pub(super) fn prompt_render<'py>(
    name: &str,
    values: &Dict<'py>,
    rules: &Dict<'py>,
    directory: &Value<'py>,
    parse: &Value<'py>,
) -> PyResult<Option<Value<'py>>> {
    let py = rules.py();
    let Some(text) = prompt_read(name, &py.None().into_bound(py), rules, directory)? else {
        return Ok(None);
    };
    if text.is_none() {
        return Ok(None);
    }
    let (allowed, required) = rules.as_any().get_item(name)?.extract()?;
    let template = effective_prompt(&text, allowed, required, parse)?;
    PyString::new(py, &template)
        .call_method("format", (), Some(values))
        .map(Some)
}

#[pyfunction]
pub(super) fn prompt_public<'py>(names: &Value<'py>, render: &Value<'py>) -> PyResult<Dict<'py>> {
    let py = names.py();
    let prompts = PyDict::new(py);
    let params = obj!(py,"part"=>"{part}");
    for name in names.try_iter()? {
        let name = name?;
        let text = render.call((&name,), Some(&params))?;
        if !text.is_none() {
            prompts.set_item(name, text)?;
        }
    }
    if prompts.is_empty() {
        Ok(prompts)
    } else {
        Ok(obj!(py,"tool_prompts"=>prompts))
    }
}

fn publish(root: &Path, name: &str, revision: &str, content: &[u8], nonce: &str) -> io::Result<()> {
    // Конкурирующая запись того же номера не должна заменять ни историю, ни текущую версию.
    let record = root.join(format!("{name}.{revision}.json"));
    File::create_new(record)?.write_all(content)?;
    let temporary = root.join(format!("tmp{nonce}"));
    let mut options = OpenOptions::new();
    options.create_new(true).write(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.mode(0o600);
    }
    let mut file = options.open(&temporary)?;
    let saved = file.write_all(content);
    drop(file);
    let result =
        saved.and_then(|()| fs::rename(&temporary, root.join(format!("{name}.current.json"))));
    if result.is_err() {
        let _ = fs::remove_file(temporary);
    }
    result
}

#[pyfunction]
pub(super) fn prompt_publish(
    root: PathBuf,
    name: &str,
    revision: &str,
    content: &[u8],
    nonce: &str,
    rules: &Dict<'_>,
) -> PyResult<()> {
    if !rules.contains(name)?
        || revision.is_empty()
        || !revision.bytes().all(|b| b.is_ascii_digit())
        || nonce.is_empty()
        || !nonce.bytes().all(|b| b.is_ascii_alphanumeric())
    {
        return Err(PyValueError::new_err("invalid version"));
    }
    Ok(rules
        .py()
        .detach(|| publish(&root, name, revision, content, nonce))?)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(prompt_version_files, m)?)?;
    m.add_function(wrap_pyfunction!(prompt_read, m)?)?;
    m.add_function(wrap_pyfunction!(prompt_render, m)?)?;
    m.add_function(wrap_pyfunction!(prompt_public, m)?)?;
    m.add_function(wrap_pyfunction!(prompt_publish, m)?)?;
    Ok(())
}
