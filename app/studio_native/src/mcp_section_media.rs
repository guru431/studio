//! Вложения и задания мультимедийных разделов MCP. Сервер читает потоки и управляет отменой.
use crate::contracts::{clean, mcp_artifacts};
use crate::mcp_activity::{mcp_claim_speech_part, mcp_wait_speech_part};
use crate::mcp_exchange::mcp_entry;
use crate::mcp_permissions::mcp_media_source_check;
use crate::mcp_pipeline::{mcp_job_id, mcp_job_result, mcp_job_status};
use crate::mcp_transfer_policy::{mcp_checked_bytes, mcp_prepare_file};
use crate::mcp_work::mcp_segment_speakers;
use crate::schema::{at, is};
use crate::speech::{labeled_segments, labeled_turns, speech_segments, speech_turns, srt_segments};
use crate::sqlite::Obj;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList, PyString};

type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Pair<'py> = (Obj<'py>, Obj<'py>);
type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Four<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type Upload<'py> = (
    Option<Bound<'py, PyBytes>>,
    Obj<'py>,
    Option<Obj<'py>>,
    bool,
);
type Artifact = (String, String, String);
type Segment = (f64, f64, Option<String>, String);

#[pyfunction]
pub(super) fn mcp_media_target<'py>(
    uid: i64,
    section: &Obj<'py>,
    source: &Dict<'py>,
    mcp: &Obj<'py>,
    checks: Four<'py>,
    invocation: Triple<'py>,
) -> PyResult<Obj<'py>> {
    let item = mcp.call_method1("row", (uid, source.as_any().get_item("server_id")?))?;
    mcp.call_method1("require_destination", (item.get_item("url")?,))?;
    let issue = mcp_media_source_check(uid, section, source, &item, checks)?;
    if issue == Some("changed") {
        return Err(PyErr::from_value(mcp.call_method1(
            "refused",
            ("Подключение или права MCP изменились",),
        )?));
    }
    let (tool, args, select) = invocation;
    if issue.is_none() && !tool.is_none() {
        select.call1((tool, &args))?;
    }
    // Проверяем как настройки источника, так и подготовленные параметры после загрузки.
    if issue.is_some()
        || !args.is_none()
            && item.get_item("protected")?.is_truthy()?
            && mcp.call_method1("has_url", (args,))?.is_truthy()?
    {
        return Err(PyErr::from_value(mcp.call_method1(
            "refused",
            ("Защищённый источник MCP не принимает адреса",),
        )?));
    }
    Ok(item)
}

#[pyfunction]
pub(crate) fn mcp_upload_source<'py>(
    session: &Obj<'py>,
    kind: &str,
    file: &Obj<'py>,
    flags: (bool, bool),
    maximum: usize,
    handlers: Four<'py>,
) -> PyResult<Upload<'py>> {
    let (named, original) = flags;
    let (mcp, policy, audio_type, inline) = handlers;
    let name = mcp_prepare_file(session, kind, file, named, &mcp, &policy)?;
    let png = PyString::new(session.py(), "image/png").into_any();
    if !file.getattr("media_id")?.is_none() {
        return Ok((None, png, None, original));
    }
    let refused = mcp.getattr("refused")?;
    let data = mcp_checked_bytes(&file.getattr("data")?, maximum, &refused)?;
    if kind == "image" {
        return Ok((Some(data), png, name, true));
    }
    let mime = audio_type.call1((file.getattr("mime_type")?, file.getattr("name")?))?;
    if !inline.contains(&mime)? {
        return Err(PyErr::from_value(refused.call1((
            "Выберите звуковой файл MCP",
            "invalid",
            415,
        ))?));
    }
    Ok((Some(data), mime, name, false))
}

#[pyfunction]
pub(crate) fn mcp_mask_source<'py>(
    uid: &Obj<'py>,
    file: &Obj<'py>,
    item: &Obj<'py>,
    policy: &Obj<'py>,
    refused: &Obj<'py>,
    maximum: usize,
) -> PyResult<Option<Bound<'py, PyBytes>>> {
    let id = file.getattr("media_id")?;
    policy.call_method1(
        "require_media",
        (uid, policy.call_method1("mcp_model_trusted", (item,))?, &id),
    )?;
    let data = file.getattr("data")?;
    if id.is_truthy()? {
        if !data.is_none() {
            return Err(PyErr::from_value(refused.call1((
                "Выберите одну маску",
                "invalid",
                422,
            ))?));
        }
        return Ok(None);
    }
    mcp_checked_bytes(&data, maximum, refused).map(Some)
}

