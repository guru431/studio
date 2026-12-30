//! Каталог функций и отбор файлов в ответе MCP.
use crate::contracts::{clean, id, mcp_artifacts};
use crate::schema::{at, items};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyList, PySlice, PyString};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;

fn roman(c: char) -> Option<&'static str> {
    const LETTERS: [&str; 32] = [
        "a", "b", "v", "g", "d", "e", "zh", "z", "i", "y", "k", "l", "m", "n", "o", "p", "r", "s",
        "t", "u", "f", "h", "c", "ch", "sh", "sch", "", "y", "", "e", "yu", "ya",
    ];
    match c {
        'ё' | 'Ё' => Some("e"),
        'а'..='я' => Some(LETTERS[c as usize - 'а' as usize]),
        'А'..='Я' => Some(LETTERS[c as usize - 'А' as usize]),
        _ => None,
    }
}

fn slug(text: &str, server: bool) -> String {
    let mut result = String::new();
    for c in text.chars() {
        if let Some(part) = roman(c) {
            let start = result.len();
            result.push_str(part);
            if !server && c.is_uppercase() && !part.is_empty() {
                result[start..start + 1].make_ascii_uppercase();
            }
        } else if c.is_ascii_alphanumeric() || (!server && c == '-') {
            result.push(c);
        } else if !server || !result.is_empty() && !result.ends_with('_') {
            result.push('_');
        }
    }
    result
}

#[pyfunction]
pub fn tool_name(
    server: &Bound<'_, PyString>,
    tool: &Bound<'_, PyString>,
    taken: &Value<'_>,
    part_max: usize,
    maximum: usize,
) -> PyResult<String> {
    let mut prefix = slug(&server.to_string_lossy().to_lowercase(), true);
    prefix.truncate(part_max);
    let part = prefix.trim_end_matches('_');
    let suffix = slug(&tool.to_string_lossy(), false);
    let mut base = format!(
        "mcp_{}__{}",
        if part.is_empty() { "server" } else { part },
        if suffix.is_empty() { "tool" } else { &suffix }
    );
    base.truncate(maximum);
    let mut name = base.clone();
    let mut n = 1;
    while taken.contains(&name)? {
        n += 1;
        let ordinal = format!("_{n}");
        base.truncate(maximum.saturating_sub(ordinal.len()));
        name = format!("{base}{ordinal}");
    }
    Ok(name)
}

pub(super) fn valid_name(value: &Value<'_>) -> bool {
    value.extract::<&str>().is_ok_and(|s| {
        (1..=128).contains(&s.len())
            && s.bytes()
                .all(|c| c.is_ascii_alphanumeric() || b"_.:-".contains(&c))
    })
}

fn name(item: &Value<'_>) -> Option<String> {
    at(item, &["name"]).filter(valid_name)?.extract().ok()
}

fn text<'py>(item: &Value<'py>, field: &str, limit: isize) -> PyResult<Value<'py>> {
    if let Some(s) = at(item, &[field]).filter(|v| v.is_instance_of::<PyString>()) {
        s.call_method0("strip")?
            .get_item(PySlice::new(item.py(), 0, limit, 1))
    } else {
        Ok(PyString::new(item.py(), "").into_any())
    }
}

#[pyfunction]
pub fn catalog_prompt<'py>(
    item: &Value<'py>,
    title: isize,
    description: isize,
    maximum: usize,
) -> PyResult<Option<Dict<'py>>> {
    let py = item.py();
    let Some(key) = name(item) else {
        return Ok(None);
    };
    let args = PyList::empty(py);
    for arg in items(at(item, &["arguments"])) {
        if args.len() >= maximum {
            break;
        }
        let Some(arg_name) = name(&arg) else { continue };
        let required = at(&arg, &["required"]).is_some_and(|v| v.is(PyBool::new(py, true)));
        args.append(obj!(py,
            "name" => arg_name,
            "description" => text(&arg, "description", description)?,
            "required" => required,
        ))?;
    }
    Ok(Some(obj!(py,
        "name" => key,
        "title" => text(item, "title", title)?,
        "description" => text(item, "description", description)?,
        "arguments" => args,
    )))
}

#[pyfunction(signature=(tools, signature=None))]
pub fn catalog_inventory<'py>(
    tools: &Value<'py>,
    signature: Option<&Value<'py>>,
) -> PyResult<Dict<'py>> {
    let py = tools.py();
    let out = PyDict::new(py);
    for tool in tools.try_iter()? {
        let tool = tool?;
        let key = at(&tool, &["name"])
            .filter(|v| v.is_instance_of::<PyString>())
            .ok_or_else(|| PyValueError::new_err("invalid MCP tool declaration"))?;
        if key.len()? == 0
            || !at(&tool, &["inputSchema"]).is_some_and(|v| v.is_instance_of::<PyDict>())
        {
            return Err(PyValueError::new_err("invalid MCP tool name or schema"));
        }
        if out.contains(&key)? {
            return Err(PyValueError::new_err("duplicate MCP tool name"));
        }
        let flag =
            |name| at(&tool, &["annotations", name]).is_some_and(|v| v.is(PyBool::new(py, true)));
        let digest = match signature {
            Some(callback) => callback.call1((&tool,))?,
            None => crate::mcp_session::mcp_signature(tool.cast::<PyDict>()?)?
                .into_pyobject(py)?
                .into_any(),
        };
        out.set_item(
            key,
            obj!(py,
                "signature" => digest,
                "open_world" => flag("openWorldHint"),
                "destructive" => flag("destructiveHint"),
            ),
        )?;
    }
    Ok(out)
}

#[pyfunction]
pub fn result_files<'py>(
    result: &Value<'py>,
    ticket_mime: &Value<'py>,
    maximum: usize,
) -> PyResult<Bound<'py, PyList>> {
    let py = result.py();
    let out = PyList::empty(py);
    let Some(mut data) = at(result, &["structuredContent"]) else {
        return Ok(out);
    };
    if !at(&data, &["artifacts"]).is_some_and(|v| v.is_instance_of::<PyList>()) {
        let Some(nested) = at(&data, &["result"]) else {
            return Ok(out);
        };
        data = nested;
    }
    for (aid, mime, name) in mcp_artifacts(&data)?.into_iter().take(maximum) {
        let mime = if ticket_mime.contains(&mime)? {
            &mime
        } else {
            "application/octet-stream"
        };
        out.append(obj!(py, "aid" => aid, "mime" => mime, "name" => name))?;
    }
    Ok(out)
}

#[pyfunction]
pub fn uploaded_artifact<'py>(reply: &Value<'py>) -> PyResult<Option<Dict<'py>>> {
    let Some(item) = at(reply, &["structuredContent"]) else {
        return Ok(None);
    };
    let Some(aid) = id(&item, "id", "art_") else {
        return Ok(None);
    };
    let path = at(&item, &["path"]).filter(|v| {
        v.is_instance_of::<PyString>()
            && v.len().is_ok_and(|n| n <= 1024)
            && v.call_method0("isprintable")
                .and_then(|v| v.is_truthy())
                .unwrap_or(false)
    });
    Ok(Some(
        obj!(item.py(), "id" => aid, "path" => clean(path, 1024)?),
    ))
}

#[cfg(test)]
mod tests {
    #[test]
    fn cyrillic_names() {
        assert_eq!(super::slug("Ёж_Щука-Юляъ", false), "Ezh_Schuka-Yulya");
        assert_eq!(super::slug(" / архив- 12", true), "arhiv_12");
    }
}
