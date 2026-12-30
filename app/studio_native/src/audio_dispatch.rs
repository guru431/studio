//! Запуск заданий, состояние очереди озвучек и расшифровок, выбор записей и результатов.
use crate::agent_json::json_decode;
use crate::phrases::speech_phrases;
use pyo3::IntoPyObjectExt;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyTuple};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;

#[pyclass(frozen)]
pub(super) struct AudioDispatch {
    table: &'static str,
    columns: String,
    speech_key: Option<String>,
}

#[pymethods]
impl AudioDispatch {
    #[new]
    fn new(columns: String, speech_key: Option<String>) -> Self {
        let speech_key = speech_key.filter(|s| !s.is_empty());
        Self {
            table: if speech_key.is_some() {
                "speeches"
            } else {
                "transcripts"
            },
            columns,
            speech_key,
        }
    }

    fn row<'py>(&self, uid: i64, ident: Value<'py>) -> (String, (Value<'py>, i64)) {
        (
            format!(
                "SELECT {} FROM {} WHERE id = ? AND user_id = ? AND deleted IS NULL",
                self.columns, self.table
            ),
            (ident, uid),
        )
    }

    pub(super) fn eligible(&self) -> String {
        format!(
            "SELECT id,user_id FROM {} WHERE state='queued' AND deleted IS NULL \
         AND user_id IN (SELECT id FROM users WHERE disabled=0)",
            self.table
        )
    }

    pub(super) fn count<'py>(
        &self,
        uid: i64,
        chat: &Value<'py>,
    ) -> PyResult<(&'static str, Value<'py>)> {
        if self.speech_key.is_some() {
            Ok((
                "SELECT COUNT(DISTINCT chat_id) FROM speeches WHERE user_id = ? AND state IN ('queued', 'working') AND chat_id IS NOT ?",
                (uid, chat).into_bound_py_any(chat.py())?,
            ))
        } else {
            Ok((
                "SELECT COUNT(*) FROM transcripts WHERE user_id = ? AND state = 'queued'",
                (uid,).into_bound_py_any(chat.py())?,
            ))
        }
    }

    pub(super) fn pending(&self, uid: i64, first: bool) -> (String, (i64,)) {
        let columns = if first { self.columns.as_str() } else { "id" };
        let sort = self.speech_key.as_deref().unwrap_or("created");
        let limit = if first { " LIMIT 1" } else { "" };
        (
            format!(
                "SELECT {columns} FROM {} WHERE user_id = ? AND state = 'queued' ORDER BY {sort}, id{limit}",
                self.table
            ),
            (uid,),
        )
    }

    pub(super) fn claim<'py>(
        &self,
        row: &Value<'py>,
        epochs: &Dict<'py>,
        uid: i64,
        snapshot: &Value<'py>,
    ) -> PyResult<Value<'py>> {
        let id = row.get_item("id")?;
        let mut epoch = epochs.call_method1("pop", (&id, row.py().None()))?;
        if !epoch.is_truthy()? {
            epoch = snapshot.call1((uid,))?;
        }
        let label = if self.speech_key.is_some() {
            "готовлю"
        } else {
            "готовлю запись"
        };
        let sql = format!(
            "UPDATE {} SET state = 'working', detail = '{label}' WHERE id = ? AND state = 'queued'",
            self.table
        );
        (epoch, sql, (id,)).into_bound_py_any(row.py())
    }

    #[pyo3(signature=(job,label=None,now=None))]
    pub(super) fn stage<'py>(
        &self,
        job: &Value<'py>,
        label: Option<&Value<'py>>,
        now: Option<&Value<'py>>,
    ) -> PyResult<(String, (Value<'py>, Value<'py>))> {
        if let Some(label) = label {
            job.setattr("stage", label)?;
        }
        if let Some(now) = now {
            job.setattr("stage_at", now)?;
        }
        Ok((
            format!(
                "UPDATE {} SET detail = ? WHERE id = ? AND state = 'working'",
                self.table
            ),
            (job.getattr("stage")?, job.getattr("id")?),
        ))
    }
}

