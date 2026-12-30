//! Сообщения, списки файлов, печать и план архива диалога.
use crate::chat::message_size;
use crate::context::edit_content;
use crate::instructions::clean_instructions;
use crate::schema::{at, items};
use crate::selection::{escape, html_block};
use crate::turn::json;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet, PyString};

type Value<'py> = Bound<'py, PyAny>;
type List<'py> = Bound<'py, PyList>;
type Dict<'py> = Bound<'py, PyDict>;

#[pyfunction]
pub fn system_text(
    date: &str,
    profile: &str,
    role: &Value<'_>,
    context: &Value<'_>,
    memory: &str,
    labels: (&str, &str, &str, &str),
    limits: (usize, usize, usize, usize),
) -> PyResult<String> {
    let (role_head, project_head, note, cut) = labels;
    let (max_profile, max_name, max_role, max_project) = limits;
    let py = role.py();
    let mut pieces = vec![date.to_owned()];
    if !profile.is_empty() {
        pieces.push(profile.chars().take(max_profile).collect());
    }
    let clean = |value: &Value<'_>, max| -> PyResult<String> {
        let nfc = py
            .import("unicodedata")?
            .call_method1("normalize", ("NFC", value))?;
        Ok(clean_instructions(nfc.extract()?, max, cut))
    };
    if !role.is_none() {
        let name = clean(&role.get_item("name")?, max_name)?;
        let head = PyString::new(py, role_head).call_method1("format", (name,))?;
        let text = clean(&role.get_item("text")?, max_role)?;
        pieces.push(format!("{head}\n{text}"));
    }
    if context.is_truthy()? {
        pieces.push(format!("{project_head}{}", clean(context, max_project)?));
    }
    if !memory.is_empty() {
        pieces.push(memory.to_owned());
    }
    if !note.is_empty() {
        pieces.push(note.to_owned());
    }
    Ok(pieces.join("\n\n"))
}

#[pyfunction]
pub fn attachment_groups<'py>(rows: &Value<'py>) -> PyResult<Dict<'py>> {
    let groups = PyDict::new(rows.py());
    for row in rows.try_iter()? {
        let row = row?;
        let id = row.get_item("message_id")?;
        if let Some(group) = groups.get_item(&id)? {
            group.cast::<PyList>()?.append(row)?;
        } else {
            groups.set_item(id, PyList::new(rows.py(), [row])?)?;
        }
    }
    Ok(groups)
}

#[pyfunction]
pub fn dialog_card<'py>(row: &Value<'py>, project: &Value<'py>) -> PyResult<Dict<'py>> {
    Ok(
        obj!(row.py(), "id" => row.get_item("id")?, "title" => row.get_item("title")?,
        "connection_id" => row.get_item("connection_id")?, "model" => row.get_item("model")?,
        "updated" => row.get_item("updated")?, "protected" => row.get_item("protected_used")?.is_truthy()?,
        "mcp_model_sid" => row.get_item("mcp_model_sid")?, "pinned" => row.get_item("pinned")?.is_truthy()?,
        "project_id" => project),
    )
}

#[pyfunction]
pub fn knowledge_step<'py>(hits: &List<'py>) -> PyResult<Option<Dict<'py>>> {
    if hits.is_empty() {
        return Ok(None);
    }
    let py = hits.py();
    let sources = PyList::empty(py);
    let seen = PySet::empty(py)?;
    for item in hits {
        let doc = item.get_item("doc")?;
        if !seen.contains(&doc)? {
            seen.add(&doc)?;
            sources.append(doc)?;
        }
    }
    Ok(Some(
        obj!(py, "kind" => "knowledge", "auto" => true, "found" => hits.len(),
        "sources" => sources, "hits" => hits, "text" => ""),
    ))
}

/// Найденное в базах диалога — в начало сообщения пользователя хода (последнего в `messages`).
#[pyfunction]
pub fn knowledge_prefix<'py>(messages: &List<'py>, block: &str) -> PyResult<List<'py>> {
    if !block.is_empty() && !messages.is_empty() {
        let last = messages.get_item(messages.len() - 1)?;
        if last.get_item("role")?.eq("user")? {
            last.set_item(
                "content",
                edit_content(messages.py(), &last.get_item("content")?, block, true)?,
            )?;
        }
    }
    Ok(messages.clone())
}

#[pyfunction]
pub fn model_windows<'py>(items: &List<'py>) -> PyResult<Dict<'py>> {
    let out = PyDict::new(items.py());
    for item in items.iter().rev() {
        if let Some(length) = at(&item, &["context_length"]) {
            out.set_item(item.get_item("id")?, length)?;
        }
    }
    Ok(out)
}

/// Знаков в запросе к модели: текст сообщений, аргументы `tool_calls` и описания инструментов (JSON); в запросе
/// есть картинка — None (её токены по знакам не посчитать).
#[pyfunction]
pub fn request_size(payload: &Dict<'_>) -> PyResult<Option<usize>> {
    let py = payload.py();
    let messages = payload
        .get_item("messages")?
        .unwrap_or_else(|| PyList::empty(py).into_any());
    let mut chars = 0;
    if messages.is_truthy()? {
        let (size, _, plain) = message_size(py, &messages)?;
        if !plain {
            return Ok(None);
        }
        chars = size;
    }
    if let Some(tools) = payload.get_item("tools")? {
        if tools.is_truthy()? {
            chars += json(&tools)?.len()?;
        }
    }
    Ok(Some(chars))
}

