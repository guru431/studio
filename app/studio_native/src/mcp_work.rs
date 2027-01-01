//! Параметры запуска разделов MCP, история, файлы и повторы загрузок.
use crate::agent_json::{default_json, json_decode, json_encode};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyString;
use pyo3::types::{PyDict, PyList, PySet};
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Query<'py> = (String, List<'py>);

fn without_text<'py>(args: &Dict<'py>) -> PyResult<Dict<'py>> {
    let copy = args.copy()?;
    copy.call_method1("pop", ("text", args.py().None()))?;
    Ok(copy)
}

#[pyfunction]
pub(super) fn mcp_run_size(
    section: &str,
    record: bool,
    arguments: &Dict<'_>,
    maximum: usize,
) -> PyResult<Option<(bool, usize)>> {
    let text = arguments
        .get_item("text")?
        .filter(|t| section == "speech" && record && t.is_instance_of::<PyString>());
    let params = if let Some(t) = &text {
        if t.len()? > maximum {
            return Ok(None);
        }
        without_text(arguments)?
    } else {
        arguments.clone()
    };
    Ok(Some((
        text.is_some(),
        json_encode(&params, true, false, false, None, None)?.len()?,
    )))
}

#[pyfunction]
pub(crate) fn mcp_run_files(
    files: &Dict<'_>,
    tool: &Value<'_>,
    args: &Dict<'_>,
    voice: &Value<'_>,
) -> PyResult<Option<&'static str>> {
    let fields = tool.get_item("files")?;
    for (key, _) in files {
        if !fields.contains(key)? {
            return Ok(Some("files"));
        }
    }
    if files
        .get_item("mask_artifact_id")?
        .is_some_and(|f| !f.is_none())
        && (!files.contains("artifact_id")?
            || voice.is_truthy()?
            || !args.call_method1("get", ("n", 1))?.eq(1)?)
    {
        return Ok(Some("mask"));
    }
    Ok(None)
}

#[pyfunction]
pub(super) fn mcp_upload_plan<'py>(
    section: &str,
    body: &Value<'py>,
    video: &Value<'py>,
    photo: &Value<'py>,
) -> PyResult<List<'py>> {
    let keep = (section == "video" && video.contains(body.getattr("tool")?)?)
        || (section == "photo" && photo.contains(body.getattr("tool")?)?);
    let files = body.getattr("files")?.cast_into::<PyDict>()?;
    let image = files
        .get_item("mask_artifact_id")?
        .is_some_and(|v| !v.is_none())
        || (body.getattr("record")?.is_truthy()? && keep);
    let out = PyList::empty(body.py());
    for (key, file) in files {
        if !key.eq("mask_artifact_id")? {
            let pair = image && key.eq("artifact_id")?;
            out.append((key, file, pair))?;
        }
    }
    Ok(out)
}

#[pyfunction]
pub(super) fn mcp_speech_batch<'py>(
    parts: &Value<'py>,
    args: &Dict<'py>,
    tool: &Value<'py>,
) -> PyResult<Dict<'py>> {
    Ok(obj!(args.py(),"parts"=>parts,"args"=>without_text(args)?,"jobs"=>tool.get_item("jobs")?))
}

#[pyfunction]
pub(super) fn mcp_speech_next<'py>(raw: &Value<'py>) -> PyResult<(Dict<'py>, Value<'py>)> {
    let batch = json_decode(raw)?.get_item("speech_batch")?;
    let args = batch.get_item("args")?.cast::<PyDict>()?.copy()?;
    args.set_item("text", batch.get_item("parts")?.get_item(0)?)?;
    Ok((args, batch.get_item("jobs")?))
}

type Labels<'py> = (Value<'py>, Value<'py>, Value<'py>);

