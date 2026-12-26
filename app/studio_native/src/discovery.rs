//! Страницы каталога, тексты MCP и описания уже разрешённых инструментов для модели.
use crate::catalog::{catalog_prompt, tool_name, valid_name};
use crate::schema::{at, is, items};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet, PySlice, PyString};

type Value<'py> = Bound<'py, PyAny>;
type List<'py> = Bound<'py, PyList>;
type Page<'py> = (Option<&'static str>, List<'py>, Option<Value<'py>>, bool);

#[pyfunction]
pub fn mcp_page<'py>(
    result: &Value<'py>,
    kind: &str,
    seen: &Value<'py>,
    room: usize,
    limits: (isize, isize, usize, usize),
) -> PyResult<Page<'py>> {
    let py = result.py();
    let page = PyList::empty(py);
    let Some(batch) = at(result, &[kind]).and_then(|b| b.cast_into::<PyList>().ok()) else {
        return Ok((Some("list"), page, None, false));
    };
    let (title, description, arguments, uri) = limits;
    for item in &batch {
        let entry = match kind {
            "tools" => item,
            "prompts" => {
                let Some(prompt) = catalog_prompt(&item, title, description, arguments)? else {
                    continue;
                };
                prompt.into_any()
            }
            _ => {
                let Some(link) = at(&item, &["uri"]).filter(|s| s.is_instance_of::<PyString>())
                else {
                    continue;
                };
                if !(1..=uri).contains(&link.len()?) {
                    continue;
                }
                item
            }
        };
        if page.len() == room {
            return Ok((None, page, None, true));
        }
        page.append(entry)?;
    }
    let Some(cursor) = at(result, &["nextCursor"]) else {
        return Ok((None, page, None, false));
    };
    if !cursor.is_truthy()? {
        return Ok((None, page, None, false));
    }
    if page.len() == room {
        return Ok((None, page, None, true));
    }
    if !cursor.is_instance_of::<PyString>()
        || cursor.len()? > 8192
        || seen.contains(&cursor)?
        || batch.is_empty()
    {
        return Ok((Some("cursor"), PyList::empty(py), None, false));
    }
    Ok((None, page, Some(cursor), false))
}

#[pyfunction]
pub fn mcp_tool_valid(tool: &Value<'_>, schema: bool) -> bool {
    at(tool, &["name"]).as_ref().is_some_and(valid_name)
        && (!schema || at(tool, &["inputSchema"]).is_some_and(|s| s.is_instance_of::<PyDict>()))
}

#[pyfunction]
pub fn prompt_valid(
    name: &Value<'_>,
    args: &Value<'_>,
    count: usize,
    limit: usize,
) -> PyResult<bool> {
    let Ok(args) = args.cast::<PyDict>() else {
        return Ok(false);
    };
    if !valid_name(name) || args.len() > count {
        return Ok(false);
    }
    for (key, value) in args {
        if !valid_name(&key) || !value.is_instance_of::<PyString>() || value.len()? > limit {
            return Ok(false);
        }
    }
    Ok(true)
}

#[pyfunction]
pub fn mcp_prompt_text<'py>(result: &Value<'py>, limit: isize) -> PyResult<Value<'py>> {
    let py = result.py();
    let texts = PyList::empty(py);
    let mut length = 0;
    for item in items(at(result, &["messages"])) {
        if is(&item, &["role"], "user") && is(&item, &["content", "type"], "text") {
            if let Some(text) =
                at(&item, &["content", "text"]).filter(|s| s.is_instance_of::<PyString>())
            {
                length += text.len()? + if texts.is_empty() { 0 } else { 2 };
                texts.append(text)?;
                if length >= limit as usize {
                    break;
                }
            }
        }
    }
    PyString::new(py, "\n\n")
        .call_method1("join", (texts,))?
        .get_item(PySlice::new(py, 0, limit, 1))
}

#[pyfunction]
pub fn mcp_resource_text<'py>(result: &Value<'py>, limit: usize) -> PyResult<Option<Value<'py>>> {
    let py = result.py();
    let texts = PyList::empty(py);
    let mut remaining = limit;
    for item in items(at(result, &["contents"])) {
        if let Some(text) = at(&item, &["text"]).filter(|s| s.is_instance_of::<PyString>()) {
            let size = match text.extract::<&str>() {
                Ok(s) => s.len(),
                Err(_) => text.call_method1("encode", ("utf-8", "replace"))?.len()?,
            };
            if size > remaining {
                return Ok(None);
            }
            remaining -= size;
            texts.append(text)?;
        }
    }
    Ok(Some(PyString::new(py, "").call_method1("join", (texts,))?))
}

