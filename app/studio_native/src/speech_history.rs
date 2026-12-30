//! Планирование озвучки из истории, чтение фрагмента и запись правок расшифровки.
use crate::agent_json::json_encode;
use crate::audio_queue::source_fields;
use crate::media_index::media_disposition;
use crate::media_inventory::media_range;
use crate::narration::speech_filename;
use crate::scan_jobs::document_integer;
use crate::speech_records::{speech_chat_cursor, speech_clip_limit, speech_previous};
use crate::transcript::apply_edits;
use crate::transcript_history::{transcript_edits, transcript_name};
use crate::uploads::audio_type;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyTuple};
use pyo3::types::{PyDict, PyList};
type Value<'py> = Bound<'py, PyAny>;
type List<'py> = Bound<'py, PyList>;
type Dict<'py> = Bound<'py, PyDict>;

#[pyfunction]
pub(super) fn speech_latest<'py>(
    uid: &Value<'py>,
    conn: &Value<'py>,
    model: &Value<'py>,
    order: &str,
) -> PyResult<(String, Value<'py>)> {
    let completed = if conn.getattr("kind")?.eq("srvllm")? {
        ""
    } else {
        " AND state = 'done'"
    };
    let params = (uid, conn.getattr("id")?, model).into_pyobject(uid.py())?;
    Ok((
        format!(
            "SELECT voice FROM speeches WHERE user_id = ? AND connection_id = ? AND model = ? \
                 AND deleted IS NULL{completed} ORDER BY {order} DESC, rowid DESC LIMIT 1"
        ),
        params.into_any(),
    ))
}

#[pyfunction]
pub(super) fn speech_chat_query<'py>(
    uid: &Value<'py>,
    before: &Value<'py>,
    ident: &Value<'py>,
    limit: &Value<'py>,
) -> PyResult<(String, Bound<'py, PyTuple>)> {
    let (cursor, params) = speech_chat_cursor(uid, before, ident, limit)?;
    Ok((
        format!(
            "SELECT chat_id FROM speeches WHERE user_id = ? AND deleted IS NULL{cursor} \
                 GROUP BY chat_id ORDER BY chat_created DESC, chat_id DESC LIMIT ?"
        ),
        params,
    ))
}

#[pyfunction]
pub(super) fn speech_source_refusal<'py>(
    servers: &Value<'py>,
    restriction: &Value<'py>,
    code: &str,
    message: &Value<'py>,
    external: &Value<'py>,
) -> PyResult<Option<Value<'py>>> {
    if !servers.is_truthy()? {
        return Ok(None);
    }
    if restriction.is_truthy()? {
        for server in servers.try_iter()? {
            if !external.call1((server?.get_item("url")?,))?.is_truthy()? {
                return Ok(Some(
                    obj!(servers.py(),"code"=>"read_mcp_internal","message"=>message).into_any(),
                ));
            }
        }
        return Ok(Some(restriction.clone()));
    }
    Ok(Some(
        obj!(servers.py(),"code"=>code,"message"=>message).into_any(),
    ))
}

#[pyfunction]
pub(super) fn speech_origin<'py>(uid: &Value<'py>, origin: &Value<'py>) -> PyResult<Value<'py>> {
    let answer = "SELECT m.cleaner_request FROM messages m JOIN chats c ON c.id = m.chat_id \
                WHERE m.id = ? AND c.user_id = ?";
    let dialog = "SELECT connection_id FROM chats WHERE user_id = ? AND (id = ? OR id = \
                (SELECT chat_id FROM messages WHERE id = ?))";
    Ok(((answer, (origin, uid)), (dialog, (uid, origin, origin)))
        .into_pyobject(uid.py())?
        .into_any())
}

// Для прежних записей без контекста и сохранённой отметки сервер проверяет ещё доступное подключение.
#[pyfunction]
pub(super) fn speech_translation_routed(row: &Value<'_>) -> PyResult<Option<bool>> {
    if row.is_none() {
        return Ok(Some(false));
    }
    if row.get_item("has_context")?.is_truthy()? {
        return Ok(Some(true));
    }
    let used = row.get_item("cleaner_used")?;
    if !used.is_none() {
        return Ok(Some(used.is_truthy()?));
    }
    Ok(row.get_item("connection_id")?.is_none().then_some(false))
}

