//! Параметры модели, доступные материалы хода, изображения и карточки вложений.
use crate::assistant_tools::skill_prefix;
use crate::conversation::attachment_view;
use crate::dialog_delivery::chat_photo_url;
use crate::dialog_mutations::dialog_skill_query;
use crate::dialog_rows::observed_ratio;
use crate::knowledge_context::{chat_fact_write, chat_window_result};
use crate::share_views::conversation_links;
use crate::sqlite::{Db, Obj};
use pyo3::exceptions::PyFileNotFoundError;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList, PySet, PyTuple};

type Dict<'py> = Bound<'py, PyDict>;
type Pair<'py> = (Obj<'py>, Obj<'py>);
type Question<'py> = (Obj<'py>, Bound<'py, PySet>);

#[pyfunction]
pub(super) fn dialog_model_window<'py>(
    db: &Obj<'py>,
    conn: &Obj<'py>,
    model: &Obj<'py>,
    options: Pair<'py>,
    response: (bool, Obj<'py>),
    current: &Obj<'py>,
    now: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let (manual, fallback) = options;
    let (read, listed) = response;
    if !current.call1((conn,))?.is_truthy()? {
        return Ok(if manual.is_none() { fallback } else { manual });
    }
    let rotating = conn.getattr("s06")?.is_truthy()?;
    let known = if !listed.is_none() || (!read && !rotating) {
        db.one(
            "SELECT window FROM model_facts WHERE connection_id = ? AND model = ?",
            (conn.getattr("id")?, model),
        )?
    } else {
        db.py().None().into_bound(db.py())
    };
    let (window, changed) =
        chat_window_result(&manual, &fallback, &listed, read, rotating, &known)?;
    if changed {
        let query = chat_fact_write(&conn.getattr("id")?, model, &now.call0()?, listed, None)?;
        db.call_method1("execute", query.cast_into::<PyTuple>()?)?;
    }
    Ok(window)
}

#[pyfunction]
pub(super) fn dialog_model_usage<'py>(
    db: &Obj<'py>,
    conn: &Obj<'py>,
    model: &Obj<'py>,
    observed: (Obj<'py>, Dict<'py>),
    params: (usize, (f64, f64), f64),
    current: &Obj<'py>,
    now: &Obj<'py>,
) -> PyResult<()> {
    let (minimum, bounds, blend) = params;
    let Some(ratio) = observed_ratio(&observed.0, &observed.1, minimum, bounds)? else {
        return Ok(());
    };
    if current.call1((conn,))?.is_truthy()? {
        let cid = conn.getattr("id")?;
        let row = db.one(
            "SELECT ratio FROM model_facts WHERE connection_id = ? AND model = ?",
            (&cid, model),
        )?;
        let ratio = ratio.into_pyobject(db.py())?.into_any();
        let query = chat_fact_write(&cid, model, &now.call0()?, ratio, Some((row, blend)))?;
        db.call_method1("execute", query.cast_into::<PyTuple>()?)?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn dialog_turn_question<'py>(
    db: &Obj<'py>,
    chat: &Obj<'py>,
    upto: &Obj<'py>,
) -> PyResult<Question<'py>> {
    let row = db.one(
        "SELECT content FROM messages WHERE id = ? AND chat_id = ?",
        (upto, chat),
    )?;
    let own = PySet::empty(db.py())?;
    if row.is_none() {
        return Ok(("".into_pyobject(db.py())?.into_any(), own));
    }
    let files = db.run("SELECT id FROM attachments WHERE message_id = ?", (upto,))?;
    for file in files.try_iter()? {
        own.add(file?.get_item(0)?)?;
    }
    Ok((row.get_item(0)?, own))
}

#[pyfunction]
pub(super) fn dialog_known_links<'py>(db: &Obj<'py>, chat: &Obj<'py>) -> PyResult<Dict<'py>> {
    let messages = db.run(
        "SELECT role, content, tools FROM messages WHERE chat_id = ? AND unchosen = 0",
        (chat,),
    )?;
    let documents = db.run(
        "SELECT a.text FROM attachments a JOIN messages m ON m.id = a.message_id \
                         WHERE m.chat_id = ? AND a.kind = 'document'",
        (chat,),
    )?;
    conversation_links(&messages, &documents)
}