#[pyfunction]
pub fn mcp_suggestions<'py>(servers: &List<'py>, found: &List<'py>) -> PyResult<List<'py>> {
    let py = servers.py();
    let out = PyList::empty(py);
    for (server, prompts) in servers.iter().zip(found.iter()) {
        for p in prompts.try_iter()? {
            let p = p?;
            let mut title = p.get_item("title")?;
            if !title.is_truthy()? {
                title = p.get_item("name")?;
            }
            let prompt = obj!(py, "sid" => server.get_item("id")?, "name" => p.get_item("name")?, "arguments" => p.get_item("arguments")?);
            out.append(
                obj!(py, "title" => title, "text" => p.get_item("description")?, "source" => "mcp",
                "server" => server.get_item("name")?, "prompt" => prompt),
            )?;
        }
    }
    Ok(out)
}

#[pyfunction]
pub fn mcp_offers<'py>(
    server: &Bound<'py, PyString>,
    candidates: &Value<'py>,
    taken: &Value<'py>,
    limits: (usize, isize, usize, usize),
) -> PyResult<(List<'py>, bool)> {
    let py = server.py();
    let (cap, described, part, maximum) = limits;
    let names = PySet::empty(py)?;
    for item in taken.try_iter()? {
        names.add(item?)?;
    }
    let out = PyList::empty(py);
    let mut trimmed = false;
    for candidate in candidates.try_iter()? {
        let candidate = candidate?;
        if names.len() >= cap {
            trimmed = true;
            continue;
        }
        let (tool, web, automatic) = candidate.extract::<(Value<'_>, bool, bool)>()?;
        let original = tool.get_item("name")?.cast_into::<PyString>()?;
        let name = tool_name(server, &original, &names, part, maximum)?;
        names.add(&name)?;
        let text = at(&tool, &["description"]).unwrap_or_else(|| PyString::new(py, "").into_any());
        let description = PyString::new(py, "{}: {}. {}")
            .call_method1("format", (server, &original, text.str()?))?
            .get_item(PySlice::new(py, 0, described, 1))?;
        let function = obj!(py, "name" => &name, "description" => description, "parameters" => tool.get_item("inputSchema")?);
        let spec = obj!(py, "type" => "function", "function" => function);
        let search = automatic
            && web
            && original.eq("web_search_ddgs")
            && is(&tool, &["_meta", "studio/web-search"], "ddgs");
        out.append((name, tool, spec, web, search))?;
    }
    Ok((out, trimmed))
}

#[pyfunction]
pub fn mcp_candidates<'py>(
    attachments: &Value<'py>,
    media: &Value<'py>,
    refused: &Value<'py>,
    limit: usize,
) -> PyResult<List<'py>> {
    let py = attachments.py();
    let out = PyList::empty(py);
    for (rows, table, key) in [
        (attachments, "mcp_uploads", "attachment_id"),
        (media, "mcp_media_uploads", "chat_media_id"),
    ] {
        for row in rows.try_iter()? {
            let row = row?;
            if key == "attachment_id" && refused.contains(row.get_item("message_id")?)? {
                continue;
            }
            let item = obj!(py, "table" => table, "key" => key);
            for field in ["id", "name", "media_id", "mime", "size"] {
                item.set_item(field, row.get_item(field)?)?;
            }
            out.append(item)?;
            if key == "attachment_id" && out.len() >= limit {
                break;
            }
        }
    }
    Ok(out)
}

#[pyfunction]
pub fn mcp_accepts_name(tools: &Value<'_>, name: &str) -> PyResult<bool> {
    for tool in tools.try_iter()? {
        let tool = tool?;
        if is(&tool, &["name"], name) {
            return match at(&tool, &["inputSchema", "properties"])
                .filter(|p| p.is_instance_of::<PyDict>())
            {
                Some(props) => props.contains("name"),
                None => Ok(false),
            };
        }
    }
    Ok(false)
}

#[pyfunction]
pub fn mcp_defaults<'py>(
    explicit: &List<'py>,
    servers: &Value<'py>,
    off: &Value<'py>,
    limit: usize,
) -> PyResult<List<'py>> {
    let result = explicit.get_slice(0, limit);
    for row in servers.try_iter()? {
        let row = row?;
        if result.len() >= limit {
            break;
        }
        let sid = row.get_item("id")?;
        if row.get_item("user_id")?.is_none()
            && row.get_item("dialog_default")?.is_truthy()?
            && !off.contains(&sid)?
            && !explicit.contains(&sid)?
        {
            result.append(sid)?;
        }
    }
    Ok(result)
}