#[pyfunction]
pub fn print_chat(parts: &Value<'_>, css: &str, render: &Value<'_>) -> PyResult<String> {
    let mut out = format!("<style>{css}</style>");
    for part in parts.try_iter()? {
        let part = part?;
        let text = part.get_item(1)?;
        if part.get_item(0)?.eq("md")? {
            out.push_str(render.call1((text,))?.extract()?);
        } else {
            out.push_str("<div class=\"chat-export-plain\">");
            let text = text.extract::<&str>()?;
            if text.contains('\r') {
                escape(
                    &mut out,
                    &text.replace("\r\n", "\n").replace('\r', "\n"),
                    true,
                );
            } else {
                escape(&mut out, text, true);
            }
            out.push_str("</div>\n");
        }
    }
    Ok(html_block(&out))
}

#[pyfunction]
pub fn print_file(text: &str, css: &str, markdown: bool, render: &Value<'_>) -> PyResult<String> {
    let mut out = format!("<style>{css}</style><div class=\"chat-export\">");
    if markdown {
        out.push_str(render.call1((text,))?.extract()?);
    } else {
        out.push_str("<pre><code>");
        escape(&mut out, text, false);
        out.push_str("</code></pre>");
    }
    out.push_str("</div>");
    Ok(html_block(&out))
}

#[pyfunction]
pub fn export_stem(title: &str) -> String {
    title
        .replace(
            |c: char| c.is_ascii_control() || "<>:\"/\\|?*".contains(c),
            "_",
        )
        .trim_matches([' ', '.'])
        .chars()
        .take(100)
        .collect()
}

#[pyfunction]
pub fn chat_archive_results<'py>(
    messages: &Value<'py>,
    resolve: &Value<'py>,
) -> PyResult<(List<'py>, List<'py>)> {
    let py = messages.py();
    let local = PyList::empty(py);
    let results = PyList::empty(py);
    let copied = PySet::empty(py)?;

    for row in messages.try_iter()? {
        let raw = row?.get_item("tools")?;
        if !raw.is_truthy()? {
            continue;
        }
        let steps = match crate::agent_json::json_decode(&raw) {
            Ok(steps) => steps,
            Err(e) if e.is_instance_of::<PyValueError>(py) => continue,
            Err(e) => return Err(e),
        };
        for step in items(Some(steps)) {
            for item in items(at(&step, &["files"])) {
                let Ok(entry) = item.cast::<PyDict>() else {
                    continue;
                };
                if let Some(mid) = entry.get_item("local_media")? {
                    if copied.contains(&mid)? {
                        continue;
                    }
                    if mid.is_truthy()? {
                        let found = resolve.call1((&mid,))?;
                        if !found.is_none() {
                            local.append(found)?;
                            copied.add(mid)?;
                            continue;
                        }
                    }
                }
                results.append((
                    entry.get_item("name")?,
                    at(&step, &["sid"]),
                    at(&step, &["stamp"]),
                    entry.get_item("aid")?,
                    entry.get_item("mime")?,
                ))?;
            }
        }
    }
    Ok((local, results))
}

#[pyfunction]
pub fn project_entries<'py>(
    pid: &str,
    rows: &Value<'py>,
    totals: &Value<'py>,
    results_folder: &Value<'py>,
    chat: bool,
    preview_kind: &Value<'py>,
) -> PyResult<List<'py>> {
    let py = rows.py();
    let out = PyList::empty(py);
    for row in rows.try_iter()? {
        let row = row?;
        let id = row.get_item("id")?.extract::<String>()?;
        let created = row.get_item("created")?;
        if !chat && row.get_item("media_id")?.is_none() {
            let item = obj!(py, "id" => &id, "name" => row.get_item("name")?, "dir" => true,
                "created" => created, "mtime" => row.get_item("mtime")?);
            for (key, value) in totals.get_item(&id)?.cast::<PyDict>()? {
                item.set_item(key, value)?;
            }
            if results_folder.eq(&id)? {
                item.set_item("chat_results", true)?;
            }
            out.append(item)?;
            continue;
        }
        let name = row.get_item(if chat { "download_name" } else { "name" })?;
        let id = if chat { format!("chat-{id}") } else { id };
        let mtime = if chat {
            None
        } else {
            Some(row.get_item("mtime")?)
        };
        let kind = preview_kind.call1((&name, row.get_item("mime")?))?;
        let source = format!("/api/chat-projects/{pid}/files/content/{id}");
        let preview = if !kind.is_truthy()? {
            None
        } else {
            let url = if matches!(
                kind.extract::<&str>()?,
                "pdf" | "text" | "html" | "svg" | "office"
            ) {
                format!("/api/chat-projects/{pid}/files/preview/{id}")
            } else {
                source.clone()
            };
            Some(obj!(py, "url" => url, "kind" => kind))
        };
        let item = obj!(py, "id" => id, "name" => name, "dir" => false, "size" => row.get_item("size")?,
            "from_chat" => chat, "created" => created, "mtime" => mtime,
            "download" => format!("{source}?download=1"), "preview" => preview);
        if !chat && row.get_item("expires_at")?.is_truthy()? {
            item.set_item("expires_at", row.get_item("expires_at")?)?;
            item.set_item("ttl_days", row.get_item("ttl_days")?)?;
        }
        out.append(item)?;
    }
    Ok(out)
}