#[pyfunction]
pub(super) fn speech_patch<'py>(
    row: &Value<'py>,
    kept: &Value<'py>,
    fields: &Value<'py>,
    queued: &Value<'py>,
    now: &Value<'py>,
) -> PyResult<(&'static str, Value<'py>)> {
    let previous = speech_previous(row, kept)?;
    let (connection, source) = source_fields(&fields.get_item(1)?, &fields.get_item(6)?)?;
    let args = (
        fields.get_item(0)?,
        connection,
        fields.get_item(2)?,
        fields.get_item(3)?,
        fields.get_item(4)?,
        fields.get_item(5)?,
        queued,
        now,
        previous,
        row.get_item("media_id")?,
        source,
        row.get_item("id")?,
    )
        .into_pyobject(row.py())?;
    Ok((
        "UPDATE speeches SET text = ?, connection_id = ?, model = ?, voice = ?, voice_name = ?, language = ?, \
         state = 'queued', detail = ?, media_id = NULL, duration = NULL, finished = NULL, queued = ?, \
         previous = ?, previous_media_id = ?, mcp_source = ? WHERE id = ?",
        args.into_any(),
    ))
}

#[pyfunction]
pub(super) fn speech_download_headers<'py>(
    py: Python<'py>,
    filename: &str,
    limit: usize,
    extension: &str,
) -> PyResult<Dict<'py>> {
    let stem = speech_filename(filename, limit);
    let name = format!("{}.{extension}", stem.strip_suffix(".mp3").unwrap_or(&stem));
    Ok(obj!(py,"Content-Disposition"=>media_disposition(&name),"Cache-Control"=>"no-store"))
}

type Part<'py> = (Bound<'py, PyBytes>, u16, Option<&'static str>, Dict<'py>);

#[pyfunction]
pub(super) fn speech_part<'py>(
    data: &Bound<'py, PyBytes>,
    suffix: &str,
    spec: Option<&str>,
) -> PyResult<Part<'py>> {
    let py = data.py();
    let bytes = data.as_bytes();
    let (status, start, length, fields) = media_range(py, spec, bytes.len() as u64)?;
    let headers = obj!(py,"Cache-Control"=>"no-store","Accept-Ranges"=>"bytes");
    headers.update(fields.as_mapping())?;
    let mime = if suffix == ".wav" {
        "audio/wav"
    } else {
        "audio/mpeg"
    };
    let body = if length == bytes.len() as u64 {
        data.clone()
    } else {
        PyBytes::new(py, &bytes[start as usize..(start + length) as usize])
    };
    Ok((body, status, (status != 416).then_some(mime), headers))
}

type Cached<'py> = (Option<Value<'py>>, Option<Value<'py>>);

#[pyfunction]
pub(super) fn speech_cached_limits<'py>(
    conn: &Value<'py>,
    configured: &Value<'py>,
    cache: &Dict<'py>,
    now: f64,
    ttl: f64,
    limits: &Value<'py>,
    fallback: &Value<'py>,
) -> PyResult<Cached<'py>> {
    if !configured.is_none() {
        return Ok((None, Some(limits.call1((configured,))?)));
    }
    if !conn.getattr("s06")?.is_truthy()? && !conn.getattr("kind")?.eq("srvllm")? {
        return Ok((None, Some(fallback.clone())));
    }
    let key = (conn.getattr("id")?, conn.getattr("base_url")?)
        .into_pyobject(conn.py())?
        .into_any();
    if let Some(cached) = cache.get_item(&key)? {
        if !cached.is_none() && now - cached.get_item(0)?.extract::<f64>()? < ttl {
            return Ok((None, Some(cached.get_item(1)?)));
        }
    }
    Ok((Some(key), None))
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub(super) fn speech_store_limits<'py>(
    cache: &Dict<'py>,
    key: &Value<'py>,
    status: u16,
    body: &Value<'py>,
    minimum: i64,
    limits: &Value<'py>,
    fallback: &Value<'py>,
    now: f64,
) -> PyResult<Value<'py>> {
    let (cacheable, seconds) = speech_clip_limit(status, body, minimum)?;
    if !cacheable {
        return Ok(fallback.clone());
    }
    let found = match seconds {
        Some(value) if value.is_truthy()? => limits.call1((value,))?,
        _ => fallback.clone(),
    };
    cache.set_item(key, (now, &found))?;
    Ok(found)
}