#[pyfunction]
pub(crate) fn mcp_history_start<'py>(
    rid: &Value<'py>,
    session: &Value<'py>,
    labels: Labels<'py>,
    output: Labels<'py>,
    now: &Value<'py>,
    stamp: &Value<'py>,
    remote: &Value<'py>,
) -> PyResult<Query<'py>> {
    let (section, server, tool) = labels;
    let (model, prompt, metadata) = output;
    let args = PyList::new(
        rid.py(),
        [
            rid.clone(),
            session.getattr("uid")?,
            section,
            session.getattr("sid")?,
            server,
            tool,
            model,
            prompt,
            now.clone(),
            stamp.clone(),
            remote.clone(),
        ],
    )?;
    args.append(if remote.is_truthy()? {
        "queued"
    } else {
        "saving"
    })?;
    args.append(if metadata.is_truthy()? {
        Some(default_json(&metadata)?)
    } else {
        None
    })?;
    Ok(("INSERT INTO mcp_section_jobs(id, user_id, section, server_id, server, tool, model, prompt, \
         created, stamp, remote_id, status, result) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)".to_owned(),args))
}

#[pyfunction]
pub(crate) fn mcp_history_item_query<'py>(
    uid: &Value<'py>,
    section: &Value<'py>,
    rid: &Value<'py>,
) -> PyResult<(String, Labels<'py>)> {
    let mut sql = String::from(
        "SELECT * FROM mcp_section_jobs j WHERE user_id = ? AND section = ? AND id = ?",
    );
    if section.eq("transcribe")? {
        sql.push_str(" AND NOT EXISTS (SELECT 1 FROM transcripts t WHERE t.id = j.id AND t.user_id = j.user_id AND t.deleted IS NOT NULL)");
    }
    Ok((sql, (uid.clone(), section.clone(), rid.clone())))
}

#[pyfunction]
pub(crate) fn mcp_history_delete<'py>(
    uid: &Value<'py>,
    section: &str,
    rid: &Value<'py>,
) -> PyResult<List<'py>> {
    let queries = PyList::empty(uid.py());
    let kind = match section {
        "photo" => Some("images"),
        "video" => Some("videos"),
        _ => None,
    };
    if let Some(kind) = kind {
        queries.append((
            "DELETE FROM chat_shares WHERE user_id = ? AND item_kind = ? AND item_id IN \
                        (SELECT media_id FROM mcp_section_files WHERE job_id = ?)",
            (uid, kind, rid),
        ))?;
    }
    queries.append(("DELETE FROM mcp_section_jobs WHERE id = ?", (rid,)))?;
    Ok(queries)
}

#[pyfunction]
pub(crate) fn mcp_gallery_delete<'py>(
    row: &Value<'py>,
    source: &Value<'py>,
    mask: &Value<'py>,
    share: &Value<'py>,
) -> PyResult<Value<'py>> {
    let uid = row.get_item("user_id")?;
    let job = row.get_item("mcp_job_id")?;
    let mid = row.get_item("media_id")?;
    let queries = PyList::empty(row.py());
    queries.append((
        "DELETE FROM mcp_gallery_trash WHERE id = ? AND user_id = ?",
        (row.get_item("id")?, &uid),
    ))?;
    if share.is_truthy()? && mid.is_truthy()? {
        queries.append((
            "DELETE FROM chat_shares WHERE user_id = ? AND item_kind = ? AND item_id = ?",
            (&uid, share, &mid),
        ))?;
    }
    queries.append((
        "DELETE FROM mcp_section_files WHERE job_id = ? AND user_id = ? AND media_id = ?",
        (&job, uid, mid),
    ))?;
    let remaining = (
        "SELECT result FROM mcp_section_jobs WHERE id = ? AND EXISTS \
        (SELECT 1 FROM mcp_section_files WHERE job_id = ? AND media_id IS NOT ? AND media_id IS NOT ?)",
        (&job, &job, source, mask),
    );
    Ok((queries, remaining).into_pyobject(row.py())?.into_any())
}

#[pyfunction]
pub(crate) fn mcp_gallery_update<'py>(
    remaining: &Value<'py>,
    job: &Value<'py>,
    mid: &Value<'py>,
) -> PyResult<Option<Value<'py>>> {
    let py = job.py();
    if remaining.is_none() {
        return Ok(Some(
            ("DELETE FROM mcp_section_jobs WHERE id = ?", (job,))
                .into_pyobject(py)?
                .into_any(),
        ));
    }
    let raw = remaining.get_item("result")?;
    if !raw.is_truthy()? {
        return Ok(None);
    }
    let result = json_decode(&raw)?;
    let url = format!("/api/media/{mid}");
    let kept = PyList::empty(py);
    for f in result
        .call_method1("get", ("files", PyList::empty(py)))?
        .try_iter()?
    {
        let f = f?;
        if !f.get_item("url")?.eq(url.as_str())? {
            kept.append(f)?;
        }
    }
    result.set_item("files", kept)?;
    let packed = json_encode(&result, false, true, false, None, None)?;
    Ok(Some(
        (
            "UPDATE mcp_section_jobs SET result = ? WHERE id = ?",
            (packed, job),
        )
            .into_pyobject(py)?
            .into_any(),
    ))
}

