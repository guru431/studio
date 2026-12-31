//! Общие переходы очередей озвучки и распознавания. Отмена и SQLite остаются на цикле сервера.
use crate::agent_json::json_encode;
use crate::narration::speech_outcome;
use pyo3::prelude::*;
use pyo3::types::PySet;
use pyo3::types::{PyDict, PyList};
type Value<'py> = Bound<'py, PyAny>;
type List<'py> = Bound<'py, PyList>;
type Dict<'py> = Bound<'py, PyDict>;

#[pyfunction]
pub(super) fn audio_queue_ahead<'py>(
    row: &Value<'py>,
    speech_key: Option<&str>,
) -> PyResult<(String, Value<'py>)> {
    let (table, field, key) = if let Some(field) = speech_key.filter(|s| !s.is_empty()) {
        let queued = row.get_item("queued")?;
        (
            "speeches",
            field,
            if queued.is_none() {
                row.get_item("created")?
            } else {
                queued
            },
        )
    } else {
        ("transcripts", "created", row.get_item("created")?)
    };
    Ok((
        format!(
            "SELECT COUNT(*) FROM {table} WHERE user_id = ? AND state = 'queued' \
                 AND ({field} < ? OR ({field} = ? AND id < ?))"
        ),
        (row.get_item("user_id")?, &key, &key, row.get_item("id")?)
            .into_pyobject(row.py())?
            .into_any(),
    ))
}

#[pyfunction]
pub(super) fn audio_queue_drop<'py>(
    speech: bool,
    uid: &Value<'py>,
    ident: &Value<'py>,
    chat: &Value<'py>,
) -> PyResult<(String, Value<'py>)> {
    let table = if speech { "speeches" } else { "transcripts" };
    let py = uid.py();
    let (condition, params) = if ident.is_truthy()? {
        (" AND id = ?", (uid, ident).into_pyobject(py)?.into_any())
    } else if speech && chat.is_truthy()? {
        (
            " AND chat_id = ?",
            (uid, chat).into_pyobject(py)?.into_any(),
        )
    } else {
        ("", (uid,).into_pyobject(py)?.into_any())
    };
    Ok((
        format!("SELECT id FROM {table} WHERE user_id = ? AND state = 'queued'{condition}"),
        params,
    ))
}

#[pyfunction]
pub(super) fn audio_resume<'py>(
    rows: &Value<'py>,
    epochs: &Dict<'py>,
    snapshot: &Value<'py>,
) -> PyResult<Bound<'py, PySet>> {
    let owners = PySet::empty(rows.py())?;
    for row in rows.try_iter()? {
        let row = row?;
        let owner = row.get_item("user_id")?;
        epochs.set_item(row.get_item("id")?, snapshot.call1((&owner,))?)?;
        owners.add(owner)?;
    }
    Ok(owners)
}

#[pyfunction]
pub(super) fn audio_active_jobs<'py>(
    jobs: &Dict<'py>,
    uid: &Value<'py>,
    rows: &Value<'py>,
) -> PyResult<List<'py>> {
    let active = PyList::empty(jobs.py());
    let check = |job: Value<'py>| -> PyResult<()> {
        if uid.is_none() || job.getattr("user_id")?.eq(uid)? {
            let task = job.getattr("task")?;
            if !task.is_none() && !task.call_method0("done")?.is_truthy()? {
                active.append(job)?;
            }
        }
        Ok(())
    };
    if rows.is_none() {
        for (_, job) in jobs {
            check(job)?;
        }
    } else {
        for row in rows.try_iter()? {
            if let Some(job) = jobs.get_item(row?.get_item("id")?)? {
                check(job)?;
            }
        }
    }
    Ok(active)
}

// Повторная отмена ждёт окончания уборки, не прерывая её второй раз.
#[pyfunction]
pub(super) fn audio_stop_plan<'py>(
    jobs: &Value<'py>,
    requested: bool,
) -> PyResult<(List<'py>, List<'py>)> {
    let cancel = PyList::empty(jobs.py());
    let wait = PyList::empty(jobs.py());
    for job in jobs.try_iter()? {
        let job = job?;
        let task = job.getattr("task")?;
        if !job.getattr("by_user")?.is_truthy()? {
            if requested {
                job.setattr("by_user", true)?;
            }
            cancel.append(&task)?;
        }
        wait.append(task)?;
    }
    Ok((cancel, wait))
}

