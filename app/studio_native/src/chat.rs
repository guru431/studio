//! Размер входа, выдержки для пересказа, план разбиения составного сообщения.
use pyo3::intern;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};

#[pyfunction]
pub fn message_size(py: Python<'_>, messages: &Bound<'_, PyAny>) -> PyResult<(usize, usize, bool)> {
    let (mut chars, mut pics, mut plain) = (0, 0, true);
    for msg in messages.try_iter()? {
        let msg = msg?.cast_into::<PyDict>()?;
        if let Some(content) = msg.get_item(intern!(py, "content"))? {
            if content.is_instance_of::<PyString>() {
                chars += content.len()?;
            } else if let Ok(parts) = content.cast::<PyList>() {
                for part in parts.iter() {
                    let Ok(part) = part.cast::<PyDict>() else {
                        plain = false;
                        continue;
                    };
                    let kind = part.get_item(intern!(py, "type"))?;
                    if kind
                        .as_ref()
                        .is_some_and(|s| s.eq(intern!(py, "text")).unwrap_or(false))
                    {
                        if let Some(text) =
                            part.get_item(intern!(py, "text"))?.filter(|t| !t.is_none())
                        {
                            chars += text.len()?;
                        }
                    } else {
                        plain = false;
                        if kind.is_some_and(|s| s.eq(intern!(py, "image_url")).unwrap_or(false)) {
                            pics += 1;
                        }
                    }
                }
            }
        }
        if let Some(calls) = msg
            .get_item(intern!(py, "tool_calls"))?
            .filter(|v| !v.is_none())
        {
            for call in calls.try_iter()? {
                if let Some(f) = call?
                    .cast::<PyDict>()?
                    .get_item(intern!(py, "function"))?
                    .filter(|v| !v.is_none())
                {
                    if let Some(args) = f
                        .cast::<PyDict>()?
                        .get_item(intern!(py, "arguments"))?
                        .filter(|v| !v.is_none())
                    {
                        chars += args.len()?;
                    }
                }
            }
        }
    }
    Ok((chars, pics, plain))
}

#[pyfunction]
pub fn summary_transcript(py: Python<'_>, messages: &Bound<'_, PyAny>) -> PyResult<String> {
    let mut out = String::new();
    for (i, msg) in messages.try_iter()?.enumerate() {
        let msg = msg?;
        if i != 0 {
            out.push_str("\n\n");
        }
        out.push_str(msg.get_item(intern!(py, "role"))?.extract::<&str>()?);
        out.push_str(": ");
        let content = msg.get_item(intern!(py, "content"))?;
        if let Ok(parts) = content.cast::<PyList>() {
            for (j, part) in parts.iter().enumerate() {
                if j != 0 {
                    out.push('\n');
                }
                if part
                    .get_item(intern!(py, "type"))?
                    .eq(intern!(py, "text"))?
                {
                    out.push_str(part.get_item(intern!(py, "text"))?.extract::<&str>()?);
                } else {
                    out.push_str("[image]");
                }
            }
        } else {
            out.push_str(content.str()?.to_str()?);
        }
    }
    Ok(out)
}

#[pyfunction]
pub fn text_parts(lengths: Vec<usize>, stride: usize, count: usize) -> Option<usize> {
    if stride == 0 {
        return None;
    }
    let mut needed = 0usize;
    for len in lengths {
        needed = needed.checked_add(len.div_ceil(stride).max(1))?;
        if needed > count {
            return None;
        }
    }
    Some(needed)
}
