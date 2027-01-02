//! В истории передаём только ссылки на изображения. Байты остаются у выбранного
//! сообщения, выдачу по ссылке проверяет адаптер соответствующего CLI.
use super::{get, slice};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};

#[pyfunction]
fn history_image_blocks<'py>(
    content: &Bound<'py, PyAny>,
    kinds: &Bound<'py, PyAny>,
    limit: usize,
) -> PyResult<Bound<'py, PyList>> {
    let found = PyList::empty(content.py());
    if let Ok(blocks) = content.cast::<PyList>() {
        for block in blocks {
            if found.len() >= limit {
                break;
            }
            if block.is_instance_of::<PyDict>() && kinds.contains(get(&block, "type")?)? {
                found.append(block)?;
            }
        }
    }
    Ok(found)
}

#[pyfunction]
fn history_image_reference(py: Python<'_>, index: usize) -> PyResult<Bound<'_, PyDict>> {
    Ok(row!(py, "index" => index, "name" => format!("Изображение {}", index+1)))
}

#[pyfunction]
fn history_image_references<'py>(
    content: &Bound<'py, PyAny>,
    kinds: &Bound<'py, PyAny>,
    limit: usize,
) -> PyResult<Bound<'py, PyList>> {
    let py = content.py();
    let result = PyList::empty(py);
    for index in 0..history_image_blocks(content, kinds, limit)?.len() {
        result.append(history_image_reference(py, index)?)?;
    }
    Ok(result)
}

#[pyfunction]
fn claude_image_blocks<'py>(
    blocks: &Bound<'py, PyList>,
    mimes: &Bound<'py, PyAny>,
    max_bytes: usize,
) -> PyResult<Bound<'py, PyList>> {
    let found = PyList::empty(blocks.py());
    for block in blocks {
        let source = get(&block, "source")?;
        if !get(&block, "type")?.eq("image")?
            || !get(&source, "type")?.eq("base64")?
            || !mimes.contains(get(&source, "media_type")?)?
        {
            continue;
        }
        let data = get(&source, "data")?;
        if data.is_instance_of::<PyString>()
            && (1..=max_bytes.div_ceil(3) * 4).contains(&data.len()?)
        {
            found.append(block)?;
        }
    }
    Ok(found)
}

#[pyfunction]
fn claude_image_refs<'py>(
    message_id: &Bound<'py, PyAny>,
    start: usize,
    images: &Bound<'py, PyList>,
    tool_input: &Bound<'py, PyAny>,
    prefix: &str,
) -> PyResult<Bound<'py, PyList>> {
    let py = message_id.py();
    let refs = PyList::empty(py);
    if !message_id.is_instance_of::<PyString>() || !message_id.is_truthy()? || images.is_empty() {
        return Ok(refs);
    }
    let path = get(tool_input, "file_path")?;
    let name = if images.len() == 1 && path.is_instance_of::<PyString>() {
        let file = path
            .call_method1("replace", ("\\", "/"))?
            .call_method1("rpartition", ("/",))?
            .get_item(2)?;
        Some(slice(&file, 0, 120)?)
    } else {
        None
    };
    for index in start..start + images.len() {
        let row = history_image_reference(py, index)?;
        row.set_item("message_id", PyString::new(py, prefix).add(message_id)?)?;
        if let Some(name) = &name
            && name.is_truthy()?
        {
            row.set_item("name", name)?;
        }
        refs.append(row)?;
    }
    Ok(refs)
}

pub(super) fn register(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(history_image_blocks, module)?)?;
    module.add_function(wrap_pyfunction!(history_image_reference, module)?)?;
    module.add_function(wrap_pyfunction!(history_image_references, module)?)?;
    module.add_function(wrap_pyfunction!(claude_image_blocks, module)?)?;
    module.add_function(wrap_pyfunction!(claude_image_refs, module)?)
}
