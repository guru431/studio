//! Контракты файлов MCP, согласие владельца, проверка частичной загрузки и разбор сегментов речи.
use crate::binary::base64_data;
use crate::contracts::mcp_state;
use crate::contracts::{mcp_first_text, mcp_result_text};
use crate::dialog_rules::{mcp_upload_checksum, mcp_upload_verified};
use crate::discovery::mcp_accepts_name;
use crate::mcp_activity::mcp_file_permission;
use crate::mcp_delivery::{mcp_chunk_size, mcp_upload_part, mcp_upload_ranges};
use crate::mcp_registry::mcp_call_access;
use crate::mcp_section_media::mcp_text_segments;
use crate::mcp_session::mcp_cache_put;
use crate::mcp_work::mcp_attachment_consent;
use crate::speech::speech_segments;
use crate::sqlite::Obj;
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList, PySlice, PyString};

type Dict<'py> = Bound<'py, PyDict>;
type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Four<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type Checks<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);

#[pyfunction]
pub(super) fn mcp_check_invocation<'py>(
    state: &Obj<'py>,
    request: (Obj<'py>, Obj<'py>, Obj<'py>, bool),
    checks: Four<'py>,
    refused: &Obj<'py>,
    off: &Obj<'py>,
    web: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let (session, tool, spec, unified) = request;
    let selected = mcp_call_access(state, &session, &tool, &spec, unified, checks)?;
    let error = match selected.extract::<&str>().ok() {
        Some("server") => refused.call1(("MCP выключен в этом диалоге",))?,
        Some("off") => refused.call1((off,))?,
        Some("denied") => refused.call1(("Нет доступа к инструменту MCP",))?,
        Some("protected") => refused.call1((
            "Инструмент несовместим с защищённым источником",
            "protected",
        ))?,
        Some("web") => refused.call1((web,))?,
        Some("search") => refused.call1(("MCP недоступен для автоматического поиска",))?,
        _ => return Ok(selected),
    };
    Err(PyErr::from_value(error))
}

#[pyfunction]
pub(super) fn mcp_allow_files<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    row: &Obj<'py>,
    body: &Obj<'py>,
    labels: (Obj<'py>, String),
    checks: Checks<'py>,
) -> PyResult<()> {
    let (upload, denied) = labels;
    let (mcp, routed, allowed, stamp, consent) = checks;
    let sid = body.getattr("server_id")?;
    let item = mcp.call_method1("row", (uid, &sid))?;
    if !item.get_item("enabled")?.is_truthy()? {
        return Err(PyErr::from_value(mcp.call_method1(
            "refused",
            ("Подключение MCP не найдено", "not_found", 404),
        )?));
    }
    let allow = body.getattr("allow")?.is_truthy()?;
    if allow
        && routed
            .call1((uid, row.get_item("connection_id")?))?
            .is_truthy()?
    {
        return Err(PyErr::from_value(mcp.call_method1(
            "refused",
            (
                "Вложения, защищённые Cleaner, нельзя передавать через MCP",
                "cleaner_forced",
            ),
        )?));
    }
    if allow && !allowed.call1((uid, &sid, upload))?.is_truthy()? {
        return Err(PyErr::from_value(
            mcp.call_method1("refused", ("Нет доступа к инструменту MCP",))?,
        ));
    }
    let key = stamp.call1((item.get_item("secret_enc")?,))?;
    let data = mcp_attachment_consent(
        consent.call1((row,))?.cast()?,
        &sid,
        key.extract()?,
        allow,
        &denied,
    )?;
    mcp_file_permission(db, &data, &row.get_item("id")?)
}