#[pyfunction]
pub(super) fn audio_source<'py>(
    row: &Value<'py>,
    uid: i64,
    get: &Value<'py>,
    refusal: &Value<'py>,
) -> PyResult<(Value<'py>, Value<'py>)> {
    let py = row.py();
    let raw = row.get_item("mcp_source")?;
    let source = if raw.is_truthy()? {
        json_decode(&raw)?
    } else {
        py.None().into_bound(py)
    };
    let mut conn = py.None().into_bound(py);
    if source.is_none() {
        let options = obj!(py,"gate"=>false);
        match get.call((uid, row.get_item("connection_id")?), Some(&options)) {
            Ok(connection) => conn = connection,
            Err(error) if error.is_instance(py, refusal) => {}
            Err(error) => return Err(error),
        }
    }
    Ok((conn, source))
}

#[pyfunction]
pub(super) fn audio_running(job: &Value<'_>) -> PyResult<bool> {
    if job.is_none() {
        return Ok(false);
    }
    let task = job.getattr("task")?;
    Ok(!task.is_none() && !task.call_method0("done")?.is_truthy()?)
}

#[pyfunction]
pub(super) fn audio_failure<'py>(
    error: &Value<'py>,
    kind: &str,
) -> PyResult<(&'static str, Value<'py>, Dict<'py>)> {
    let py = error.py();
    let detail = match kind {
        "expected" => error.str()?.into_any(),
        "http" => {
            let item = error.getattr("detail")?;
            if item.is_instance_of::<PyDict>() {
                item.call_method1("get", ("message", "сбой службы"))?
            } else {
                "сбой службы".into_bound_py_any(py)?
            }
        }
        _ => format!("сбой службы: {}", error.get_type().name()?).into_bound_py_any(py)?,
    };
    Ok(("error", detail, PyDict::new(py)))
}

#[pyfunction]
pub(super) fn speech_plan(
    job: &Value<'_>,
    presets: &Value<'_>,
    phrase_limit: usize,
    external_limit: usize,
    preset_limit: usize,
) -> PyResult<(bool, Vec<String>)> {
    let local = job.getattr("conn")?.getattr("kind")?.eq("srvllm")?;
    let limit = if presets.is_truthy()? {
        preset_limit
    } else if local {
        phrase_limit
    } else {
        external_limit
    };
    Ok((
        local,
        speech_phrases(job.getattr("text")?.extract()?, limit)?,
    ))
}

#[pyfunction]
pub(super) fn speech_piece(job: &Value<'_>, number: usize, total: usize) -> PyResult<String> {
    let label = format!("озвучиваю {number} из {total}");
    job.setattr("stage", &label)?;
    Ok(label)
}

#[pyfunction]
pub(super) fn speech_current_part<'py>(
    job: &Value<'py>,
    index: &Value<'py>,
) -> PyResult<Option<Value<'py>>> {
    if job.is_none() || index.lt(0)? || index.ge(job.getattr("ready")?)? {
        return Ok(None);
    }
    Ok(Some(job.getattr("files")?.get_item(index)?))
}

#[pyfunction]
pub(super) fn speech_blocked(rows: &Value<'_>, terminal: &Value<'_>) -> PyResult<bool> {
    for row in rows.try_iter()? {
        let state = row?.get_item("state")?;
        if !terminal.contains(&state)? && !state.eq("queued")? {
            return Ok(true);
        }
    }
    Ok(false)
}

#[pyfunction]
pub(super) fn speech_edit_error<'py>(
    row: &Value<'py>,
    chat_id: &Value<'py>,
    terminal: &Value<'py>,
) -> PyResult<Option<(u16, Dict<'py>)>> {
    let py = row.py();
    if !terminal.contains(row.get_item("state")?)? {
        return Ok(Some((
            409,
            obj!(py,"code"=>"running","message"=>"дождитесь озвучки или отмените её"),
        )));
    }
    if !chat_id.is_none() && !chat_id.eq(row.get_item("chat_id")?)? {
        return Ok(Some((
            422,
            obj!(py,"code"=>"chat","message"=>"нельзя перенести запись в другой чат"),
        )));
    }
    Ok(None)
}

