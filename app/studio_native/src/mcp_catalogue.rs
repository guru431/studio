//! Получение JSON-RPC, сборка каталогов и запросов разделов MCP.
use crate::async_task::{Task, Value as Handle};
use crate::mcp::{Events, rpc_json};
use crate::schema::{chat_attachments, chat_controls, chat_sampling};
use pyo3::exceptions::{PyOverflowError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList, PySet, PySlice, PyString};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;

#[pyfunction]
fn mcp_decode<'py>(py: Python<'py>, raw: &[u8], depth: usize) -> PyResult<Value<'py>> {
    match rpc_json(py, raw, depth) {
        Err(e) if e.is_instance_of::<PyValueError>(py) => py
            .import("json")?
            .call_method1("loads", (PyBytes::new(py, raw),)),
        other => other,
    }
}

fn matching<'py>(
    py: Python<'py>,
    raw: &[u8],
    depth: usize,
    seq: u64,
) -> PyResult<Option<Dict<'py>>> {
    let Ok(result) = mcp_decode(py, raw, depth)?.cast_into::<PyDict>() else {
        return Ok(None);
    };
    if let Some(id) = result.get_item("id")? {
        if id.eq(seq)? {
            return Ok(Some(result));
        }
    }
    Ok(None)
}

#[pyclass]
pub(super) struct McpReply {
    events: Option<Events>,
    data: Vec<u8>,
    maximum: usize,
    left: usize,
    depth: usize,
    seq: u64,
}

#[pymethods]
impl McpReply {
    fn read(slf: Py<Self>, session: Handle, stream: Handle, refused: Handle) -> Task {
        Task::new(move |io| async move {
            loop {
                let part = io.next(&stream).await?;
                let result = Python::attach(|py| {
                    let chunk = part
                        .as_ref()
                        .map(|bytes| bytes.bind(py).extract::<&[u8]>())
                        .transpose()?;
                    slf.bind(py)
                        .try_borrow_mut()?
                        .receive(session.bind(py), chunk, refused.bind(py))
                        .map(|out| out.map(Bound::unbind))
                })?;
                if let Some(result) = result {
                    return Ok(result);
                }
            }
        })
    }

    #[new]
    pub(super) fn new(content_type: &str, maximum: usize, depth: usize, seq: u64) -> Self {
        let events = content_type
            .contains("text/event-stream")
            .then(Events::default);
        Self {
            events,
            data: Vec::new(),
            maximum,
            left: maximum,
            depth,
            seq,
        }
    }

    fn feed<'py>(&mut self, py: Python<'py>, chunk: &[u8]) -> PyResult<Option<Dict<'py>>> {
        // Лимит один на весь поток, включая события с чужими id.
        self.left = self
            .left
            .checked_sub(chunk.len())
            .ok_or_else(|| PyOverflowError::new_err("MCP"))?;
        if let Some(events) = self.events.as_mut() {
            for raw in events.feed(py, chunk) {
                if let Some(result) = matching(py, raw.as_bytes(), self.depth, self.seq)? {
                    return Ok(Some(result));
                }
            }
        } else {
            self.data.extend_from_slice(chunk);
        }
        Ok(None)
    }

    fn finish<'py>(&self, py: Python<'py>) -> PyResult<Option<Dict<'py>>> {
        if self.events.is_some() {
            return Ok(None);
        }
        matching(py, &self.data, self.depth, self.seq)
    }

    fn receive<'py>(
        &mut self,
        session: &Value<'py>,
        chunk: Option<&[u8]>,
        refused: &Value<'py>,
    ) -> PyResult<Option<Value<'py>>> {
        let py = session.py();
        let reply = if let Some(part) = chunk {
            match self.feed(py, part) {
                Err(error) if error.is_instance_of::<PyOverflowError>(py) => {
                    return Err(PyErr::from_value(
                        refused.call1((format!("Ответ MCP больше {} МиБ", self.maximum >> 20),))?,
                    ));
                }
                result => result?,
            }
        } else {
            self.finish(py)?
        };
        let Some(reply) = reply else {
            if chunk.is_some() {
                return Ok(None);
            }
            return Err(PyErr::from_value(
                refused.call1(("MCP не вернул ответ на запрос",))?,
            ));
        };
        match crate::mcp_exchange::mcp_session_result(session, &reply)? {
            Some(data) => Ok(Some(data)),
            None => Err(PyErr::from_value(refused.call1(("MCP отклонил запрос",))?)),
        }
    }
}