#[pyfunction]
pub(crate) fn mcp_voice_parameters<'py>(
    tool: &Obj<'py>,
    args: &Dict<'py>,
    audio: &Obj<'py>,
    text: &Obj<'py>,
    limit: usize,
    check: &Obj<'py>,
    refused: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    if !audio.is_truthy()? || audio.len()? > limit {
        return Err(PyErr::from_value(refused.call1((
            "Образец голоса превышает предел MCP",
            "too_big",
            413,
        ))?));
    }
    let values = obj!(args.py(),"engine"=>"clone","reference_text"=>text);
    let merged = args.copy()?;
    merged.update(values.as_mapping())?;
    check.call1((tool, merged))?;
    Ok(values)
}

pub(super) fn mcp_text_segments(py: Python<'_>, text: &str) -> Vec<Segment> {
    py.detach(|| {
        let rows = srt_segments(text);
        if rows.is_empty() {
            labeled_segments(text)
        } else {
            rows
        }
    })
}

#[pyfunction]
fn mcp_srt_id(data: &Obj<'_>, srt: &str) -> PyResult<Option<String>> {
    Ok(mcp_artifacts(data)?
        .into_iter()
        .find_map(|(id, mime, name)| {
            (mime == srt || name.to_lowercase().ends_with(".srt")).then_some(id)
        }))
}

#[pyfunction]
pub(crate) fn mcp_srt_request<'py>(
    session: &Obj<'py>,
    data: &Obj<'py>,
    mime: &str,
    headers: &Obj<'py>,
) -> PyResult<Option<(String, Dict<'py>)>> {
    let Some(id) = mcp_srt_id(data, mime)? else {
        return Ok(None);
    };
    // Маршрут берём из контракта, а не из недоверенной выдачи.
    let py = session.py();
    let base = session.call_method("headers", (), Some(&obj!(py, "rpc"=>false)))?;
    let fields = headers.call1((base,))?;
    fields.set_item("Accept-Encoding", "identity")?;
    let outgoing = py
        .get_type::<PyDict>()
        .call1((fields,))?
        .cast_into::<PyDict>()?;
    Ok(Some((format!("/artifacts/{id}/content"), outgoing)))
}

#[pyfunction]
pub(crate) fn mcp_srt_text(raw: &[u8]) -> String {
    let content = raw.strip_prefix(b"\xef\xbb\xbf").unwrap_or(raw);
    String::from_utf8_lossy(content).into_owned()
}

#[pyfunction]
pub(crate) fn mcp_transcript_files(
    result: &Obj<'_>,
    allowed: &Obj<'_>,
    srt: &str,
) -> PyResult<Vec<(Artifact, String)>> {
    let mut files = vec![];
    if let Some(data) = at(result, &["structuredContent"]) {
        for (id, mime, name) in mcp_artifacts(&data)? {
            if mime == srt || allowed.contains(&mime)? {
                let part = name.rsplit(['/', '\\']).next().unwrap_or_default();
                let local = if part.is_empty() { "result" } else { part }.to_owned();
                files.push(((id, mime, name), local));
            }
        }
    }
    Ok(files)
}

#[pyfunction]
pub(crate) fn mcp_audio_files(result: &Obj<'_>) -> PyResult<Vec<Artifact>> {
    let Some(data) = at(result, &["structuredContent"]) else {
        return Ok(vec![]);
    };
    Ok(mcp_artifacts(&data)?
        .into_iter()
        .filter(|(_, mime, _)| matches!(mime.as_str(), "audio/wav" | "audio/mpeg"))
        .collect())
}

#[pyfunction]
pub(super) fn mcp_transcript_turns<'py>(
    data: &Obj<'py>,
    text: &str,
) -> PyResult<Option<List<'py>>> {
    let py = data.py();
    if mcp_segment_speakers(data) {
        let (segments, _) = speech_turns(py, speech_segments(data.cast()?)?)?;
        return labeled_turns(py, segments).map(Some);
    }
    let segments = mcp_text_segments(py, text);
    // None запрашивает резервный SRT. Пустой список завершает обработку без запроса.
    if segments.is_empty() && data.is_instance_of::<PyDict>() {
        return Ok(None);
    }
    labeled_turns(py, segments).map(Some)
}

#[pyfunction]
pub(super) fn mcp_srt_turns<'py>(py: Python<'py>, text: &str) -> PyResult<List<'py>> {
    labeled_turns(py, py.detach(|| srt_segments(text)))
}

#[pyfunction]
pub(crate) fn mcp_transcript_fallback<'py>(
    text: &Obj<'py>,
    srt: &str,
    maximum: usize,
    segment: &Obj<'py>,
) -> PyResult<List<'py>> {
    let py = text.py();
    let mut rows = py.detach(|| srt_segments(srt));
    if rows.is_empty() {
        rows = speech_segments(&obj!(py, "text"=>clean(Some(text.clone()),maximum)?))?;
    }
    let parsed = PyList::empty(py);
    for row in rows {
        parsed.append(segment.call1(row)?)?;
    }
    Ok(parsed)
}