#[pyfunction]
pub(super) fn audio_unstarted(
    jobs: &Dict<'_>,
    job: &Value<'_>,
    interrupted: &str,
) -> PyResult<Option<(&'static str, String)>> {
    if !jobs
        .get_item(job.getattr("id")?)?
        .is_some_and(|j| j.is(job))
    {
        return Ok(None);
    }
    Ok(Some(if job.getattr("by_user")?.is_truthy()? {
        ("cancelled", "отменено".to_owned())
    } else {
        ("error", interrupted.to_owned())
    }))
}

#[pyfunction]
pub(super) fn audio_wait(
    job: &Value<'_>,
    since: Option<f64>,
    now: f64,
    timeout: f64,
    label: Option<&str>,
) -> PyResult<Option<f64>> {
    let since = since.unwrap_or(now);
    if now - since >= timeout {
        return Ok(None);
    }
    let stage = label.map_or_else(|| "жду карту".to_owned(), |s| format!("жду карту · {s}"));
    job.setattr("stage", stage)?;
    job.setattr("stage_at", since)?;
    Ok(Some(since))
}

#[pyfunction]
pub(super) fn audio_initial<'py>(
    row: &Value<'py>,
    uid: &Value<'py>,
    conn: &Value<'py>,
    source: &Value<'py>,
    started: &Value<'py>,
    minutes: &Value<'py>,
    dubbing: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let id = row.get_item("id")?;
    let job = obj!(row.py(),"id"=>&id,"user_id"=>uid,"conn"=>conn,"model"=>row.get_item("model")?,
                  "language"=>row.get_item("language")?,"mcp_source"=>source);
    if minutes.is_none() {
        job.set_item("voice", row.get_item("voice")?)?;
        job.set_item("text", row.get_item("text")?)?;
    } else {
        job.set_item("source_media_id", row.get_item("source_media_id")?)?;
        job.set_item("listen_media_id", row.get_item("listen_media_id")?)?;
        job.set_item("stage_at", started)?;
        job.set_item("minutes_kind", minutes.call_method1("pop", (&id, ""))?)?;
        job.set_item(
            "dubbing",
            dubbing.call_method1("pop", (&id, row.py().None()))?,
        )?;
    }
    Ok(job)
}

#[pyfunction]
pub(super) fn audio_finish<'py>(
    ident: &Value<'py>,
    status: &str,
    detail: &str,
    now: f64,
    extra: &Dict<'py>,
    previous: &Value<'py>,
    note: Option<&str>,
) -> PyResult<(String, List<'py>, Option<Value<'py>>)> {
    let (table, cols, dropped) = if let Some(note) = note {
        let (cols, dropped) = speech_outcome(previous, status, detail, now, extra, note)?;
        ("speeches", cols, dropped)
    } else {
        let cols = obj!(ident.py(),"state"=>status,"detail"=>detail,"finished"=>now);
        cols.update(extra.as_mapping())?;
        ("transcripts", cols, None)
    };
    let mut fields = Vec::with_capacity(cols.len());
    let params = PyList::empty(ident.py());
    for (name, value) in cols {
        let key = name.extract::<&str>()?;
        fields.push(format!("{key} = ?"));
        params.append(value)?;
    }
    params.append(ident)?;
    Ok((
        format!(
            "UPDATE {table} SET {} WHERE id = ? AND finished IS NULL",
            fields.join(", ")
        ),
        params,
        dropped,
    ))
}

