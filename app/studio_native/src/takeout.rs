//! Формат записей истории после отбора владельца, раздела и защищённых источников.
use crate::gallery::fields;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;

fn decoded<'py>(v: Value<'py>) -> PyResult<Value<'py>> {
    if !v.is_instance_of::<PyString>() {
        return Ok(v);
    }
    let py = v.py();
    match crate::agent_json::json_decode(&v) {
        Err(err) if err.is_instance_of::<PyValueError>(py) => Ok(v),
        result => result,
    }
}

fn page<'py>(
    rows: &Value<'py>,
    build: impl Fn(&Value<'py>) -> PyResult<Dict<'py>>,
) -> PyResult<List<'py>> {
    let output = PyList::empty(rows.py());
    for row in rows.try_iter()? {
        output.append(build(&row?)?)?;
    }
    Ok(output)
}

// ExportFiles.get проверяет защиту и отмечает файлы для повторной проверки перед выдачей.
fn file<'py>(files: &Value<'py>, row: &Value<'py>, column: &str) -> PyResult<Value<'py>> {
    files.call_method1("get", (row.get_item(column)?,))
}

fn with_file<'py>(
    row: &Value<'py>,
    keys: &[&str],
    files: &Value<'py>,
    column: &str,
) -> PyResult<Dict<'py>> {
    let out = fields(row, keys)?;
    out.set_item("file", file(files, row, column)?)?;
    Ok(out)
}

fn append<'py>(groups: &Dict<'py>, id: Value<'py>, item: Dict<'py>) -> PyResult<()> {
    if let Some(group) = groups.get_item(&id)? {
        group.cast::<PyList>()?.append(item)
    } else {
        groups.set_item(id, PyList::new(groups.py(), [item])?)
    }
}

fn children<'py>(groups: &Dict<'py>, row: &Value<'py>) -> PyResult<Value<'py>> {
    Ok(groups
        .get_item(row.get_item("id")?)?
        .unwrap_or_else(|| PyList::empty(row.py()).into_any()))
}

#[pyfunction]
pub fn takeout_settings<'py>(
    user: &Value<'py>,
    data: &Value<'py>,
    memory: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let py = user.py();
    let profile = fields(user, &["login", "name", "theme"])?;
    profile.set_item("views", decoded(user.get_item("views")?)?)?;
    profile.set_item("screen_lock", user.get_item("screen_lock")?.is_truthy()?)?;
    let connections = page(&data.get_item("connections")?, |r| {
        fields(r, &["id", "name", "kind", "base_url"])
    })?;
    let links = page(&data.get_item("links")?, |r| {
        let link = fields(r, &["section", "connection_id"])?;
        link.set_item("models", decoded(r.get_item("models")?)?)?;
        Ok(link)
    })?;
    let defaults = page(&data.get_item("defaults")?, |r| {
        fields(r, &["section", "connection_id", "model"])
    })?;
    let personal = |table: &str| {
        page(&data.get_item(table)?, |r| {
            let item = PyDict::new(py);
            for key in r.call_method0("keys")?.try_iter()? {
                let key = key?;
                if !key.eq("user_id")? {
                    let value = r.get_item(&key)?;
                    let value = if table == "presets" && key.eq("params")? {
                        decoded(value)?
                    } else {
                        value
                    };
                    item.set_item(key, value)?;
                }
            }
            Ok(item)
        })
    };
    let glossary = page(&data.get_item("glossary")?, |r| {
        fields(r, &["term", "translation"])
    })?;
    Ok(obj!(py,
        "profile" => profile, "connections" => connections,
        "sections" => obj!(py, "links" => links, "defaults" => defaults),
        "presets" => personal("presets")?, "roles" => personal("roles")?, "skills" => personal("skills")?,
        "memory_on" => user.get_item("memory_on")?.is_truthy()?, "memory" => memory,
        "translate" => obj!(py, "tone" => user.get_item("translate_tone")?, "glossary" => glossary),
    ))
}