#[pyfunction]
pub(super) fn mcp_checked_bytes<'py>(
    value: &Obj<'py>,
    maximum: usize,
    refused: &Obj<'py>,
) -> PyResult<Bound<'py, PyBytes>> {
    let py = value.py();
    let raw = if value.is_truthy()? {
        value.clone()
    } else {
        PyString::new(py, "").into_any()
    };
    let data = match base64_data(&raw) {
        Ok(bytes) => bytes,
        Err(e) if e.is_instance_of::<PyValueError>(py) => {
            return Err(PyErr::from_value(refused.call1((
                "Неверные данные файла MCP",
                "invalid",
                422,
            ))?));
        }
        Err(e) => return Err(e),
    };
    if data.as_bytes().is_empty() || data.as_bytes().len() > maximum {
        let message = format!(
            "Файл MCP должен быть непустым и не больше {} МиБ",
            maximum >> 20
        );
        return Err(PyErr::from_value(refused.call1((message, "too_big", 413))?));
    }
    Ok(data)
}

#[pyfunction]
pub(super) fn mcp_prepare_file<'py>(
    session: &Obj<'py>,
    kind: &str,
    file: &Obj<'py>,
    named: bool,
    mcp: &Obj<'py>,
    policy: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let media = file.getattr("media_id")?;
    if !media.is_none() {
        let uid = session.getattr("uid")?;
        let item = mcp.call_method1("row", (&uid, session.getattr("sid")?))?;
        policy.call_method1(
            "require_media",
            (
                uid,
                policy.call_method1("mcp_model_trusted", (item,))?,
                media,
            ),
        )?;
        if kind != "image" || !file.getattr("data")?.is_none() {
            return Err(PyErr::from_value(mcp.call_method1(
                "refused",
                ("Выберите одно исходное фото", "invalid", 422),
            )?));
        }
    } else if named {
        let name = file.getattr("name")?;
        if name.is_instance_of::<PyString>() {
            let name = name.call_method0("strip")?;
            return Ok(name.is_truthy()?.then_some(name));
        }
    }
    Ok(None)
}

fn mcp_chunk_offer<'py>(plan: &Obj<'py>, uploaded: &Obj<'py>) -> PyResult<(Obj<'py>, Obj<'py>)> {
    let aid = uploaded.call1((plan,))?.get_item("id")?;
    let offered = plan
        .get_item("structuredContent")?
        .call_method1("get", ("chunk_size",))?;
    Ok((aid, offered))
}

#[pyfunction]
fn mcp_chunk_plan<'py>(
    plan: &Obj<'py>,
    total: usize,
    maximum: usize,
    uploaded: &Obj<'py>,
    refused: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let (aid, offered) = mcp_chunk_offer(plan, uploaded)?;
    let Some(ranges) = mcp_upload_ranges(total, &offered, maximum)? else {
        return Err(PyErr::from_value(
            refused.call1(("MCP вернул неверные параметры загрузки",))?,
        ));
    };
    (aid, ranges).into_bound_py_any(plan.py())
}

#[pyfunction]
pub(crate) fn mcp_chunk_fallback<'py>(
    error: &Obj<'py>,
    transfer: &Obj<'py>,
    allow: &Obj<'py>,
    name: &Obj<'py>,
    tool: &str,
    refused: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    if !error.getattr("status_code")?.eq(413)? {
        return Err(PyErr::from_value(error.clone()));
    }
    if transfer.is_none() || !allow.is_none() && !allow.call0()?.is_truthy()? {
        return Err(PyErr::from_value(refused.call1((
            "Файл больше предела сервера MCP",
            "too_big",
            413,
        ))?));
    }
    let tools = PyList::new(error.py(), [transfer])?;
    Ok(mcp_accepts_name(&tools, tool)?.then(|| name.clone()))
}

// Готовим только очередную порцию, когда сервер подтвердил предыдущую.
// После последней порции заново проверяем согласие и завершаем передачу.
#[pyclass]
pub(crate) struct McpChunkTransfer {
    aid: Py<PyAny>,
    data: Py<PyAny>,
    size: usize,
    total: usize,
    offset: usize,
    timeout: usize,
    allow: Py<PyAny>,
    refused: Py<PyAny>,
}