#[pyfunction]
pub(crate) fn dialog_last_skill<'py>(
    db: &Obj<'py>,
    chat: &Obj<'py>,
    upto: &Obj<'py>,
) -> PyResult<Option<Pair<'py>>> {
    let target = db.one(
        "SELECT created, rowid FROM messages WHERE id = ? AND chat_id = ?",
        (upto, chat),
    )?;
    let (sql, args) = dialog_skill_query(chat, &target)?;
    skill_prefix(&db.one(&sql, args)?)
}

#[pyfunction]
pub(super) fn dialog_photo_paths<'py>(
    uid: &Obj<'py>,
    ids: &Obj<'py>,
    lookup: &Obj<'py>,
    path: &Obj<'py>,
    missing: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let py = uid.py();
    let paths = PyDict::new(py);
    for mid in ids.try_iter()? {
        let mid = mid?;
        let entry = || -> PyResult<Pair<'py>> {
            let row = lookup.call1((uid, &mid))?;
            Ok((path.call1((&row, false))?, row.get_item("mime")?))
        };
        match entry() {
            Ok(pair) => paths.set_item(mid, pair)?,
            Err(e) if e.matches(py, missing)? => paths.set_item(mid, (py.None(), py.None()))?,
            Err(e) => return Err(e),
        }
    }
    Ok(paths)
}

/// id media → data: URL; файла (или строки) нет — None. Без базы — для asyncio.to_thread;
/// прочая OSError (шара недоступна) — наружу.
#[pyfunction]
fn dialog_photo_data<'py>(paths: &Dict<'py>) -> PyResult<Dict<'py>> {
    let py = paths.py();
    let urls = PyDict::new(py);
    for (mid, pair) in paths {
        let (path, mime) = pair.extract::<Pair<'py>>()?;
        let read = if path.is_none() {
            None
        } else {
            match path.call_method0("read_bytes") {
                Ok(data) => Some(data),
                Err(e) if e.is_instance_of::<PyFileNotFoundError>(py) => None,
                Err(e) => return Err(e),
            }
        };
        if let Some(raw) = read.filter(|data| !data.is_none()) {
            let url = chat_photo_url(py, raw.cast::<PyBytes>()?.as_bytes(), mime.extract()?);
            urls.set_item(mid, url)?;
        } else {
            urls.set_item(mid, py.None())?;
        }
    }
    Ok(urls)
}

#[pyfunction]
pub(super) fn dialog_attachment_card<'py>(
    db: &Obj<'py>,
    row: &Obj<'py>,
    scans: &Obj<'py>,
    sources: &Obj<'py>,
    rescan: &Obj<'py>,
    excerpts: &Obj<'py>,
    lookup: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let py = db.py();
    let id = row.get_item("id")?;
    let mut pending = PyList::empty(py).into_any();
    if row.get_item("kind")?.eq("document")? && row.get_item("text")?.is_none() {
        pending = if scans.is_none() {
            lookup.call1((row.get_item("user_id")?, PyList::new(py, [&id])?))?
        } else {
            scans.call_method1("get", (&id, pending))?
        };
    }
    let source = row.get_item("source_transcript_id")?;
    let exists = if source.is_none() {
        false
    } else if sources.is_none() {
        !db.one(
            "SELECT 1 FROM transcripts WHERE id = ? AND user_id = ? AND deleted IS NULL",
            (source, row.get_item("user_id")?),
        )?
        .is_none()
    } else {
        sources.contains(source)?
    };
    attachment_view(
        row,
        &pending,
        !rescan.is_none() && rescan.contains(&id)?,
        !excerpts.is_none() && excerpts.contains(&id)?,
        exists,
    )
}

#[pyfunction]
pub(super) fn dialog_artifact_request<'py>(
    db: &Obj<'py>,
    chat: &Obj<'py>,
    mid: &Obj<'py>,
    content: &str,
) -> PyResult<Obj<'py>> {
    if content.contains("```")
        || content.contains("~~~")
        || crate::text::trim(content).starts_with('<')
    {
        let source=db.one("SELECT content FROM messages WHERE chat_id=? AND role='user' AND (created, rowid) < \
                          (SELECT created, rowid FROM messages WHERE chat_id=? AND id=?) ORDER BY created DESC, rowid DESC LIMIT 1",
                          (chat,chat,mid))?;
        if !source.is_none() {
            return source.get_item(0);
        }
    }
    Ok("".into_pyobject(db.py())?.into_any())
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(dialog_model_window, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_model_usage, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_turn_question, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_known_links, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_last_skill, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_photo_paths, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_photo_data, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_attachment_card, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_artifact_request, m)?)?;
    Ok(())
}