#[pyfunction]
pub(super) fn mcp_media_progress<'py>(
    reply: &Dict<'py>,
    active: &Obj<'py>,
    wait: bool,
    refused: &Obj<'py>,
) -> PyResult<Option<Dict<'py>>> {
    let job = reply.call_method1("get", ("structuredContent",))?;
    let state = mcp_job_status(&job, active)?;
    let status = state.as_any().get_item("status")?;
    if status.eq("completed")? {
        return Ok(None);
    }
    if wait && !state.as_any().get_item("active")?.is_truthy()? {
        let error = state.as_any().get_item("error")?;
        let reason = if error.is_truthy()? {
            error
        } else {
            PyString::new(reply.py(), "Задание MCP не завершилось").into_any()
        };
        return Err(PyErr::from_value(refused.call1((reason,))?));
    }
    if status.is_none() {
        return Err(PyErr::from_value(
            refused.call1(("MCP вернул неверное состояние задания",))?,
        ));
    }
    Ok(Some(state))
}

#[pyfunction]
pub(super) fn mcp_media_finished<'py>(
    reply: &Dict<'py>,
    refused: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    if let Some(result) = mcp_job_result(reply)? {
        return Ok(result);
    }
    Err(PyErr::from_value(
        refused.call1(("MCP не вернул результат задания",))?,
    ))
}

#[pyfunction]
pub(crate) fn mcp_cancel_gallery<'py>(
    uid: &Obj<'py>,
    section: &Obj<'py>,
    row: &Obj<'py>,
    active: Pair<'py>,
    actions: Triple<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let (gallery, history) = active;
    let (source, end, refused) = actions;
    if !gallery.contains(row.get_item("status")?)? {
        return Ok(None);
    }
    let rid = row.get_item("id")?;
    if history.contains(&rid)? || !row.get_item("remote_id")?.is_truthy()? {
        return Err(PyErr::from_value(
            refused.call1(("Задание обновляется — попробуйте ещё раз",))?,
        ));
    }
    if section.eq("photo")? {
        // Как у прямого запроса фото, результат отменённого задания просто отбрасываем.
        end.call1((rid, "cancelled", "отменено"))?;
        return Ok(None);
    }
    let py = uid.py();
    let origin = obj!(py, "server_id"=>row.get_item("server_id")?, "tool"=>row.get_item("tool")?, "stamp"=>row.get_item("stamp")?, "arguments"=>PyDict::new(py));
    source.call1((uid, section, origin)).map(Some)
}

#[pyfunction]
pub(crate) fn mcp_gallery_cancelled(
    reply: &Obj<'_>,
    rid: &Obj<'_>,
    end: &Obj<'_>,
    refused: &Obj<'_>,
) -> PyResult<()> {
    if !is(reply, &["structuredContent", "status"], "cancelled") {
        return Err(PyErr::from_value(
            refused.call1(("Сервер MCP пока не подтвердил отмену",))?,
        ));
    }
    end.call1((rid, "cancelled", "отменено"))?;
    Ok(())
}

#[pyfunction]
pub(crate) fn mcp_speech_claim<'py>(
    db: &Obj<'py>,
    session: &Obj<'py>,
    row: &Obj<'py>,
    args: &Obj<'py>,
    tools: &Obj<'py>,
    queue: &Obj<'py>,
    checks: Four<'py>,
) -> PyResult<bool> {
    let (select, allowed, check, refused) = checks;
    let name = row.get_item("tool")?;
    let uid = session.getattr("uid")?;
    let denied = || -> PyResult<PyErr> {
        Ok(PyErr::from_value(
            refused.call1(("Подключение или права MCP изменились",))?,
        ))
    };
    if !tools.is_none() {
        let Some(tool) = mcp_entry(tools, "name", &name, false)? else {
            return Err(denied()?);
        };
        select.call1((tool, args))?;
    }
    if !allowed
        .call1((&uid, session.getattr("sid")?, name))?
        .is_truthy()?
    {
        return Err(denied()?);
    }
    check.call1((uid,))?;
    // После отправки повтор может создать второе задание.
    Ok(mcp_claim_speech_part(db, &row.get_item("id")?, queue)? != 0)
}

#[pyfunction]
pub(crate) fn mcp_speech_remote<'py>(
    db: &Obj<'py>,
    rid: &Obj<'py>,
    jobs: bool,
    result: &Dict<'py>,
) -> PyResult<bool> {
    let Some(remote) = jobs.then(|| mcp_job_id(result)).flatten() else {
        return Ok(false);
    };
    mcp_wait_speech_part(db, &PyString::new(db.py(), &remote), rid)?;
    Ok(true)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(mcp_media_target, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_upload_source, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_mask_source, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_voice_parameters, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_srt_id, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_srt_request, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_srt_text, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_transcript_files, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_audio_files, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_transcript_turns, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_srt_turns, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_transcript_fallback, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_media_progress, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_media_finished, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_cancel_gallery, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_gallery_cancelled, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_speech_claim, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_speech_remote, m)?)?;
    Ok(())
}
