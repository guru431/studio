//! Библиотека навыков, команды личного проекта и входные файлы обработчиков.
use crate::document_input::file_source;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyInt, PyList, PySet, PyTuple};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;

#[pyfunction]
pub(crate) fn skill_reorder<'py>(
    uid: &Value<'py>,
    ids: &List<'py>,
    rows: &Value<'py>,
) -> PyResult<Option<List<'py>>> {
    let py = uid.py();
    let own = PySet::empty(py)?;
    for row in rows.try_iter()? {
        own.add(row?.get_item(0)?)?;
    }
    if own.len() != ids.len() {
        return Ok(None);
    }
    let updates = PyList::empty(py);
    for (n, id) in ids.iter().enumerate() {
        if !own.discard(&id)? {
            return Ok(None);
        }
        updates.append((n, id, uid))?;
    }
    Ok(Some(updates))
}

#[pyfunction]
pub(crate) fn skill_bindings<'py>(
    rows: &Value<'py>,
    ids: &List<'py>,
    uid: &Value<'py>,
    position: usize,
    now: &Value<'py>,
) -> PyResult<List<'py>> {
    let py = uid.py();
    let out = PyList::empty(py);
    for (n, row) in rows.try_iter()?.enumerate() {
        let mut values = vec![ids.get_item(n)?, uid.clone()];
        for field in row?.try_iter()? {
            values.push(field?);
        }
        values.extend([(position + n).into_pyobject(py)?.into_any(), now.clone()]);
        out.append(PyTuple::new(py, values)?)?;
    }
    Ok(out)
}

#[pyfunction]
pub(crate) fn role_bindings<'py>(
    copies: &Value<'py>,
    ids: &List<'py>,
    uid: &Value<'py>,
    position: usize,
    now: &Value<'py>,
) -> PyResult<List<'py>> {
    let out = PyList::empty(uid.py());
    for (n, row) in copies.try_iter()?.enumerate() {
        let row = row?;
        out.append((
            ids.get_item(n)?,
            uid,
            row.get_item("name")?,
            row.get_item("text")?,
            position + n,
            row.get_item("id")?,
            now,
            now,
        ))?;
    }
    Ok(out)
}

#[pyfunction]
pub(crate) fn builtin_button_sets<'py>(
    builtin: &Dict<'py>,
    original: &Value<'py>,
) -> PyResult<(Bound<'py, PySet>, Dict<'py>)> {
    let py = builtin.py();
    let sets = PySet::empty(py)?;
    let titles = PyDict::new(py);
    for (lang, items) in builtin {
        let mut buttons = Vec::new();
        let names = PySet::empty(py)?;
        for item in items.try_iter()? {
            let item = item?;
            names.add(item.getattr("name")?)?;
            if original.contains(item.getattr("key")?)? {
                buttons.push(item);
            }
        }
        sets.add(PyTuple::new(py, buttons)?)?;
        titles.set_item(lang, names)?;
    }
    Ok((sets, titles))
}

fn invalid() -> PyErr {
    PyValueError::new_err(())
}

#[pyfunction]
pub(super) fn project_tool_children<'py>(
    uid: &Value<'py>,
    children: &Value<'py>,
    prefix: &str,
) -> PyResult<List<'py>> {
    let out = PyList::empty(uid.py());
    for row in children.try_iter()? {
        let row = row?;
        let name = row.get_item("name")?;
        let label = name.extract::<&str>()?;
        if label.starts_with('.') || matches!(label, "__MACOSX" | "__pycache__") {
            continue;
        }
        let mid = row.get_item("media_id")?;
        if !mid.is_truthy()? {
            out.append((format!("{prefix}{label}/"), row, mid))?;
        } else if row.get_item("user_id")?.eq(uid)? && !row.get_item("size")?.is_none() {
            out.append((format!("{prefix}{label}"), row, mid))?;
        }
    }
    Ok(out)
}

#[pyfunction]
pub(super) fn project_command_file<'py>(
    action: &str,
    args: &Dict<'py>,
    normalize: &Value<'py>,
) -> PyResult<(Value<'py>, Value<'py>)> {
    let py = args.py();
    let pack = action == "pack_archive";
    let suffix = if pack { ".zip" } else { ".txt" };
    let mut name = normalize.call1((args.as_any().get_item("filename")?,))?;
    let text = name.extract::<&str>()?;
    if text.len() <= suffix.len() || !text.to_ascii_lowercase().ends_with(suffix) {
        name = normalize.call1((format!("{text}{suffix}"),))?;
    }
    let paths = if pack {
        args.as_any().get_item("paths")?
    } else {
        let paths = PyList::empty(py);
        if let Some(value) = args.get_item("append_to")? {
            if value.is_truthy()? {
                paths.append(value)?;
            }
        }
        paths.into_any()
    };
    Ok((name, paths))
}

#[pyfunction]
pub(super) fn project_command_text<'py>(
    inputs: &List<'py>,
    args: &Dict<'py>,
    plain: &Value<'py>,
    limit: usize,
) -> PyResult<Bound<'py, PyBytes>> {
    let py = inputs.py();
    let mut out = String::new();
    if !inputs.is_empty() {
        let source = inputs.get_item(0)?;
        if inputs.len() != 1
            || !source
                .get_item(0)?
                .extract::<&str>()?
                .to_ascii_lowercase()
                .ends_with(".txt")
        {
            return Err(invalid());
        }
        out = plain.call1((source.get_item(1)?,))?.extract()?;
    }
    let text = args.as_any().get_item("text")?;
    let text = text.extract::<&str>()?;
    if text.len() > limit.saturating_sub(out.len()) || out.len() > limit {
        return Err(invalid());
    }
    out.push_str(text);
    Ok(PyBytes::new(py, out.as_bytes()))
}