pub(super) fn source_fields<'py>(
    conn: &Value<'py>,
    source: &Value<'py>,
) -> PyResult<(Value<'py>, Value<'py>)> {
    let id = if conn.is_truthy()? {
        conn.getattr("id")?
    } else {
        conn.py().None().into_bound(conn.py())
    };
    let encoded = if source.is_truthy()? {
        json_encode(source, true, true, false, None, None)?
    } else {
        source.py().None().into_bound(source.py())
    };
    Ok((id, encoded))
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub(super) fn speech_insert<'py>(
    plan: &List<'py>,
    uid: &Value<'py>,
    conn: &Value<'py>,
    model: &Value<'py>,
    voice: &Value<'py>,
    name: &Value<'py>,
    language: &Value<'py>,
    queued: &Value<'py>,
    source: &Value<'py>,
) -> PyResult<(&'static str, List<'py>)> {
    let (id, source) = source_fields(conn, source)?;
    let rows = PyList::empty(plan.py());
    for part in plan {
        let at = part.get_item(2)?;
        rows.append(PyList::new(
            plan.py(),
            [
                &part.get_item(0)?,
                uid,
                &id,
                model,
                voice,
                name,
                &part.get_item(1)?,
                queued,
                &at,
                &at,
                &part.get_item(3)?,
                &part.get_item(4)?,
                language,
                &source,
            ],
        )?)?;
    }
    Ok((
        "INSERT INTO speeches(id, user_id, connection_id, model, voice, voice_name, text, state, detail, \
         created, queued, chat_id, chat_created, language, mcp_source) \
         VALUES (?, ?, ?, ?, ?, ?, ?, 'queued', ?, ?, ?, ?, ?, ?, ?)",
        rows,
    ))
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub(super) fn transcript_insert<'py>(
    tid: &Value<'py>,
    uid: &Value<'py>,
    conn: &Value<'py>,
    model: &Value<'py>,
    name: &Value<'py>,
    source: &Value<'py>,
    queued: &Value<'py>,
    now: &Value<'py>,
    language: &Value<'py>,
    listen: &Value<'py>,
    mcp: &Value<'py>,
) -> PyResult<(&'static str, Value<'py>)> {
    let (id, mcp) = source_fields(conn, mcp)?;
    Ok((
        "INSERT INTO transcripts(id, user_id, connection_id, model, name, source_media_id, state, detail, \
         created, language, listen_media_id, mcp_source) VALUES (?, ?, ?, ?, ?, ?, 'queued', ?, ?, ?, ?, ?)",
        (
            tid, uid, id, model, name, source, queued, now, language, listen, mcp,
        )
            .into_pyobject(tid.py())?
            .into_any(),
    ))
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub(super) fn transcript_retry<'py>(
    tid: &Value<'py>,
    uid: &Value<'py>,
    conn: &Value<'py>,
    model: &Value<'py>,
    language: &Value<'py>,
    mcp: &Value<'py>,
    queued: &Value<'py>,
    now: &Value<'py>,
) -> PyResult<(&'static str, Value<'py>)> {
    let (id, mcp) = source_fields(conn, mcp)?;
    Ok((
        "UPDATE transcripts SET connection_id = ?, model = ?, language = ?, mcp_source = ?, state = 'queued', \
         detail = ?, created = ?, finished = NULL, duration = NULL WHERE id = ? AND user_id = ?",
        (id, model, language, mcp, queued, now, tid, uid)
            .into_pyobject(tid.py())?
            .into_any(),
    ))
}

#[pyfunction]
pub(super) fn transcript_completed<'py>(
    job: &Value<'py>,
    result: &Value<'py>,
    new_copy: &Value<'py>,
    speakers: &Value<'py>,
    text: &Value<'py>,
) -> PyResult<(List<'py>, Value<'py>)> {
    let files = PyList::empty(job.py());
    let id = job.getattr("id")?;
    let owner = job.getattr("user_id")?;
    for media in job.getattr("files")?.try_iter()? {
        files.append((&id, &owner, media?))?;
    }
    let old = job.getattr("listen_media_id")?;
    let copy = if old.is_truthy()? { &old } else { new_copy };
    let fields = obj!(job.py(),"result_media_id"=>result,"listen_media_id"=>copy,"speakers"=>speakers,"text"=>text);
    Ok((
        files,
        ("done", "готово", fields)
            .into_pyobject(job.py())?
            .into_any(),
    ))
}

#[pyfunction]
pub(super) fn transcript_media<'py>(
    row: &Value<'py>,
    extras: &Value<'py>,
) -> PyResult<Bound<'py, PySet>> {
    let files = PySet::empty(row.py())?;
    for key in ["source_media_id", "result_media_id", "listen_media_id"] {
        files.add(row.get_item(key)?)?;
    }
    for file in extras.try_iter()? {
        files.add(file?.get_item("media_id")?)?;
    }
    files.discard(row.py().None())?;
    files.discard("")?;
    Ok(files)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(audio_queue_ahead, m)?)?;
    m.add_function(wrap_pyfunction!(audio_queue_drop, m)?)?;
    m.add_function(wrap_pyfunction!(audio_resume, m)?)?;
    m.add_function(wrap_pyfunction!(audio_active_jobs, m)?)?;
    m.add_function(wrap_pyfunction!(audio_stop_plan, m)?)?;
    m.add_function(wrap_pyfunction!(audio_unstarted, m)?)?;
    m.add_function(wrap_pyfunction!(audio_wait, m)?)?;
    m.add_function(wrap_pyfunction!(audio_initial, m)?)?;
    m.add_function(wrap_pyfunction!(audio_finish, m)?)?;
    m.add_function(wrap_pyfunction!(speech_insert, m)?)?;
    m.add_function(wrap_pyfunction!(transcript_insert, m)?)?;
    m.add_function(wrap_pyfunction!(transcript_retry, m)?)?;
    m.add_function(wrap_pyfunction!(transcript_completed, m)?)?;
    m.add_function(wrap_pyfunction!(transcript_media, m)?)?;
    Ok(())
}