#[pyfunction]
pub(super) fn speech_pending<'py>(
    row: &Value<'py>,
    sid: &Value<'py>,
) -> PyResult<(Value<'py>, Option<Value<'py>>)> {
    let chat = row.get_item("chat_id")?;
    if !chat.is_truthy()? {
        return Ok((sid.clone(), None));
    }
    let query = ("SELECT 1 FROM speeches WHERE user_id = ? AND chat_id = ? AND id != ? AND state IN ('queued', 'working')",
         (row.get_item("user_id")?,&chat,sid)).into_bound_py_any(row.py())?;
    Ok((chat, Some(query)))
}

#[pyfunction]
pub(super) fn speech_read_route<'py>(
    answer: &Value<'py>,
    row: &Value<'py>,
) -> PyResult<(Option<Value<'py>>, bool)> {
    let id = if row.is_none() {
        None
    } else {
        Some(row.get_item("connection_id")?)
    };
    Ok((
        id,
        !answer.is_none() && answer.get_item("cleaner_request")?.is_truthy()?,
    ))
}

#[pyfunction]
pub(super) fn speech_translation_query<'py>(
    uid: i64,
    origin: Value<'py>,
) -> (&'static str, (Value<'py>, i64)) {
    (
        "SELECT connection_id, cleaner_used, EXISTS (SELECT 1 FROM cleaner_contexts c \
    WHERE c.resource = 'translate' AND c.item_id = t.id AND c.user_id = t.user_id) AS has_context \
    FROM translations t WHERE id = ? AND user_id = ?",
        (origin, uid),
    )
}

#[pyfunction]
pub(super) fn transcript_prepare<'py>(
    job: &Value<'py>,
    duration: f64,
    step: f64,
    source: Value<'py>,
    tmp: Value<'py>,
    whole: Value<'py>,
) -> PyResult<(Value<'py>, bool, Option<&'static str>)> {
    let single = duration <= step;
    let playback = job.getattr("listen_media_id")?.is_truthy()?;
    let compressed = if playback {
        source
    } else if single {
        tmp
    } else {
        whole
    };
    let dub = job.getattr("dubbing")?;
    let action = if dub.is_truthy()? && dub.get_item("mode")?.eq("vot")? {
        Some("original_voice")
    } else if playback {
        None
    } else {
        Some("compress")
    };
    Ok((compressed, single, action))
}

#[pyfunction]
pub(super) fn transcript_display<'py>(
    row: &Value<'py>,
    jobs: &Dict<'py>,
    detail: &Value<'py>,
    waiting: &Value<'py>,
) -> PyResult<Value<'py>> {
    let state = row.get_item("state")?;
    if state.eq("working")? {
        if let Some(job) = jobs.get_item(row.get_item("id")?)?.filter(|v| !v.is_none()) {
            return detail.call1((job,));
        }
    }
    if state.eq("queued")? {
        waiting.call1((row,))
    } else {
        row.get_item("detail")
    }
}

#[pyfunction]
pub(super) fn transcript_retry_selection<'py>(
    row: &Value<'py>,
    fields: &Value<'py>,
) -> PyResult<(bool, Option<Value<'py>>)> {
    let source = row.get_item("mcp_source")?;
    if source.is_truthy()?
        && !fields.contains("mcp")?
        && !fields.contains("connection_id")?
        && !fields.contains("model")?
    {
        return Ok((true, Some(json_decode(&source)?)));
    }
    Ok((false, None))
}