fn header<'py>(headers: &Value<'py>, name: &str) -> PyResult<Value<'py>> {
    headers.call_method1("get", (name, ""))
}

type HeaderFields<'py> = (Value<'py>, Option<u64>, Option<Value<'py>>);

#[pyfunction]
pub(super) fn transcript_headers<'py>(headers: &Value<'py>) -> PyResult<HeaderFields<'py>> {
    let unquote = headers.py().import("urllib.parse")?.getattr("unquote")?;
    let language = unquote
        .call1((header(headers, "x-studio-language")?,))?
        .call_method0("strip")?;
    let mut model = unquote.call1((header(headers, "x-studio-model-encoded")?,))?;
    if !model.is_truthy()? {
        model = header(headers, "x-studio-model")?;
    }
    let connection = document_integer(header(headers, "x-studio-connection")?.extract()?, 19);
    Ok((language, connection, model.is_truthy()?.then_some(model)))
}

type TranscriptInput<'py> = (String, Option<String>, Option<u64>, Value<'py>);

#[pyfunction]
pub(super) fn transcript_file_info<'py>(
    headers: &Value<'py>,
    maximum: usize,
    extensions: &Dict<'py>,
) -> PyResult<TranscriptInput<'py>> {
    let name = transcript_name(
        headers.py(),
        header(headers, "x-studio-name")?.extract()?,
        maximum,
    )?;
    let mime = audio_type(
        header(headers, "content-type")?.extract()?,
        &name,
        extensions,
    )?;
    let length = document_integer(header(headers, "content-length")?.extract()?, 19);
    Ok((name, mime, length, header(headers, "x-studio-minutes")?))
}

#[pyfunction]
pub(super) fn transcript_patch<'py>(
    row: &Value<'py>,
    segments: &List<'py>,
    checked: &Dict<'py>,
    prefix: &str,
    suffix: &str,
) -> PyResult<(List<'py>, Option<Value<'py>>, String)> {
    let edits = transcript_edits(&row.get_item("edits")?)?;
    let (shown, edited, text) = apply_edits(segments, &edits, checked, prefix, suffix)?;
    let stored = if edited {
        Some(json_encode(&edits, false, true, false, None, None)?)
    } else {
        None
    };
    Ok((shown, stored, text))
}

#[pyfunction]
pub(super) fn transcript_response(
    row: &Dict<'_>,
    segments: &Value<'_>,
    files: &List<'_>,
) -> PyResult<()> {
    row.set_item("segments", segments)?;
    if !files.is_empty() {
        let listed = PyList::empty(row.py());
        let convert = row.py().get_type::<PyDict>();
        for file in files {
            listed.append(convert.call1((file,))?)?;
        }
        row.set_item("files", listed)?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn transcript_payload<'py>(
    segments: &Value<'py>,
    raw: &Value<'py>,
) -> PyResult<Value<'py>> {
    let data = obj!(segments.py(),"segments"=>segments,"raw"=>raw);
    json_encode(&data, false, true, false, None, None)?.call_method1("encode", ("utf-8",))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(speech_latest, m)?)?;
    m.add_function(wrap_pyfunction!(speech_chat_query, m)?)?;
    m.add_function(wrap_pyfunction!(speech_source_refusal, m)?)?;
    m.add_function(wrap_pyfunction!(speech_origin, m)?)?;
    m.add_function(wrap_pyfunction!(speech_translation_routed, m)?)?;
    m.add_function(wrap_pyfunction!(speech_patch, m)?)?;
    m.add_function(wrap_pyfunction!(speech_download_headers, m)?)?;
    m.add_function(wrap_pyfunction!(speech_part, m)?)?;
    m.add_function(wrap_pyfunction!(speech_cached_limits, m)?)?;
    m.add_function(wrap_pyfunction!(speech_store_limits, m)?)?;
    m.add_function(wrap_pyfunction!(transcript_headers, m)?)?;
    m.add_function(wrap_pyfunction!(transcript_file_info, m)?)?;
    m.add_function(wrap_pyfunction!(transcript_patch, m)?)?;
    m.add_function(wrap_pyfunction!(transcript_response, m)?)?;
    m.add_function(wrap_pyfunction!(transcript_payload, m)?)?;
    Ok(())
}