#[pyfunction]
pub(crate) fn mcp_headers<'py>(
    secrets: &Dict<'py>,
    forbidden: &Value<'py>,
    user: &Value<'py>,
    session: &Value<'py>,
    rpc: bool,
    headers_type: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let py = secrets.py();
    let initial = PyDict::new(py);
    if let Some(fields) = secrets.get_item("headers")? {
        for (key, value) in fields.cast::<PyDict>()? {
            if !forbidden.contains(key.call_method0("lower")?)? {
                initial.set_item(key, value)?;
            }
        }
    }
    // У httpx.Headers своя нормализация регистра и повторных имён.
    let headers = headers_type.call1((initial,))?;
    if let Some(token) = secrets.get_item("token")? {
        if token.is_truthy()? {
            headers.set_item("Authorization", format!("Bearer {token}"))?;
        }
    }
    if !user.is_none() {
        headers.set_item("X-Studio-User", user)?;
    }
    if rpc {
        headers.set_item("Accept", "application/json, text/event-stream")?;
        headers.set_item("Content-Type", "application/json")?;
        for (name, field) in [
            ("Mcp-Session-Id", "session"),
            ("MCP-Protocol-Version", "version"),
        ] {
            let value = session.getattr(field)?;
            if value.is_truthy()? {
                headers.set_item(name, value)?;
            }
        }
    }
    Ok(py
        .get_type::<PyDict>()
        .call1((headers,))?
        .cast_into::<PyDict>()?)
}

#[pyfunction]
pub(crate) fn mcp_source_card<'py>(item: &Value<'py>, defaults: bool) -> PyResult<Dict<'py>> {
    let shared = item.get_item("user_id")?.is_none();
    let result =
        obj!(item.py(),"id"=>item.get_item("id")?,"name"=>item.get_item("name")?,"shared"=>shared);
    if defaults && shared {
        result.set_item(
            "dialog_default",
            item.get_item("dialog_default")?.is_truthy()?,
        )?;
    }
    Ok(result)
}

#[pyfunction]
pub(crate) fn mcp_empty_card<'py>(source: &Dict<'py>, message: &Value<'py>) -> PyResult<Dict<'py>> {
    let out = source.copy()?;
    let py = source.py();
    if message.is_none() {
        out.set_item("state", "off")?;
    } else {
        out.set_item("state", "error")?;
        out.set_item("message", message)?;
    }
    out.set_item("instructions", py.None())?;
    out.set_item("tools", PyList::empty(py))?;
    out.set_item("prompts", PyList::empty(py))?;
    Ok(out)
}

#[pyfunction]
pub(super) fn mcp_full_card<'py>(
    source: &Dict<'py>,
    found: &Value<'py>,
    tools: &Value<'py>,
    contracts: &Value<'py>,
    chat_files: &Value<'py>,
    hint: &Value<'py>,
    maximum: isize,
) -> PyResult<Dict<'py>> {
    let py = source.py();
    let out = source.copy()?;
    let raw = found.getattr("instructions")?;
    let text = if raw.is_truthy()? {
        let text = raw
            .call_method0("strip")?
            .get_item(PySlice::new(py, 0, maximum, 1))?;
        text.is_truthy()?.then_some(text)
    } else {
        None
    };
    let policy = if hint.is_none() {
        None
    } else {
        Some(
            obj!(py,"open_world"=>hint.get_item("open_world")?,"confirm"=>!hint.get_item("confirm")?.is_none()),
        )
    };
    out.set_item("state", "ok")?;
    out.set_item("instructions", text)?;
    out.set_item("tools", tools)?;
    out.set_item("prompts", found.getattr("prompts")?)?;
    out.set_item("chat_files", chat_files)?;
    out.set_item("chat_files_policy", policy)?;
    out.set_item("trimmed", found.getattr("trimmed")?)?;
    out.set_item("contracts", contracts)?;
    Ok(out)
}