#[pyfunction]
pub fn takeout_chat<'py>(
    chat: &Value<'py>,
    files: &Value<'py>,
    attached: &Value<'py>,
    messages: &Value<'py>,
    media: &Value<'py>,
) -> PyResult<Dict<'py>> {
    filtered_chat(chat, files, attached, messages, media, None)
}

pub(super) fn filtered_chat<'py>(
    chat: &Value<'py>,
    files: &Value<'py>,
    attached: &Value<'py>,
    messages: &Value<'py>,
    media: &Value<'py>,
    protection: Option<(i64, &Value<'py>)>,
) -> PyResult<Dict<'py>> {
    let protected = |row: &Value<'py>| -> PyResult<bool> {
        match protection {
            Some((uid, check)) => check.call1((uid, row.get_item("media_id")?))?.is_truthy(),
            None => Ok(false),
        }
    };
    let py = chat.py();
    let output = fields(
        chat,
        &["id", "title", "model", "created", "updated", "project_id"],
    )?;
    if chat.get_item("protected_used")?.is_truthy()? {
        output.set_item("protected", true)?;
        output.set_item("messages", PyList::empty(py))?;
        output.set_item("media", PyList::empty(py))?;
        return Ok(output);
    }
    let groups = PyDict::new(py);
    for a in attached.try_iter()? {
        let a = a?;
        if protected(&a)? {
            continue;
        }
        let item = with_file(
            &a,
            &["id", "kind", "name", "chars", "text"],
            files,
            "media_id",
        )?;
        append(&groups, a.get_item("message_id")?, item)?;
    }
    let messages = page(messages, |m| {
        let item = fields(m, &["id", "role", "content", "status", "model", "created"])?;
        item.set_item("attachments", children(&groups, m)?)?;
        let tools = m.get_item("tools")?;
        item.set_item(
            "tools",
            if tools.is_truthy()? {
                decoded(tools)?
            } else {
                PyList::empty(py).into_any()
            },
        )?;
        for key in ["reasoning", "reasoning_sec"] {
            item.set_item(key, m.get_item(key)?)?;
        }
        for key in ["todo", "skill"] {
            item.set_item(key, decoded(m.get_item(key)?)?)?;
        }
        Ok(item)
    })?;
    output.set_item("messages", messages)?;
    let assets = PyList::empty(py);
    for row in media.try_iter()? {
        let row = row?;
        if !protected(&row)? {
            assets.append(with_file(
                &row,
                &["id", "name", "mime", "size", "created"],
                files,
                "media_id",
            )?)?;
        }
    }
    output.set_item("media", assets)?;
    Ok(output)
}

#[pyfunction]
pub fn takeout_images<'py>(rows: &Value<'py>, files: &Value<'py>) -> PyResult<List<'py>> {
    page(rows, |pair| {
        image(&pair.get_item(0)?, pair.get_item(1)?, files)
    })
}

fn image<'py>(r: &Value<'py>, chain: Value<'py>, files: &Value<'py>) -> PyResult<Dict<'py>> {
    let item = fields(
        r,
        &[
            "id", "kind", "model", "prompt", "size", "seed", "strength", "state", "detail",
            "created", "finished",
        ],
    )?;
    item.set_item("chain", chain)?;
    item.set_item("file", file(files, r, "media_id")?)?;
    item.set_item("source_file", file(files, r, "source_media_id")?)?;
    item.set_item("mask_file", file(files, r, "mask_media_id")?)?;
    Ok(item)
}

#[pyfunction]
pub fn takeout_videos<'py>(rows: &Value<'py>, files: &Value<'py>) -> PyResult<List<'py>> {
    page(rows, |pair| {
        video(&pair.get_item(0)?, pair.get_item(1)?, files)
    })
}

fn video<'py>(r: &Value<'py>, chain: Value<'py>, files: &Value<'py>) -> PyResult<Dict<'py>> {
    let item = fields(
        r,
        &[
            "id",
            "model",
            "prompt",
            "prompt_source",
            "seconds",
            "quality",
            "smooth",
            "seed",
            "state",
            "progress",
            "detail",
            "created",
            "finished",
        ],
    )?;
    item.set_item("chain", chain)?;
    item.set_item("file", file(files, r, "media_id")?)?;
    item.set_item("source_file", file(files, r, "source_media_id")?)?;
    Ok(item)
}