#[pymethods]
impl McpChunkTransfer {
    #[new]
    pub(crate) fn new<'py>(
        plan: &Obj<'py>,
        data: &Obj<'py>,
        maximum: usize,
        timeout: usize,
        checks: Triple<'py>,
    ) -> PyResult<Self> {
        let (uploaded, allow, refused) = checks;
        let (aid, offered) = mcp_chunk_offer(plan, &uploaded)?;
        let Some(size) = mcp_chunk_size(&offered, maximum)? else {
            return Err(PyErr::from_value(
                refused.call1(("MCP вернул неверные параметры загрузки",))?,
            ));
        };
        Ok(Self {
            aid: aid.unbind(),
            data: data.clone().unbind(),
            size,
            total: data.len()?,
            offset: 0,
            timeout,
            allow: allow.unbind(),
            refused: refused.unbind(),
        })
    }

    pub(crate) fn request<'py>(
        &self,
        py: Python<'py>,
    ) -> PyResult<(&'static str, String, Dict<'py>)> {
        let aid = self.aid.bind(py);
        let data = self.data.bind(py);
        let allow = self.allow.bind(py);
        let checksum = if self.offset == self.total {
            Some(mcp_upload_checksum(data)?)
        } else {
            None
        };
        if !allow.is_none() && !allow.call0()?.is_truthy()? {
            return Err(PyErr::from_value(
                self.refused
                    .bind(py)
                    .call1(("Подключение или права MCP изменились",))?,
            ));
        }
        if let Some(checksum) = checksum {
            let body = obj!(py, "content"=>checksum,"content_type"=>"application/json");
            return Ok(("POST", format!("/artifacts/{aid}/complete"), body));
        }
        let (start, end, range, extra) = mcp_upload_part(self.total, self.offset, self.size);
        let headers = obj!(py,"Content-Range"=>range);
        let content = data.get_item(PySlice::new(py, start as isize, end as isize, 1))?;
        let body = obj!(py,"content"=>content,"headers"=>headers,"timeout"=>self.timeout.saturating_add(extra));
        Ok(("PATCH", format!("/artifacts/{aid}/content"), body))
    }

    pub(crate) fn accept<'py>(
        &mut self,
        code: i64,
        part: &Obj<'py>,
        failed: &Obj<'py>,
    ) -> PyResult<Option<Dict<'py>>> {
        let py = part.py();
        let end = (self.offset < self.total)
            .then(|| self.offset.saturating_add(self.size).min(self.total));
        mcp_chunk_receipt(
            code,
            part,
            self.aid.bind(py),
            &end.into_bound_py_any(py)?,
            failed,
            self.refused.bind(py),
        )?;
        if let Some(end) = end {
            self.offset = end;
            Ok(None)
        } else {
            Ok(Some(obj!(py,"structuredContent"=>part)))
        }
    }
}

#[pyfunction]
fn mcp_chunk_receipt(
    code: i64,
    part: &Obj<'_>,
    aid: &Obj<'_>,
    end: &Obj<'_>,
    failed: &Obj<'_>,
    refused: &Obj<'_>,
) -> PyResult<()> {
    if code != 200 {
        return Err(PyErr::from_value(failed.call1((code, part))?));
    }
    if !mcp_upload_verified(part, aid, end)? {
        return Err(PyErr::from_value(
            refused.call1(("MCP не подтвердил загрузку файла",))?,
        ));
    }
    Ok(())
}