#[pyfunction]
pub(crate) fn mcp_record_offers(
    state: &Value<'_>,
    server: &Value<'_>,
    session: &Value<'_>,
    catalog: &Value<'_>,
    offers: &Value<'_>,
    trimmed: bool,
    limits: (usize, usize, Value<'_>),
) -> PyResult<()> {
    let (cap, maximum, note) = limits;
    let calls = state.getattr("calls")?;
    let world = state.getattr("open_world")?;
    let specs = state.getattr("specs")?;
    for offer in offers.try_iter()? {
        let (name, tool, spec, open, search) =
            offer?.extract::<(Value<'_>, Value<'_>, Value<'_>, bool, bool)>()?;
        calls.set_item(&name, (session, tool.get_item("name")?, server, tool))?;
        if open {
            world.call_method1("add", (&name,))?;
        }
        if search && state.getattr("web_search_name")?.is_none() {
            state.setattr("web_search_name", &name)?;
        }
        specs.cast::<PyList>()?.append(spec)?;
    }
    if trimmed || catalog.getattr("trimmed")?.is_truthy()? {
        let message = note.call_method1("format", (if trimmed { cap } else { maximum },))?;
        state
            .getattr("notes")?
            .cast::<PyList>()?
            .append((server, message))?;
    }
    if offers.is_truthy()? {
        state
            .getattr("instructions")?
            .cast::<PyList>()?
            .append((server, catalog.getattr("instructions")?))?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn mcp_tool_names<'py>(tools: &Value<'py>) -> PyResult<Bound<'py, PySet>> {
    let out = PySet::empty(tools.py())?;
    for item in tools.try_iter()? {
        let item = item?;
        let Ok(tool) = item.cast::<PyDict>() else {
            continue;
        };
        if let Some(name) = tool
            .get_item("name")?
            .filter(|v| v.is_instance_of::<PyString>())
        {
            out.add(name)?;
        }
    }
    Ok(out)
}

#[pyfunction]
pub(crate) fn mcp_chat_source_card<'py>(
    source: &Dict<'py>,
    tools: &Value<'py>,
    choices: &Value<'py>,
    tool: &Value<'py>,
    protected: bool,
    trusted: bool,
    fields: Vec<String>,
) -> PyResult<Dict<'py>> {
    let py = source.py();
    let out = source.copy()?;
    let available = choices.is_truthy()?;
    let disabled = py.None().into_bound(py);
    let model = if available { tool } else { &disabled };
    out.set_item(
        "tools",
        if available {
            tools.clone()
        } else {
            PyList::empty(py).into_any()
        },
    )?;
    out.set_item("models", choices)?;
    out.set_item("protected", protected)?;
    out.set_item("trusted", trusted)?;
    out.update(chat_controls(py, model)?.as_mapping())?;
    out.set_item("attachments", available && chat_attachments(tool))?;
    out.set_item(
        "sampling",
        if available {
            chat_sampling(tool, fields)
        } else {
            Vec::new()
        },
    )?;
    let parameters = PyDict::new(py);
    if available {
        out.set_item(
            "model_parameters",
            tool.call_method1("get", ("model_parameters", parameters))?,
        )?;
    } else {
        out.set_item("model_parameters", parameters)?;
    }
    Ok(out)
}

#[pyfunction]
pub(crate) fn mcp_section_catalog<'py>(
    servers: &Value<'py>,
    maximum: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let items = PyList::empty(servers.py());
    for server in servers.try_iter()? {
        let server = server?;
        if server.call_method1("get", ("tools",))?.is_truthy()?
            || server.call_method1("get", ("unavailable",))?.is_truthy()?
        {
            items.append(server)?;
        }
    }
    Ok(obj!(servers.py(),"items"=>items, "max_upload_bytes"=>maximum))
}