pub(super) fn gallery_page<'py>(
    user: i64,
    rows: &Value<'py>,
    files: &Value<'py>,
    movies: bool,
) -> PyResult<List<'py>> {
    let chains = rows.py().import("chains")?;
    let of = chains.getattr(if movies { "of_video" } else { "of_image" })?;
    let build = if movies { video } else { image };
    page(rows, |row| build(row, of.call1((user, row))?, files))
}

#[pyfunction]
pub fn takeout_transcripts<'py>(
    rows: &Value<'py>,
    files: &Value<'py>,
    related: &Value<'py>,
) -> PyResult<List<'py>> {
    let py = rows.py();
    let groups = PyDict::new(py);
    for r in related.try_iter()? {
        let r = r?;
        let path = file(files, &r, "media_id")?;
        if !path.is_none() {
            append(
                &groups,
                r.get_item("transcript_id")?,
                obj!(py, "name" => r.get_item("download_name")?, "file" => path),
            )?;
        }
    }
    page(rows, |r| {
        let item = with_file(
            r,
            &[
                "id", "model", "name", "duration", "speakers", "state", "detail", "created",
                "finished",
            ],
            files,
            "source_media_id",
        )?;
        item.set_item("listen_file", file(files, r, "listen_media_id")?)?;
        item.set_item("result_file", file(files, r, "result_media_id")?)?;
        item.set_item("edits", decoded(r.get_item("edits")?)?)?;
        item.set_item("files", children(&groups, r)?)?;
        let legacy = r.get_item("legacy_result")?;
        if !legacy.is_none() {
            item.set_item("result", crate::agent_json::json_decode(&legacy)?)?;
        }
        Ok(item)
    })
}

#[pyfunction]
pub fn takeout_speeches<'py>(rows: &Value<'py>, files: &Value<'py>) -> PyResult<List<'py>> {
    page(rows, |r| {
        with_file(
            r,
            &[
                "id",
                "chat_id",
                "chat_created",
                "model",
                "voice",
                "voice_name",
                "text",
                "duration",
                "state",
                "detail",
                "created",
                "finished",
            ],
            files,
            "media_id",
        )
    })
}

#[pyfunction]
pub fn takeout_scans<'py>(
    rows: &Value<'py>,
    files: &Value<'py>,
    related: &Value<'py>,
) -> PyResult<List<'py>> {
    let groups = PyDict::new(rows.py());
    for r in related.try_iter()? {
        let r = r?;
        let child = with_file(
            &r,
            &["n", "state", "text", "recognized", "detail"],
            files,
            "media_id",
        )?;
        append(&groups, r.get_item("scan_id")?, child)?;
    }
    page(rows, |r| {
        let item = with_file(
            r,
            &[
                "id", "model", "name", "origin", "state", "detail", "created", "finished",
            ],
            files,
            "source_media_id",
        )?;
        item.set_item("pages", children(&groups, r)?)?;
        Ok(item)
    })
}

#[pyfunction]
pub fn takeout_voices<'py>(
    rows: &Value<'py>,
    files: &Value<'py>,
    related: &Value<'py>,
) -> PyResult<List<'py>> {
    let groups = PyDict::new(rows.py());
    for r in related.try_iter()? {
        let r = r?;
        let child = with_file(
            &r,
            &["id", "ref_text", "duration", "created"],
            files,
            "media_id",
        )?;
        append(&groups, r.get_item("voice_id")?, child)?;
    }
    page(rows, |r| {
        let item = with_file(
            r,
            &["id", "name", "ref_text", "duration", "created"],
            files,
            "media_id",
        )?;
        item.set_item("samples", children(&groups, r)?)?;
        Ok(item)
    })
}