#[pyfunction]
pub(crate) fn mcp_transcript_source<'py>(
    result: &Obj<'py>,
    speech: &Obj<'py>,
    maximum: usize,
) -> PyResult<Obj<'py>> {
    let py = result.py();
    let value = result.call_method1("get", ("structuredContent",))?;
    let data = value.cast::<PyDict>().ok();
    let (mut text, fields) = if let Some(data) = data {
        (
            mcp_result_text(py, data, 60000)?,
            obj!(py,"segments"=>data.get_item("segments")?),
        )
    } else {
        (py.None().into_bound(py), PyDict::new(py))
    };
    if !text.is_truthy()? {
        text = mcp_first_text(result, maximum)?.into_bound_py_any(py)?;
    }
    let rows = speech_segments(&fields)?;
    let segment = speech.getattr("Segment")?;
    let parsed = PyList::empty(py);
    if rows.is_empty() {
        let text = text.extract::<&str>()?;
        for row in mcp_text_segments(py, text) {
            parsed.append(segment.call1(row)?)?;
        }
    } else {
        for (start, end, speaker, mut words) in rows {
            if let Some((cut, _)) = words.char_indices().nth(maximum) {
                words.truncate(cut);
            }
            parsed.append(segment.call1((start, end, speaker, words))?)?;
        }
    }
    (data, text, parsed).into_bound_py_any(py)
}

#[pyfunction]
pub(crate) fn mcp_contract_headers<'py>(
    session: &Obj<'py>,
    headers: &Obj<'py>,
    content: &Obj<'py>,
    content_type: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let py = session.py();
    let base = session.call_method("headers", (), Some(&obj!(py,"rpc"=>false)))?;
    let result = PyDict::new(py);
    result.call_method1("update", (base,))?;
    if headers.is_truthy()? {
        result.call_method1("update", (headers,))?;
    }
    result.set_item("Accept", "application/json")?;
    if !content.is_none() {
        result.set_item("Content-Type", content_type)?;
    }
    Ok(result)
}

#[pyfunction]
pub(crate) fn mcp_status_cached<'py>(
    cache: &Dict<'py>,
    key: &Obj<'py>,
    now: &Obj<'py>,
    lifetime: f64,
) -> PyResult<Option<Obj<'py>>> {
    let Some(hit) = cache.get_item(key)? else {
        return Ok(None);
    };
    if !hit.is_none()
        && now.call0()?.extract::<f64>()? - hit.get_item(0)?.extract::<f64>()? < lifetime
    {
        return Ok(Some(hit.get_item(1)?));
    }
    Ok(None)
}

#[pyfunction]
fn mcp_status_save<'py>(
    cache: &Dict<'py>,
    key: &Obj<'py>,
    value: &Obj<'py>,
    now: &Obj<'py>,
    maximum: usize,
    failed: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = cache.py();
    let result = if value.is_truthy()? {
        value.clone()
    } else {
        obj!(py,"state"=>"down","queue"=>0,"message"=>failed).into_any()
    };
    let entry = (now.call0()?, &result).into_bound_py_any(py)?;
    mcp_cache_put(cache, key, &entry, maximum)?;
    Ok(result)
}

#[pyfunction]
pub(crate) fn mcp_status_response<'py>(
    cache: &Dict<'py>,
    key: &Obj<'py>,
    reply: Option<(i64, Obj<'py>)>,
    settings: (Obj<'py>, usize, usize),
    now: &Obj<'py>,
    maximum: usize,
    failed: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = cache.py();
    let (states, queue, message) = settings;
    let value = match reply {
        Some((200, body)) => mcp_state(py, &body, &states, queue, message)?,
        _ => None,
    };
    let value = value.into_bound_py_any(py)?;
    mcp_status_save(cache, key, &value, now, maximum, failed)
}

#[pyfunction]
pub(super) fn mcp_status_list<'py>(items: &Obj<'py>, found: &Obj<'py>) -> PyResult<Dict<'py>> {
    let result = PyDict::new(items.py());
    for (row, value) in items.try_iter()?.zip(found.try_iter()?) {
        let (row, value) = (row?, value?);
        if !value.is_none() {
            result.set_item(row.get_item("id")?.str()?, value)?;
        }
    }
    Ok(result)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<McpChunkTransfer>()?;
    m.add_function(wrap_pyfunction!(mcp_chunk_fallback, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_check_invocation, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_allow_files, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_checked_bytes, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_prepare_file, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_chunk_plan, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_chunk_receipt, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_transcript_source, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_contract_headers, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_status_cached, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_status_save, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_status_response, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_status_list, m)?)?;

    Ok(())
}