#[pyfunction]
pub(crate) fn mcp_track_files<'py>(
    job: &Value<'py>,
    uid: &Value<'py>,
    ids: &Value<'py>,
    alive: &Value<'py>,
) -> PyResult<List<'py>> {
    let seen = PySet::empty(uid.py())?;
    let rows = PyList::empty(uid.py());
    for id in ids.try_iter()? {
        let id = id?;
        if id.is_truthy()? && !seen.contains(&id)? {
            seen.add(&id)?;
            if alive.call1((uid, &id))?.is_truthy()? {
                rows.append((job, uid, id))?;
            }
        }
    }
    Ok(rows)
}

#[pyclass(module = "studio_native._core")]
pub(crate) struct McpDownloads {
    section: String,
    batch: bool,
    #[pyo3(get)]
    missing: bool,
    #[pyo3(get)]
    pub(crate) remaining: i64,
    #[pyo3(get)]
    saved: Py<PyList>,
    #[pyo3(get)]
    retryable: Py<PyList>,
    #[pyo3(get)]
    media_ids: Py<PyList>,
}

type DownloadPlan<'py> = (List<'py>, Value<'py>, Dict<'py>, McpDownloads);
type Callbacks<'py> = (Value<'py>, Value<'py>, Value<'py>, Value<'py>);

#[pymethods]
impl McpDownloads {
    #[new]
    fn new(py: Python<'_>, section: String, batch: bool, missing: bool, remaining: i64) -> Self {
        Self {
            section,
            batch,
            missing,
            remaining,
            saved: PyList::empty(py).unbind(),
            retryable: PyList::empty(py).unbind(),
            media_ids: PyList::empty(py).unbind(),
        }
    }