#[pyfunction]
pub(super) fn transcript_legacy_query<'py>(
    rid: &Value<'py>,
) -> PyResult<(String, Bound<'py, PyTuple>)> {
    let mut query = "SELECT j.* FROM mcp_section_jobs j WHERE j.section = 'transcribe' AND j.remote_id IS NULL \
     AND j.status <> 'saving' AND NOT EXISTS (SELECT 1 FROM transcripts t WHERE t.id = j.id)".to_owned();
    let args = if rid.is_none() {
        PyTuple::empty(rid.py())
    } else {
        query.push_str(" AND j.id = ?");
        PyTuple::new(rid.py(), [rid])?
    };
    Ok((query, args))
}

#[pyfunction]
pub(super) fn transcript_file_query<'py>(
    row: &Value<'py>,
    legacy: bool,
) -> PyResult<(&'static str, (Value<'py>, Value<'py>))> {
    let uid = row.get_item("user_id")?;
    let id = row.get_item("id")?;
    if legacy {
        Ok((
            "SELECT m.id, m.mime, m.download_name FROM mcp_section_files f JOIN media m \
            ON m.id = f.media_id AND m.user_id = f.user_id WHERE f.job_id = ? AND f.user_id = ? ORDER BY f.rowid",
            (id, uid),
        ))
    } else {
        Ok((
            "SELECT m.id, m.download_name AS name FROM transcript_files f JOIN media m \
            ON m.id = f.media_id AND m.user_id = f.user_id WHERE f.user_id = ? AND f.transcript_id = ? ORDER BY f.rowid",
            (uid, id),
        ))
    }
}

#[pyfunction]
pub(super) fn transcript_text_query<'py>(
    columns: &str,
    last: Value<'py>,
) -> (String, (Value<'py>,)) {
    (
        format!(
            "SELECT {columns} FROM transcripts WHERE state = 'done' AND result_media_id IS NOT NULL \
     AND (text IS NULL OR edits IS NOT NULL) AND id > ? ORDER BY id LIMIT 1"
        ),
        (last,),
    )
}

#[pyfunction]
pub(super) fn transcript_attachment_query<'py>(
    att_id: &Value<'py>,
    uid: i64,
    name: &Value<'py>,
    mid: &Value<'py>,
    text: &Value<'py>,
    now: &Value<'py>,
    tid: &Value<'py>,
) -> PyResult<(&'static str, Value<'py>)> {
    Ok((
        "INSERT INTO attachments(id, user_id, message_id, kind, name, media_id, text, chars, created, \
        source_transcript_id) VALUES (?, ?, NULL, 'document', ?, ?, ?, ?, ?, ?)",
        (att_id, uid, name, mid, text, text.len()?, now, tid).into_bound_py_any(att_id.py())?,
    ))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(audio_source, m)?)?;
    m.add_function(wrap_pyfunction!(audio_running, m)?)?;
    m.add_function(wrap_pyfunction!(audio_failure, m)?)?;
    m.add_function(wrap_pyfunction!(speech_plan, m)?)?;
    m.add_function(wrap_pyfunction!(speech_piece, m)?)?;
    m.add_function(wrap_pyfunction!(speech_current_part, m)?)?;
    m.add_function(wrap_pyfunction!(speech_blocked, m)?)?;
    m.add_function(wrap_pyfunction!(speech_edit_error, m)?)?;
    m.add_function(wrap_pyfunction!(speech_pending, m)?)?;
    m.add_function(wrap_pyfunction!(speech_read_route, m)?)?;
    m.add_function(wrap_pyfunction!(speech_translation_query, m)?)?;
    m.add_function(wrap_pyfunction!(transcript_prepare, m)?)?;
    m.add_function(wrap_pyfunction!(transcript_display, m)?)?;
    m.add_function(wrap_pyfunction!(transcript_retry_selection, m)?)?;
    m.add_function(wrap_pyfunction!(transcript_legacy_query, m)?)?;
    m.add_function(wrap_pyfunction!(transcript_file_query, m)?)?;
    m.add_function(wrap_pyfunction!(transcript_text_query, m)?)?;
    m.add_function(wrap_pyfunction!(transcript_attachment_query, m)?)?;
    m.add_class::<AudioDispatch>()?;
    Ok(())
}