#[pyfunction]
pub(super) fn project_document_id(id: &Value<'_>, request: &Value<'_>) -> PyResult<bool> {
    let Ok(s) = id.extract::<&str>() else {
        return Ok(false);
    };
    Ok(s.len() == 32
        && s.bytes()
            .all(|c| c.is_ascii_digit() || matches!(c, b'a'..=b'f'))
        && request.contains(id)?)
}

#[pyfunction]
fn isolated_python_command<'py>(
    image: &str,
    ident: &Value<'py>,
    timeout: &Value<'py>,
    runner: &Value<'py>,
) -> PyResult<List<'py>> {
    if !image.strip_prefix("sha256:").is_some_and(|s| {
        s.len() == 64
            && s.bytes()
                .all(|c| c.is_ascii_digit() || matches!(c, b'a'..=b'f'))
    }) || !timeout.is_exact_instance_of::<PyInt>()
        || timeout.lt(10)?
        || timeout.gt(600)?
    {
        return Err(invalid());
    }
    let argv = PyList::new(
        ident.py(),
        ["/usr/bin/podman", "run", "--rm", "-i", "--name"],
    )?;
    argv.append(ident)?;
    for arg in [
        "--pull=never",
        "--network=none",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--user=65534:65534",
        "--memory=384m",
        "--memory-swap=384m",
        "--cpus=1",
        "--pids-limit=24",
        "--timeout",
    ] {
        argv.append(arg)?;
    }
    argv.append(timeout.str()?)?;
    for arg in [
        "--ulimit=fsize=33554432:33554432",
        "--tmpfs=/work:rw,noexec,nosuid,nodev,size=64m,mode=1777",
        "--workdir=/work",
        "--entrypoint=python3",
        image,
        "-I",
        "-B",
        "-c",
    ] {
        argv.append(arg)?;
    }
    argv.append(runner)?;
    Ok(argv)
}

#[pyfunction]
pub(super) fn isolated_python_env<'py>(env: &Value<'py>) -> PyResult<Dict<'py>> {
    let out = PyDict::new(env.py());
    for key in ["PATH", "HOME", "XDG_RUNTIME_DIR"] {
        if env.contains(key)? {
            out.set_item(key, env.get_item(key)?)?;
        }
    }
    Ok(out)
}

#[pyfunction]
pub(super) fn file_preparations<'py>(
    action: &str,
    data: &List<'py>,
    opts: &Dict<'py>,
    pairs: &Value<'py>,
    read_as: &Dict<'py>,
    path_type: &Value<'py>,
) -> PyResult<List<'py>> {
    let out = PyList::empty(data.py());
    if !matches!(
        action,
        "extract"
            | "compare"
            | "minutes"
            | "slides"
            | "merge"
            | "inspect"
            | "report"
            | "sheets"
            | "convert"
    ) {
        return Ok(out);
    }
    let count = if matches!(action, "compare" | "merge") {
        data.len()
    } else {
        1
    };
    for (i, pair) in data.iter().take(count).enumerate() {
        let name = pair.get_item(0)?;
        let ext = path_type
            .call1((name.call_method0("lower")?,))?
            .getattr("suffix")?;
        let (filename, ext, target) = file_source(
            action,
            name.extract()?,
            ext.extract()?,
            opts,
            pairs,
            read_as,
        )?;
        out.append((i, name, filename, ext, target))?;
    }
    Ok(out)
}

#[pyfunction]
pub(super) fn file_conversion_target(
    action: &str,
    opts: &Dict<'_>,
    ocr: &Value<'_>,
) -> PyResult<String> {
    if action == "searchable" {
        let language = opts
            .as_any()
            .call_method1("get", ("ocr_languages", "both"))?;
        let target = format!(".pdfa-{}", language.extract::<&str>()?);
        if !ocr.contains(&target)? {
            return Err(invalid());
        }
        return Ok(target);
    }
    let target = format!(".{}", opts.as_any().get_item("target")?.extract::<&str>()?);
    if target == ".images.pdf" || ocr.contains(&target)? {
        return Err(invalid());
    }
    Ok(target)
}

#[pyfunction]
pub(super) fn file_table_preview<'py>(rows: &List<'py>) -> PyResult<Dict<'py>> {
    Ok(
        obj!(rows.py(),"columns"=>rows.get_item(0)?,"rows"=>rows.len().saturating_sub(1),"preview"=>rows.get_slice(1,11)),
    )
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(skill_reorder, m)?)?;
    m.add_function(wrap_pyfunction!(skill_bindings, m)?)?;
    m.add_function(wrap_pyfunction!(role_bindings, m)?)?;
    m.add_function(wrap_pyfunction!(builtin_button_sets, m)?)?;
    m.add_function(wrap_pyfunction!(project_tool_children, m)?)?;
    m.add_function(wrap_pyfunction!(project_command_file, m)?)?;
    m.add_function(wrap_pyfunction!(project_command_text, m)?)?;
    m.add_function(wrap_pyfunction!(project_document_id, m)?)?;
    m.add_function(wrap_pyfunction!(isolated_python_command, m)?)?;
    m.add_function(wrap_pyfunction!(isolated_python_env, m)?)?;
    m.add_function(wrap_pyfunction!(file_preparations, m)?)?;
    m.add_function(wrap_pyfunction!(file_conversion_target, m)?)?;
    m.add_function(wrap_pyfunction!(file_table_preview, m)?)?;
    Ok(())
}
