//! Классификация запросов при частичной блокировке. Связи конкретных файлов проверяет сервер.
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyList, PySet};
type Dict<'py> = Bound<'py, PyDict>;
type Value<'py> = Bound<'py, PyAny>;
type List<'py> = Bound<'py, PyList>;

#[pyfunction]
pub fn lock_sections<'py>(value: Option<&List<'py>>, sections: &Value<'py>) -> PyResult<List<'py>> {
    let invalid = || PyValueError::new_err("выберите всё приложение или хотя бы один раздел");
    let values = value.filter(|v| !v.is_empty()).ok_or_else(invalid)?;
    let unique = PyDict::new(values.py());
    for item in values {
        let invalid_section = if item.eq("*")? {
            values.len() != 1
        } else {
            !sections.contains(&item)?
        };
        if invalid_section {
            return Err(invalid());
        }
        unique.set_item(item, values.py().None())?;
    }
    Ok(unique.keys())
}

fn scope(head: &str) -> Option<&'static str> {
    Some(match head {
        "chats" | "chat-projects" | "mcp" | "attachments" | "roles" | "memory" | "knowledge" => {
            "chat"
        }
        "images" | "presets" => "photo",
        "videos" => "video",
        "transcripts" | "transcribe" => "transcribe",
        "voices" | "speeches" | "speech" => "speech",
        "ocr" => "ocr",
        "translate" => "translate",
        "cleaner" => "cleaner",
        "code" | "agents" => "code",
        "owui" => "owui",
        "media-workbench" => "media",
        _ => return None,
    })
}

#[pyfunction]
pub fn lock_route<'py>(
    path: &str,
    method: &str,
    selected: &Value<'py>,
    sections: &Value<'py>,
    cross: &Dict<'py>,
    open_get: &Value<'py>,
    open_post: &Value<'py>,
) -> PyResult<Value<'py>> {
    let py = selected.py();
    let decision = |block| Ok(PyBool::new(py, block).to_owned().into_any());
    let protected =
        |name: &str| -> PyResult<bool> { Ok(name == "security" || selected.contains(name)?) };
    if selected.contains("*")? || selected.contains(py.None())? {
        return decision(true);
    }
    let path = path.trim_end_matches('/');
    let parts = path.split('/').collect::<Vec<_>>();
    let head = parts.get(2).copied().unwrap_or("");
    let child = parts.get(3).copied();
    if (path == "/api/cleaner/manual/access" && method != "GET")
        || (head == "mcp" && child == Some("servers") && parts.get(5) == Some(&"jobs"))
    {
        return decision(true);
    }
    if let Some(target) = cross.get_item((head, parts.last().copied().unwrap_or("")))? {
        if protected(target.extract()?)? {
            return decision(true);
        }
    }
    if let Some(section) = scope(head) {
        if protected(section)? {
            return decision(true);
        }
        if head == "translate" && child == Some("scans") && parts.len() > 4 {
            if protected("ocr")? {
                return decision(true);
            }
            return Ok(("scan", parts[4]).into_pyobject(py)?.into_any());
        }
        if let ("ocr", Some(id)) = (section, child) {
            return Ok(("scan", id).into_pyobject(py)?.into_any());
        }
        return decision(false);
    }
    if path.starts_with("/api/mcp-tools/servers/") {
        return decision(true);
    }
    match (head, child) {
        ("sections" | "mcp-tools", Some(name)) => {
            return decision(!sections.contains(name)? || protected(name)?);
        }
        ("media", Some(id)) if id != "archives" => {
            return Ok(("media", id).into_pyobject(py)?.into_any());
        }
        _ => (),
    }
    if method == "GET" {
        if head == "connections" && parts.len() == 5 {
            return decision(match parts[4] {
                "token" => protected("chat")?,
                "models" | "profile" => false,
                _ => true,
            });
        }
        return decision(!(open_get.contains(path)? || head == "skills" && parts.len() == 4));
    }
    decision(method != "POST" || !open_post.contains(path)?)
}

#[pyfunction]
pub fn shared_media_scope<'py>(
    rows: &List<'py>,
    sources: &Dict<'py>,
) -> PyResult<(Bound<'py, PySet>, List<'py>)> {
    let py = rows.py();
    let found = PySet::empty(py)?;
    let scans = PyList::empty(py);
    for row in rows {
        let kind = row.get_item("item_kind")?;
        if kind.eq("scans")? {
            scans.append(row.get_item("item_id")?)?;
        } else if kind.eq("speech_chats")? {
            found.add("speech")?;
        } else if kind.is_truthy()? {
            for (section, tables) in sources {
                for pair in tables.try_iter()? {
                    if pair?.get_item(0)?.eq(&kind)? {
                        found.add(section)?;
                        break;
                    }
                }
            }
        } else {
            found.add(if row.get_item("chat_id")?.is_truthy()? {
                "chat"
            } else {
                "code"
            })?;
        }
    }
    Ok((found, scans))
}

#[pyfunction]
pub fn locked_item_kinds<'py>(
    closed: &Value<'py>,
    sources: &Dict<'py>,
) -> PyResult<Bound<'py, PySet>> {
    let kinds = PySet::empty(closed.py())?;
    for section in closed.try_iter()? {
        let section = section?;
        if section.eq("speech")? {
            kinds.add("speech_chats")?;
        }
        if let Some(tables) = sources.get_item(section)? {
            for pair in tables.try_iter()? {
                kinds.add(pair?.get_item(0)?)?;
            }
        }
    }
    Ok(kinds)
}