    #[staticmethod]
    pub(crate) fn plan<'py>(
        db: &Value<'py>,
        rid: &Value<'py>,
        section: String,
        data: &Value<'py>,
        output: &Value<'py>,
        ext: &Dict<'py>,
        limit: i64,
    ) -> PyResult<DownloadPlan<'py>> {
        let (plan, missing) =
            crate::mcp_pipeline::mcp_history_files(data, output.get_item("files")?.cast()?, ext)?;
        let (tool, previous, batch, remaining) =
            crate::mcp_store::mcp_download_context(db, rid, limit)?;
        Ok((
            plan,
            tool,
            previous,
            Self::new(db.py(), section, batch, missing, remaining),
        ))
    }

    pub(crate) fn inline<'py>(
        &self,
        file: &Value<'py>,
    ) -> PyResult<Bound<'py, pyo3::types::PyBytes>> {
        let raw = crate::binary::base64_data(&file.get_item("base64")?)?;
        if raw.as_bytes().is_empty() || raw.as_bytes().len() as i64 > self.remaining {
            return Err(PyValueError::new_err("result size"));
        }
        Ok(raw)
    }

    pub(crate) fn stored<'py>(
        &mut self,
        db: &Value<'py>,
        mid: &Value<'py>,
        mime: &str,
        name: &Value<'py>,
    ) -> PyResult<()> {
        self.add(
            mid,
            mime,
            name,
            crate::mcp_activity::mcp_media_size(db, mid)?,
        )
    }

    pub(crate) fn publish<'py>(
        &self,
        db: &Value<'py>,
        uid: &Value<'py>,
        rid: &Value<'py>,
        result: (Dict<'py>, Dict<'py>, Value<'py>),
        types: Labels<'py>,
        callbacks: Callbacks<'py>,
    ) -> PyResult<()> {
        crate::sqlite::write(db, false, || {
            let py = db.py();
            let (output, previous, data) = result;
            let (tool, photos, videos) = types;
            let (clock, store, queue, end) = callbacks;
            let required = self.required(&tool, &photos, &videos)?;
            let finished = if self.section == "video"
                && !previous.call_method1("get", ("video",))?.is_none()
            {
                clock.call0()?
            } else {
                py.None().into_bound(py)
            };
            let progress = (self.missing, self.retryable.bind(py).clone(), finished);
            let (status, words) = crate::mcp_delivery::mcp_job_finish(
                &self.section,
                &output,
                &previous,
                &data,
                self.saved.bind(py),
                progress,
                required,
            )?;
            let result = (
                output,
                previous,
                PyString::new(py, status).into_any(),
                PyString::new(py, words).into_any(),
            );
            crate::mcp_store::mcp_record_download(
                db,
                uid,
                rid,
                &self.section,
                result,
                (self.media_ids.bind(py).clone().into_any(), self.missing),
                (store, queue, end),
            )
        })
    }

    pub(crate) fn failed(&mut self, aid: &Value<'_>, mime: &str, name: &Value<'_>) -> PyResult<()> {
        self.missing = true;
        if aid.is_truthy()?
            && !self.batch
            && ((self.section == "photo" && mime.starts_with("image/"))
                || (self.section == "video" && mime.starts_with("video/")))
        {
            self.retryable
                .bind(aid.py())
                .append(obj!(aid.py(),"id"=>aid,"mime"=>mime,"name"=>name))?;
        }
        Ok(())
    }

    fn add(&mut self, mid: &Value<'_>, mime: &str, name: &Value<'_>, size: i64) -> PyResult<()> {
        self.remaining = self.remaining.saturating_sub(size);
        self.media_ids.bind(mid.py()).append(mid)?;
        self.saved
            .bind(mid.py())
            .append(obj!(mid.py(),"mime"=>mime,"name"=>name,"url"=>format!("/api/media/{mid}")))?;
        Ok(())
    }

    fn required(
        &self,
        tool: &Value<'_>,
        photos: &Value<'_>,
        videos: &Value<'_>,
    ) -> PyResult<Option<&'static str>> {
        Ok(match self.section.as_str() {
            "photo" if photos.contains(tool)? => Some("image/"),
            "video" if videos.contains(tool)? => Some("video/"),
            _ => None,
        })
    }
}

#[pyfunction]
pub(crate) fn mcp_transfer_candidates<'py>(
    chat: &Value<'py>,
    uid: &Value<'py>,
    count: &Value<'py>,
) -> PyResult<Value<'py>> {
    let files = (
        "SELECT a.id, a.name, a.media_id, a.message_id, m.mime, m.size FROM attachments a \
                JOIN messages g ON g.id = a.message_id JOIN media m ON m.id = a.media_id AND m.user_id = a.user_id \
                WHERE g.chat_id = ? AND a.user_id = ? AND a.cleaner_used = 0 AND g.role = 'user' \
                ORDER BY a.created DESC, a.rowid DESC",
        (chat, uid),
    );
    let media = (
        "SELECT c.id, c.name, c.media_id, c.mime, c.size FROM chat_media c JOIN media m ON m.id = c.media_id \
                AND m.user_id = c.user_id WHERE c.chat_id = ? AND c.user_id = ? AND c.deleted IS NULL \
                ORDER BY c.created DESC, c.rowid DESC LIMIT ?",
        (chat, uid, count),
    );
    Ok((files, media).into_pyobject(chat.py())?.into_any())
}

#[pyfunction]
pub(crate) fn mcp_transfer_query<'py>(
    file: &Value<'py>,
    sid: &Value<'py>,
    stamp: &Value<'py>,
    now: &Value<'py>,
    done: &Value<'py>,
) -> PyResult<Value<'py>> {
    let py = file.py();
    let table = file.get_item("table")?;
    let key = file.get_item("key")?;
    if !(table.eq("mcp_uploads")? && key.eq("attachment_id")?
        || table.eq("mcp_media_uploads")? && key.eq("chat_media_id")?)
    {
        return Err(PyValueError::new_err("MCP upload"));
    }
    let id = file.get_item("id")?;
    if done.is_none() {
        let sql = format!(
            "SELECT artifact_id, path FROM {table} WHERE {key} = ? AND server_id = ? AND stamp = ? AND created > ?"
        );
        return Ok((sql, (id, sid, stamp, now)).into_pyobject(py)?.into_any());
    }
    let sql = format!(
        "INSERT OR REPLACE INTO {table}({key}, server_id, artifact_id, path, stamp, created) VALUES (?, ?, ?, ?, ?, ?)"
    );
    Ok((
        sql,
        (
            id,
            sid,
            done.get_item("id")?,
            done.get_item("path")?,
            stamp,
            now,
        ),
    )
        .into_pyobject(py)?
        .into_any())
}