#[pyfunction]
pub fn takeout_translations<'py>(
    rows: &Value<'py>,
    files: &Value<'py>,
    related: &Value<'py>,
) -> PyResult<List<'py>> {
    let groups = PyDict::new(rows.py());
    for r in related.try_iter()? {
        let r = r?;
        let child = if r.get_item("photo")?.is_truthy()? {
            let part = fields(&r, &["n", "source", "text", "state", "detail"])?;
            part.set_item("box", decoded(r.get_item("box")?)?)?;
            part
        } else {
            fields(&r, &["n", "state", "detail"])?
        };
        append(&groups, r.get_item("translation_id")?, child)?;
    }
    page(rows, |r| {
        let item = with_file(
            r,
            &[
                "id",
                "kind",
                "model",
                "name",
                "source_lang",
                "target_lang",
                "detected_lang",
                "result_lang",
                "source",
                "text",
                "state",
                "detail",
                "created",
                "finished",
            ],
            files,
            "source_media_id",
        )?;
        item.set_item("parts", children(&groups, r)?)?;
        Ok(item)
    })
}

#[pyfunction]
pub fn takeout_code_chats<'py>(rows: &Value<'py>) -> PyResult<List<'py>> {
    page(rows, |r| {
        fields(
            r,
            &[
                "agent_id",
                "project",
                "session_id",
                "state",
                "created",
                "updated",
                "engine",
            ],
        )
    })
}

#[pyfunction]
pub fn takeout_agent_events<'py>(rows: &Value<'py>) -> PyResult<List<'py>> {
    page(rows, |r| {
        fields(
            r,
            &[
                "id",
                "created",
                "kind",
                "agent_id",
                "agent_name",
                "device",
                "ip",
            ],
        )
    })
}

#[pyfunction]
pub fn takeout_security_events<'py>(rows: &Value<'py>) -> PyResult<List<'py>> {
    page(rows, |r| {
        fields(
            r,
            &[
                "id", "created", "kind", "detail", "device", "session", "ip", "count", "first",
            ],
        )
    })
}

#[pyfunction]
pub fn takeout_knowledge<'py>(
    rows: &Value<'py>,
    documents: &Value<'py>,
    chunks: &Value<'py>,
    overlap: i64,
) -> PyResult<List<'py>> {
    let py = rows.py();
    let bases = PyDict::new(py);
    for row in rows.try_iter()? {
        let row = row?;
        let base = fields(&row, &["id", "name", "created"])?;
        base.set_item("documents", PyList::empty(py))?;
        bases.set_item(row.get_item("id")?, base)?;
    }
    if bases.is_empty() {
        return Ok(PyList::empty(py));
    }
    let docs = PyDict::new(py);
    for row in documents.try_iter()? {
        let row = row?;
        let doc = fields(&row, &["id", "name", "chars", "state", "created"])?;
        doc.set_item("chunks", PyList::empty(py))?;
        doc.set_item("original", false)?;
        bases
            .as_any()
            .get_item(row.get_item("kb_id")?)?
            .get_item("documents")?
            .cast::<PyList>()?
            .append(&doc)?;
        docs.set_item(row.get_item("id")?, doc)?;
    }
    for row in chunks.try_iter()? {
        let row = row?;
        let doc = docs.as_any().get_item(row.get_item("doc_id")?)?;
        doc.get_item("chunks")?
            .cast::<PyList>()?
            .append(fields(&row, &["n", "text"])?)?;
    }
    for (_, doc) in docs.iter() {
        let pieces = doc.get_item("chunks")?;
        let mut length = 0i128;
        let mut contiguous = true;
        for (i, piece) in pieces.cast::<PyList>()?.iter().enumerate() {
            length += piece.get_item("text")?.len()? as i128;
            if i > 0 {
                length -= i128::from(overlap);
            }
            contiguous &= piece.get_item("n")?.eq(i + 1)?;
        }
        let status = if pieces.is_empty()? {
            "unavailable"
        } else if contiguous && doc.get_item("chars")?.eq(length)? {
            "complete"
        } else {
            "partial"
        };
        doc.set_item("extraction", status)?;
    }
    Ok(bases.values())
}
