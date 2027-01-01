//! Выдача заданий, повторное открытие и остановка. Сеть и отмена задач
//! остаются у сервера. Выдержки истории хода отделены от совпадений по запросу.
use crate::activity::{scan_view, translation_view};
use crate::agent_json::{default_json, json_decode};
use crate::binary::base64_text;
use crate::knowledge_index::knowledge_attachment_doc;
use crate::knowledge_store::{knowledge_linked_bases, knowledge_load_scope};
use crate::knowledge_view::knowledge_snippets;
use crate::ocr::ocr_warning;
use crate::translation_io::scan_request;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet, PyTuple};
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Change<'py> = (&'static str, List<'py>);

#[pyfunction]
pub(super) fn scan_model<'py>(
    links: &Value<'py>,
    ident: &Value<'py>,
) -> PyResult<Option<Value<'py>>> {
    for item in links.try_iter()? {
        let item = item?;
        if item.getattr("connection")?.getattr("id")?.eq(ident)? {
            let models = item.getattr("models")?;
            return if models.is_truthy()? {
                Ok(Some(models.get_item(0)?))
            } else {
                Ok(None)
            };
        }
    }
    Ok(None)
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
#[pyo3(signature = (model, png, prompt, default, render, maximum, compact, handwriting=None))]
pub(super) fn scan_payload<'py>(
    model: &str,
    png: &Value<'py>,
    prompt: &str,
    default: &str,
    render: &Value<'py>,
    maximum: usize,
    compact: bool,
    handwriting: Option<&str>,
) -> PyResult<Dict<'py>> {
    let image = base64_text(png)?;
    let custom = if !compact && prompt == default {
        render.call1(("ocr",))?.extract::<Option<String>>()?
    } else {
        None
    };
    let text = custom
        .as_deref()
        .filter(|s| !s.is_empty())
        .unwrap_or(prompt);
    if let Some(extra) = handwriting.filter(|_| !compact && prompt == default) {
        return scan_request(
            png.py(),
            model,
            &image,
            &format!("{text}\n{extra}"),
            maximum,
            false,
        );
    }
    scan_request(png.py(), model, &image, text, maximum, compact)
}

#[pyfunction]
pub(super) fn document_card<'py>(
    row: &Value<'py>,
    jobs: &Dict<'py>,
    detail: &Value<'py>,
    public: &Value<'py>,
    done: Option<&str>,
    previews: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let py = row.py();
    let id = row.get_item("id")?;
    let stage = match jobs.get_item(&id)? {
        Some(job) if !job.is_none() && row.get_item("state")?.eq("working")? => {
            detail.call1((job,))?
        }
        _ => row.get_item("detail")?,
    };
    let out = if let Some(done) = done {
        let heads = if row.get_item("kind")?.eq("photo")? {
            previews.call_method1("get", (&id, (py.None(), py.None())))?
        } else {
            (row.get_item("source_head")?, row.get_item("text_head")?)
                .into_pyobject(py)?
                .into_any()
        };
        translation_view(row, &stage, &heads, done)?
    } else {
        let out = scan_view(row, &stage)?;
        if row.call_method0("keys")?.contains("handwriting")?
            && row.get_item("handwriting")?.is_truthy()?
        {
            out.set_item("handwriting", true)?;
        }
        out
    };
    let source = row.get_item("mcp_source")?;
    if source.is_truthy()? {
        out.set_item("mcp", public.call1((source,))?)?
    }
    Ok(out)
}

#[pyfunction]
pub(super) fn document_stop_tasks<'py>(
    uid: i64,
    jobs: &Dict<'py>,
    runners: &Dict<'py>,
    lanes: bool,
) -> PyResult<Vec<Value<'py>>> {
    let mut tasks = Vec::new();
    if lanes {
        for (key, t) in runners.iter() {
            if key.get_item(0)?.eq(uid)? && !t.call_method0("done")?.is_truthy()? {
                tasks.push(t)
            }
        }
    } else if let Some(task) = runners.get_item(uid)? {
        if !task.is_none() && !task.call_method0("done")?.is_truthy()? {
            tasks.push(task)
        }
    }
    if !tasks.is_empty() {
        for (_, job) in jobs.iter() {
            if job.getattr("user_id")?.eq(uid)? {
                job.setattr("stopped", true)?
            }
        }
    }
    Ok(tasks)
}