#[pyfunction]
pub(crate) fn mcp_transfer_files<'py>(
    files: &List<'py>,
    trusted: bool,
    protected: &Value<'py>,
    uid: &Value<'py>,
    is_protected: &Value<'py>,
) -> PyResult<List<'py>> {
    let eligible = PyList::empty(uid.py());
    for file in files {
        if trusted
            || !(protected.is_truthy()?
                || is_protected
                    .call1((uid, file.get_item("media_id")?))?
                    .is_truthy()?)
        {
            eligible.append(file)?;
        }
    }
    Ok(eligible)
}

#[pyfunction]
fn mcp_transfer_tools(
    uid: &Value<'_>,
    sid: &Value<'_>,
    tools: &Value<'_>,
    off: &Dict<'_>,
    allowed: &Value<'_>,
    blocked: &Value<'_>,
) -> PyResult<bool> {
    transfer_tools(uid, sid, tools, off, allowed, |tool| {
        Ok(!blocked.call1((tool,))?.is_none())
    })
}

pub(super) fn transfer_tools<'py>(
    uid: &Value<'py>,
    sid: &Value<'py>,
    tools: &Value<'py>,
    off: &Dict<'py>,
    allowed: &Value<'py>,
    blocked: impl Fn(Value<'py>) -> PyResult<bool>,
) -> PyResult<bool> {
    let disabled = off.get_item(sid)?;
    for tool in tools.try_iter()? {
        let tool = tool?;
        let name = tool.get_item("name")?;
        if !allowed.call1((uid, sid, &name))?.is_truthy()? {
            return Ok(false);
        }
        if let Some(disabled) = &disabled {
            if disabled.contains(name)? {
                return Ok(false);
            }
        }
        if blocked(tool)? {
            return Ok(false);
        }
    }
    Ok(true)
}

#[pyfunction]
pub(super) fn mcp_attachment_consent<'py>(
    consent: &Dict<'py>,
    sid: &Value<'py>,
    stamp: &str,
    allow: bool,
    refused: &str,
) -> PyResult<Value<'py>> {
    let label = if allow {
        stamp.to_owned()
    } else {
        format!("{refused}{stamp}")
    };
    consent.set_item(sid.str()?, label)?;
    json_encode(consent, true, true, true, None, None)
}

#[pyfunction]
pub(super) fn mcp_segment_speakers(data: &Value<'_>) -> bool {
    use crate::schema::{at, items};
    items(at(data, &["segments"]))
        .any(|s| at(&s, &["speaker"]).is_some_and(|v| v.is_instance_of::<PyString>()))
}

#[pyfunction]
pub(super) fn mcp_present_files<'py>(
    text: &Value<'py>,
    files: &List<'py>,
    downloads: &Value<'py>,
    section: &str,
    issue: &Value<'py>,
) -> PyResult<Dict<'py>> {
    for download in downloads.try_iter()? {
        let entry = download?;
        let token = issue.call1((entry.get_item(0)?, entry.get_item(1)?, entry.get_item(2)?))?;
        let info = entry.get_item(3)?.cast::<PyDict>()?.copy()?;
        info.set_item("url", format!("/api/mcp-tools/{section}/files/{token}"))?;
        files.append(info)?;
    }
    Ok(obj!(text.py(),"text"=>text,"files"=>files))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<McpDownloads>()?;
    m.add_function(wrap_pyfunction!(mcp_run_size, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_run_files, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_upload_plan, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_speech_batch, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_speech_next, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_history_start, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_history_item_query, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_history_delete, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_gallery_delete, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_gallery_update, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_track_files, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_transfer_candidates, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_transfer_query, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_transfer_files, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_transfer_tools, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_attachment_consent, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_segment_speakers, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_present_files, m)?)?;
    Ok(())
}