#[pyfunction]
pub(crate) fn mcp_history_query<'py>(
    uid: &Value<'py>,
    section: &str,
    cursor: &Value<'py>,
    filtered: bool,
    video_tools: &Value<'py>,
    photo_result: &str,
    page: usize,
) -> PyResult<(String, Bound<'py, PyList>)> {
    let py = uid.py();
    let args = PyList::empty(py);
    args.append(uid)?;
    args.append(section)?;
    let video = concat!(
        "EXISTS (SELECT 1 FROM mcp_section_files f JOIN media m ON m.id = f.media_id",
        " WHERE f.job_id = j.id AND f.user_id = j.user_id AND m.mime LIKE 'video/%')"
    );
    let mut sql = format!(
        "SELECT j.*, EXISTS (SELECT 1 FROM mcp_section_files f JOIN media m ON m.id = f.media_id \
        WHERE f.job_id = j.id AND m.mime LIKE 'image/%' AND {photo_result}) AS has_photo, {video} AS has_video, \
        json_array_length(j.result, '$.retry_artifacts') AS retry_files FROM mcp_section_jobs j WHERE user_id = ? AND section = ?"
    );
    if !cursor.is_none() {
        sql.push_str(" AND (created, rowid) < (?, ?)");
        args.append(cursor.get_item(0)?)?;
        args.append(cursor.get_item(1)?)?;
    }
    if filtered {
        let mut tools = video_tools
            .try_iter()?
            .map(|v| v?.extract::<String>())
            .collect::<PyResult<Vec<_>>>()?;
        tools.sort();
        let marks = vec!["?"; tools.len()].join(", ");
        sql.push_str(&format!(
            " AND (json_type(j.result, '$.retry_artifacts') = 'array' OR NOT \
            (j.tool IN ({marks}) AND (j.status <> 'completed' OR {video})))"
        ));
        for tool in tools {
            args.append(tool)?;
        }
    }
    if section == "translate" {
        sql.push_str(" AND json_extract(j.result, '$.translation_id') IS NULL");
    } else if section == "transcribe" {
        sql.push_str(" AND NOT EXISTS (SELECT 1 FROM transcripts t WHERE t.id = j.id AND t.user_id = j.user_id AND t.deleted IS NOT NULL)");
    }
    sql.push_str(" ORDER BY created DESC, rowid DESC LIMIT ?");
    args.append(page.saturating_add(1))?;
    Ok((sql, args))
}

#[pyfunction]
pub(crate) fn mcp_retry_update(
    saved: &Dict<'_>,
    file: &Value<'_>,
    mid: &Value<'_>,
) -> PyResult<()> {
    saved
        .as_any()
        .get_item("retry_artifacts")?
        .call_method1("remove", (file,))?;
    if mid.is_none() {
        let count = saved
            .as_any()
            .call_method1("get", ("expired_artifacts", 0))?;
        saved.set_item("expired_artifacts", count.add(1)?)?;
    } else {
        let entry = obj!(saved.py(),"mime"=>file.get_item("mime")?,"name"=>file.get_item("name")?,"url"=>format!("/api/media/{mid}"));
        saved
            .as_any()
            .get_item("files")?
            .cast::<PyList>()?
            .append(entry)?;
    }
    Ok(())
}

#[pyfunction]
pub(crate) fn mcp_retry_finish(saved: &Dict<'_>) -> PyResult<&'static str> {
    if saved.as_any().get_item("retry_artifacts")?.is_truthy()? {
        return Ok("Часть файлов MCP не удалось сохранить");
    }
    saved.del_item("retry_artifacts")?;
    Ok(
        if saved
            .as_any()
            .call_method1("get", ("expired_artifacts",))?
            .is_truthy()?
        {
            "Срок хранения части файлов MCP истёк"
        } else {
            ""
        },
    )
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<McpReply>()?;
    m.add_function(wrap_pyfunction!(mcp_decode, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_headers, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_source_card, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_empty_card, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_full_card, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_record_offers, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_tool_names, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_chat_source_card, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_section_catalog, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_history_query, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_retry_update, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_retry_finish, m)?)?;
    Ok(())
}