#[pyfunction]
pub(super) fn scan_users<'py>(rows: &Value<'py>, jobs: &Dict<'py>) -> PyResult<Bound<'py, PySet>> {
    let users = PySet::empty(rows.py())?;
    for row in rows.try_iter()? {
        if let Some(job) = jobs.get_item(row?.get_item("id")?)? {
            users.add(job.getattr("user_id")?)?
        }
    }
    Ok(users)
}

#[pyfunction]
pub(super) fn scan_leases<'py>(leased: &Dict<'py>) -> PyResult<Value<'py>> {
    let items = PySet::empty(leased.py())?;
    for (_, v) in leased.iter() {
        items.add((v.getattr("user_id")?, v.getattr("id")?))?
    }
    let sorted = PyList::new(leased.py(), items.iter())?;
    sorted.sort()?;
    default_json(sorted.as_any())
}

#[pyfunction]
pub(super) fn scan_page_change<'py>(
    sid: &Value<'py>,
    n: &Value<'py>,
    text: Option<&str>,
    restore: bool,
    incomplete: &Value<'py>,
    check_text: &str,
) -> PyResult<Option<Change<'py>>> {
    let Some(text) = text else { return Ok(None) };
    let args = PyList::empty(sid.py());
    let sql = if restore {
        "UPDATE scan_pages SET text = recognized, recognized = NULL, detail = CASE WHEN detail IN (?, ?) THEN detail ELSE ? END WHERE scan_id = ? AND n = ?"
    } else {
        args.append(text)?;
        args.append(text)?;
        concat!(
            "UPDATE scan_pages SET text = ?, recognized = CASE WHEN coalesce(recognized, text) = ?",
            " THEN NULL ELSE coalesce(recognized, text) END, detail = CASE WHEN detail IN (?, ?) THEN detail",
            " ELSE ? END WHERE scan_id = ? AND n = ?"
        )
    };
    args.call_method1("extend", (incomplete,))?;
    args.append(ocr_warning(sid.py(), text).then_some(check_text))?;
    args.append(sid)?;
    args.append(n)?;
    Ok(Some((sql, args)))
}

#[pyfunction]
pub(super) fn scan_files<'py>(row: &Value<'py>, pages: &Value<'py>) -> PyResult<Bound<'py, PySet>> {
    let ids = PySet::empty(row.py())?;
    let source = row.get_item("source_media_id")?;
    if !source.is_none() {
        ids.add(source)?
    }
    for page in pages.try_iter()? {
        let media = page?.get_item("media_id")?;
        if !media.is_none() {
            ids.add(media)?
        }
    }
    Ok(ids)
}

#[pyfunction]
pub(super) fn scan_to_chat(name: &str, text: &str, limit: usize) -> PyResult<(String, Vec<u8>)> {
    if text.chars().count() > limit {
        let digits = limit.to_string();
        let mut number = String::new();
        for (i, c) in digits.chars().enumerate() {
            if i > 0 && (digits.len() - i) % 3 == 0 {
                number.push(' ')
            }
            number.push(c)
        }
        return Err(PyValueError::new_err(format!(
            "текст длиннее {number} знаков — в чат его не передать"
        )));
    }
    let stem = name.rsplit_once('.').map_or(name, |(s, _)| s);
    Ok((format!("{stem}.md"), text.as_bytes().to_vec()))
}

#[pyfunction]
pub(super) fn scan_attachment_view<'py>(
    ident: &Value<'py>,
    name: &Value<'py>,
    text: &Value<'py>,
    media_id: &Value<'py>,
    estimate: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let py = text.py();
    let tokens = estimate.call1((vec![obj!(py,"role"=>"user","content"=>text)],))?;
    Ok(
        obj!(py,"id"=>ident,"kind"=>"document","name"=>name,"chars"=>text.len()?,"media_id"=>media_id,"text"=>text,"tokens"=>tokens),
    )
}

#[pyfunction]
pub(super) fn translation_scan_stage(
    scan: &Value<'_>,
    sid: &Value<'_>,
    progress: &Value<'_>,
    failed: &str,
    scanning: &str,
) -> PyResult<Option<String>> {
    if scan.is_none() {
        return Err(PyValueError::new_err(format!("{failed}: документ удалён")));
    }
    match scan.get_item("state")?.extract::<&str>()? {
        "error" | "cancelled" => Err(PyValueError::new_err(format!(
            "{failed}: {}",
            scan.get_item("detail")?.str()?
        ))),
        "done" => Ok(None),
        _ => {
            let (done, pages) = progress.call1((vec![sid],))?.extract::<(usize, usize)>()?;
            Ok(Some(if pages == 0 {
                "распознаю".to_owned()
            } else {
                format!(
                    "{scanning} {} из {pages}",
                    done.saturating_add(1).min(pages)
                )
            }))
        }
    }
}

#[pyfunction]
pub(super) fn translation_work(
    row: &Value<'_>,
    layout: bool,
    mcp: bool,
    waiting: &List<'_>,
) -> PyResult<&'static str> {
    if mcp || !(row.get_item("kind")?.eq("photo")? || layout) {
        return Ok("parts");
    }
    if !waiting.is_empty()
        && row
            .get_item("name")?
            .extract::<&str>()?
            .to_ascii_lowercase()
            .ends_with(".srt")
    {
        let marker = json_decode(&waiting.get_item(0)?.get_item("box")?)?;
        if marker.call_method1("get", ("layout",))?.eq(".srt")? {
            return Ok("subtitles");
        }
    }
    Ok("blocks")
}

#[pyfunction]
pub(super) fn translation_choices(
    source: &Value<'_>,
    target: &Value<'_>,
    auto: &Value<'_>,
    languages: &Value<'_>,
) -> PyResult<bool> {
    Ok((source.eq(auto)? || languages.contains(source)?) && languages.contains(target)?)
}

#[pyfunction]
pub(super) fn translation_scan_failure(
    count: usize,
    total: usize,
    unavailable: &str,
    listed: Option<&str>,
    partial: &Value<'_>,
) -> PyResult<String> {
    if count == total {
        return Ok(listed.unwrap_or(unavailable).to_owned());
    }
    let mut text = partial
        .call_method1("format", (count, total))?
        .extract::<String>()?;
    if let Some(words) = listed {
        text.push_str("; ");
        text.push_str(words)
    } else {
        text.push_str(" — подключите «Сканы» в настройках")
    }
    Ok(text)
}

enum TurnScope {
    Attachments,
    Pending(Py<PyAny>, Py<PyAny>),
    History,
    Bases,
    Finished,
}

#[pyclass(module = "studio_native._core")]
pub(crate) struct KnowledgeTurn {
    limit: usize,
    out: Py<PyDict>,
    #[pyo3(get)]
    history: Py<PyDict>,
    #[pyo3(get)]
    pub(crate) blocked: Py<PyList>,
    scope: TurnScope,
}

#[pymethods]
impl KnowledgeTurn {
    #[new]
    pub(crate) fn new(py: Python<'_>, limit: usize) -> Self {
        Self {
            limit,
            out: PyDict::new(py).unbind(),
            history: PyDict::new(py).unbind(),
            blocked: PyList::empty(py).unbind(),
            scope: TurnScope::Attachments,
        }
    }

    /// Сначала каждое новое вложение отдельно, потом общие результаты истории и баз.
    /// При переходе через await читаем оставшиеся документы и допуски заново.
    pub(crate) fn advance<'py>(
        &mut self,
        db: &Value<'py>,
        inputs: (Value<'py>, Value<'py>, Value<'py>, Value<'py>),
        hits: &Value<'py>,
        found: &Value<'py>,
        head: &Value<'py>,
        visible: &Value<'py>,
    ) -> PyResult<Option<Dict<'py>>> {
        let py = db.py();
        let (uid, chat, pending, own) = inputs;
        let attachments = match std::mem::replace(&mut self.scope, TurnScope::Finished) {
            TurnScope::Pending(id, row) => {
                self.attach(id.bind(py), row.bind(py), hits, found, head)?;
                true
            }
            TurnScope::History => {
                self.blocked.bind(py).call_method1("extend", (hits,))?;
                false
            }
            TurnScope::Bases => {
                self.blocked.bind(py).call_method1("extend", (hits,))?;
                return Ok(None);
            }
            TurnScope::Finished => return Ok(None),
            TurnScope::Attachments => true,
        };
        if attachments {
            for id in pending.try_iter()? {
                let id = id?;
                let row = knowledge_attachment_doc(db, &id)?;
                if let Some(docs) = self.prepare(&id, &row, &own, head)? {
                    self.scope = TurnScope::Pending(id.unbind(), row.unbind());
                    return Ok(Some(docs));
                }
            }
            if !self.history.bind(py).is_empty() {
                self.scope = TurnScope::History;
                return Ok(Some(self.history.bind(py).clone()));
            }
        }
        let ids = knowledge_linked_bases(db, &uid, &chat, visible)?;
        if ids.is_truthy()? {
            self.scope = TurnScope::Bases;
            return knowledge_load_scope(db, uid.extract()?, &ids, &PyTuple::empty(py), visible)
                .map(Some);
        }
        Ok(None)
    }

    fn prepare<'py>(
        &self,
        att_id: &Value<'py>,
        row: &Value<'py>,
        own: &Value<'py>,
        head: &Value<'py>,
    ) -> PyResult<Option<Dict<'py>>> {
        if row.is_none() {
            return Ok(None);
        }
        let py = row.py();
        let (id, name) = (row.get_item("id")?, row.get_item("name")?);
        if own.contains(att_id)? {
            let docs = PyDict::new(py);
            docs.set_item(id, name)?;
            return Ok(Some(docs));
        }
        self.history.bind(py).set_item(&id, &name)?;
        let rows = head.call1((id, name, self.limit))?;
        self.out
            .bind(py)
            .set_item(att_id, knowledge_snippets(&rows, true, false)?)?;
        Ok(None)
    }

    fn attach(
        &self,
        att_id: &Value<'_>,
        row: &Value<'_>,
        hits: &Value<'_>,
        found: &Value<'_>,
        head: &Value<'_>,
    ) -> PyResult<()> {
        if !found.is_none() {
            found.call_method1("extend", (hits,))?;
        }
        let rows = if hits.is_truthy()? {
            hits.clone()
        } else {
            head.call1((row.get_item("id")?, row.get_item("name")?, self.limit))?
        };
        self.out
            .bind(row.py())
            .set_item(att_id, knowledge_snippets(&rows, true, false)?)?;
        Ok(())
    }

    pub(crate) fn finish<'py>(
        &self,
        blocked: &Value<'py>,
        found: &Value<'py>,
    ) -> PyResult<(Dict<'py>, String)> {
        if !found.is_none() {
            found.call_method1("extend", (blocked,))?;
        }
        Ok((
            self.out.bind(blocked.py()).clone(),
            knowledge_snippets(blocked, false, true)?,
        ))
    }
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(scan_model, m)?)?;
    m.add_function(wrap_pyfunction!(scan_payload, m)?)?;
    m.add_function(wrap_pyfunction!(document_card, m)?)?;
    m.add_function(wrap_pyfunction!(document_stop_tasks, m)?)?;
    m.add_function(wrap_pyfunction!(scan_users, m)?)?;
    m.add_function(wrap_pyfunction!(scan_leases, m)?)?;
    m.add_function(wrap_pyfunction!(scan_files, m)?)?;
    m.add_function(wrap_pyfunction!(scan_page_change, m)?)?;
    m.add_function(wrap_pyfunction!(scan_to_chat, m)?)?;
    m.add_function(wrap_pyfunction!(scan_attachment_view, m)?)?;
    m.add_function(wrap_pyfunction!(translation_scan_stage, m)?)?;
    m.add_function(wrap_pyfunction!(translation_work, m)?)?;
    m.add_function(wrap_pyfunction!(translation_choices, m)?)?;
    m.add_function(wrap_pyfunction!(translation_scan_failure, m)?)?;
    m.add_class::<KnowledgeTurn>()?;
    Ok(())
}
