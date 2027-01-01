//! Жизненный цикл заданий MCP на уже открытом соединении раздела.
use crate::agent_json::json_decode;
use crate::arguments::history_view;
use crate::device_catalog::hex_id;
use crate::mcp_catalogue::{mcp_history_query, mcp_retry_finish, mcp_retry_update};
use crate::mcp_delivery::{mcp_job_initial, mcp_run_arguments, mcp_speech_parts};
use crate::mcp_exchange::mcp_entry;
use crate::mcp_pipeline::{mcp_history_page, mcp_job_status};
use crate::mcp_work::{
    mcp_gallery_delete, mcp_gallery_update, mcp_history_delete, mcp_history_start, mcp_run_files,
    mcp_track_files,
};
use crate::sqlite::{Db, Obj, apply, write};
use crate::turn::json;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet, PyString, PyTuple};

type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Pair<'py> = (Obj<'py>, Obj<'py>);
type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Sources<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type RecordActions<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type Output<'py> = (Dict<'py>, Dict<'py>, Obj<'py>, Obj<'py>);
type Active<'py> = (List<'py>, Option<Pair<'py>>);
const LINK: &str = "INSERT INTO mcp_section_files(job_id, user_id, media_id) VALUES (?, ?, ?)";

#[pyfunction]
pub(super) fn mcp_prepare_run<'py>(
    tools: &Obj<'py>,
    body: &Obj<'py>,
    replay: bool,
    long_speech: bool,
    limits: (usize, usize),
    select: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = tools.py();
    let issue = |reason: &str| PyString::new(py, reason).into_any();
    let Some(tool) = mcp_entry(tools, "name", &body.getattr("tool")?, false)? else {
        return Ok(issue("tool"));
    };
    let files = body.getattr("files")?.cast_into::<PyDict>()?;
    let voice = body.getattr("voice_id")?;
    let tool = tool.cast_into::<PyDict>()?;
    let args = mcp_run_arguments(
        &tool,
        body.getattr("arguments")?.cast::<PyDict>()?,
        &files,
        replay,
    )?;
    select.call1((&tool, &args))?;
    if let Some(invalid) = mcp_run_files(&files, &tool, &args, &voice)? {
        return Ok(issue(invalid));
    }
    let mut parts = Vec::new();
    if long_speech {
        if let Some(text) = args.get_item("text")? {
            let Some(batch) = mcp_speech_parts(&tool, text.extract()?, limits.0, limits.1)? else {
                return Ok(issue("parts"));
            };
            if let Some(first) = batch.first() {
                args.set_item("text", first)?;
            }
            parts = batch;
        }
    }
    if voice.is_truthy()? {
        for key in ["voice", "reference_artifact_id"] {
            if args.contains(key)? {
                args.del_item(key)?;
            }
        }
    }
    Ok((tool, args, parts).into_pyobject(py)?.into_any())
}

#[pyfunction]
fn mcp_record_begin<'py>(
    db: &Obj<'py>,
    rid: &Obj<'py>,
    session: &Obj<'py>,
    labels: Triple<'py>,
    output: Triple<'py>,
    context: Triple<'py>,
    files: Pair<'py>,
) -> PyResult<()> {
    let (now, stamp, remote) = context;
    let (sql, args) = mcp_history_start(rid, session, labels, output, &now, &stamp, &remote)?;
    db.run(&sql, args)?;
    let bindings = mcp_track_files(rid, &session.getattr("uid")?, &files.0, &files.1)?;
    db.batch(LINK, bindings)
}

#[pyfunction]
pub(crate) fn mcp_begin_history<'py>(
    db: &Obj<'py>,
    session: &Obj<'py>,
    labels: Triple<'py>,
    args: &Dict<'py>,
    sources: Sources<'py>,
    settings: (Obj<'py>, usize),
    actions: RecordActions<'py>,
) -> PyResult<Obj<'py>> {
    let py = db.py();
    let (source, mask, speech, remote) = sources;
    let (check, new_id, stamp, now, alive) = actions;
    check.call1((session.getattr("uid")?,))?;
    let rid = new_id.call0()?.getattr("hex")?;
    let stamp = stamp.call1((session.getattr("stamp")?,))?;
    let section = labels.0.extract::<&str>()?;
    let (prompt, model, initial) = mcp_job_initial(
        section,
        args,
        &source,
        &mask,
        &speech,
        settings.0.contains(&labels.2)?,
        settings.1,
    )?;
    if section == "translate" {
        let metadata = py
            .import("translate")?
            .call_method1("mcp_metadata", (args, session.getattr("sid")?))?;
        if metadata.is_truthy()? {
            initial.set_item("translate", metadata)?;
        }
    }
    let output = (
        PyString::new(py, &model).into_any(),
        PyString::new(py, &prompt).into_any(),
        initial.into_any(),
    );
    let files = ((source, mask).into_pyobject(py)?.into_any(), alive);
    write(db, false, || {
        mcp_record_begin(
            db,
            &rid,
            session,
            labels,
            output,
            (now.call0()?, stamp, remote),
            files,
        )
    })?;
    Ok(rid)
}

#[pyfunction]
pub(super) fn mcp_download_context<'py>(
    db: &Obj<'py>,
    rid: &Obj<'py>,
    limit: i64,
) -> PyResult<(Obj<'py>, Dict<'py>, bool, i64)> {
    let row = db.one(
        "SELECT result, tool FROM mcp_section_jobs WHERE id = ?",
        (rid,),
    )?;
    let raw = row.get_item("result")?;
    let previous = if raw.is_truthy()? {
        json_decode(&raw)?.cast_into::<PyDict>()?
    } else {
        PyDict::new(db.py())
    };
    let batch = previous
        .call_method1("get", ("speech_batch",))?
        .is_truthy()?;
    let used = if batch {
        db.one("SELECT COALESCE(SUM(m.size), 0) FROM mcp_section_files f JOIN media m ON m.id = f.media_id WHERE f.job_id = ?",(rid,))?.get_item(0)?.extract::<i64>()?
    } else {
        0
    };
    Ok((
        row.get_item("tool")?,
        previous,
        batch,
        limit.saturating_sub(used),
    ))
}

#[pyfunction]
pub(super) fn mcp_record_download<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    rid: &Obj<'py>,
    section: &str,
    result: Output<'py>,
    files: (Obj<'py>, bool),
    handlers: Triple<'py>,
) -> PyResult<()> {
    let (output, previous, status, words) = result;
    let (media_ids, missing) = files;
    let (store, queue, finish) = handlers;
    let links = PyList::empty(db.py());
    for id in media_ids.try_iter()? {
        links.append((rid, uid, id?))?;
    }
    db.batch(LINK, links)?;
    if section == "translate" {
        let prior = previous.call_method1("get", ("translate",))?;
        if prior.is_truthy()? {
            let text = output.as_any().get_item("text")?;
            if !crate::text::trim(text.extract()?).is_empty()
                && !output.as_any().get_item("files")?.is_truthy()?
                && !missing
                && store.call1((uid, rid, prior, text))?.is_truthy()?
            {
                output.set_item("translation_id", rid)?;
            }
        }
    }
    db.run(
        "UPDATE mcp_section_jobs SET result = ? WHERE id = ?",
        (json(&output)?, rid),
    )?;
    if output.contains("speech_batch")? {
        db.run(
            "UPDATE mcp_section_jobs SET status = 'queued', remote_id = ? WHERE id = ?",
            (queue, rid),
        )?;
    } else {
        finish.call1((rid, status, words))?;
    }
    Ok(())
}

#[pyfunction]
pub(crate) fn mcp_record_state<'py>(
    db: &Obj<'py>,
    rid: &Obj<'py>,
    job: &Obj<'py>,
    active: &Obj<'py>,
    finish: &Obj<'py>,
) -> PyResult<bool> {
    let result = mcp_job_status(job, active)?;
    let status = result.as_any().get_item("status")?;
    if !status.is_none() {
        if result.as_any().get_item("active")?.is_truthy()? {
            db.run(
                "UPDATE mcp_section_jobs SET status = ? WHERE id = ?",
                (status, rid),
            )?;
        } else if status.eq("completed")? {
            return Ok(true);
        } else {
            let error = result.as_any().get_item("error")?;
            let words = if error.is_truthy()? {
                error
            } else {
                PyString::new(db.py(), "Задание MCP не завершилось").into_any()
            };
            finish.call1((rid, status, words))?;
        }
    }
    Ok(false)
}

#[pyfunction]
pub(crate) fn mcp_recover_records<'py>(
    db: &Obj<'py>,
    queue: &Obj<'py>,
    finish: &Obj<'py>,
) -> PyResult<()> {
    let rows = db.all(
        "SELECT id, remote_id FROM mcp_section_jobs WHERE status = 'saving'",
        (),
    )?;
    for row in rows.try_iter()? {
        let row = row?;
        let remote = row.get_item(1)?;
        let words = if remote.eq(queue)? {
            "Не удалось запустить часть озвучки MCP"
        } else if remote.is_none() {
            "Сохранение результата прервано перезапуском Studio"
        } else {
            continue;
        };
        finish.call1((row.get_item(0)?, "failed", words))?;
    }
    Ok(())
}

#[pyfunction]
pub(crate) fn mcp_active_records<'py>(
    db: &Obj<'py>,
    cursor: Pair<'py>,
    limit: usize,
) -> PyResult<Active<'py>> {
    let rows=db.all("SELECT * FROM mcp_section_jobs WHERE remote_id IS NOT NULL \
                     AND user_id IN (SELECT id FROM users WHERE disabled=0) AND (created, id) > (?, ?) \
                     ORDER BY created, id LIMIT ?", (cursor.0,cursor.1,limit))?.cast_into::<PyList>()?;
    let next = if !rows.is_empty() && rows.len() == limit {
        let row = rows.get_item(rows.len() - 1)?;
        Some((row.get_item("created")?, row.get_item("id")?))
    } else {
        None
    };
    Ok((rows, next))
}

#[pyfunction]
pub(super) fn mcp_history_listing<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    section: &str,
    before: &Obj<'py>,
    without_clips: bool,
    options: (Obj<'py>, String, usize),
    checks: Pair<'py>,
) -> PyResult<Dict<'py>> {
    let (tools, refused) = checks;
    tools.call1((section,))?;
    if before.is_truthy()? && !hex_id(before, 32) {
        return Err(PyErr::from_value(refused.call1((
            "Неверная страница истории MCP",
            "invalid",
            422,
        ))?));
    }
    if let Some(page) =
        mcp_record_page(db, uid, section, before.extract()?, without_clips, options)?
    {
        return Ok(page);
    }
    Err(PyErr::from_value(refused.call1((
        "Запись истории MCP недоступна",
        "not_found",
        404,
    ))?))
}

#[pyfunction]
fn mcp_record_page<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    section: &str,
    before: &str,
    without_clips: bool,
    options: (Obj<'py>, String, usize),
) -> PyResult<Option<Dict<'py>>> {
    let (video, photo, limit) = options;
    let cursor = if before.is_empty() {
        db.py().None().into_bound(db.py())
    } else {
        let row=db.one("SELECT created, rowid FROM mcp_section_jobs WHERE user_id = ? AND section = ? AND id = ?",(uid,section,before))?;
        if row.is_none() {
            return Ok(None);
        }
        row
    };
    let filtered = without_clips && section == "video";
    let (sql, args) = mcp_history_query(uid, section, &cursor, filtered, &video, &photo, limit)?;
    let rows = db.all(&sql, args)?;
    let page = mcp_history_page(rows.cast::<PyList>()?, limit)?;
    if filtered && before.is_empty() {
        let active = db.one(
            "SELECT * FROM mcp_section_jobs WHERE user_id = ? AND section = 'video' \
                           AND remote_id IS NOT NULL ORDER BY created DESC, rowid DESC LIMIT 1",
            (uid,),
        )?;
        page.set_item(
            "active",
            if active.is_none() {
                None
            } else {
                Some(history_view(&active, true)?)
            },
        )?;
    }
    Ok(Some(page))
}

#[pyfunction]
fn mcp_retry_record<'py>(
    db: &Obj<'py>,
    rid: &Obj<'py>,
    uid: &Obj<'py>,
    saved: &Dict<'py>,
    file: &Obj<'py>,
    mid: &Obj<'py>,
) -> PyResult<i64> {
    let (status, size) = if mid.is_none() {
        ("", 0)
    } else {
        db.run(LINK, (rid, uid, mid))?;
        let size = db
            .one("SELECT size FROM media WHERE id = ?", (mid,))?
            .get_item(0)?
            .extract()?;
        (", status = 'completed'", size)
    };
    mcp_retry_update(saved, file, mid)?;
    db.run(
        &format!("UPDATE mcp_section_jobs SET result = ?{status} WHERE id = ?"),
        (json(saved)?, rid),
    )?;
    Ok(size)
}

/// Повторная передача. Истёкший файл снимаем с очереди только при 404.
/// Сохранённый файл связываем с заданием в той же транзакции, что и изменение результата.
#[pyfunction]
pub(crate) fn mcp_retry_commit<'py>(
    db: &Obj<'py>,
    rid: &Obj<'py>,
    uid: &Obj<'py>,
    saved: &Dict<'py>,
    file: &Obj<'py>,
    outcome: Pair<'py>,
    check: &Obj<'py>,
) -> PyResult<i64> {
    let (mid, error) = outcome;
    if !error.is_none() {
        check.call1((uid,))?;
        if !error.getattr("status_code")?.eq(404)? {
            return Ok(0);
        }
        return mcp_retry_record(
            db,
            rid,
            uid,
            saved,
            file,
            &db.py().None().into_bound(db.py()),
        );
    }
    write(db, false, || {
        check.call1((uid,))?;
        mcp_retry_record(db, rid, uid, saved, file, &mid)
    })
}

#[pyfunction]
pub(crate) fn mcp_close_retry<'py>(
    db: &Obj<'py>,
    rid: &Obj<'py>,
    saved: &Dict<'py>,
) -> PyResult<()> {
    let error = mcp_retry_finish(saved)?;
    db.run(
        "UPDATE mcp_section_jobs SET result = ?, error = ? WHERE id = ?",
        (json(saved)?, error, rid),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn mcp_delete_record<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    section: &str,
    rid: &Obj<'py>,
) -> PyResult<List<'py>> {
    let ids = PyList::empty(db.py());
    for row in db
        .run(
            "SELECT media_id FROM mcp_section_files WHERE job_id = ?",
            (rid,),
        )?
        .try_iter()?
    {
        ids.append(row?.get_item(0)?)?;
    }
    apply(db, mcp_history_delete(uid, section, rid)?)?;
    Ok(ids)
}

#[pyfunction]
pub(super) fn mcp_remove_gallery_file<'py>(
    db: &Obj<'py>,
    row: &Obj<'py>,
    source: &Obj<'py>,
    mask: &Obj<'py>,
    share: &Obj<'py>,
) -> PyResult<Bound<'py, PySet>> {
    let plan = mcp_gallery_delete(row, source, mask, share)?;
    apply(db, plan.get_item(0)?.cast_into::<PyList>()?)?;
    let remaining = db
        .call_method1("execute", plan.get_item(1)?.cast_into::<PyTuple>()?)?
        .call_method0("fetchone")?;
    let mid = row.get_item("media_id")?;
    if let Some(update) = mcp_gallery_update(&remaining, &row.get_item("mcp_job_id")?, &mid)? {
        db.call_method1("execute", update.cast_into::<PyTuple>()?)?;
    }
    let files = PySet::new(db.py(), [&mid, source, mask])?;
    files.discard(db.py().None())?;
    Ok(files)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(mcp_prepare_run, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_record_begin, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_begin_history, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_download_context, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_record_download, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_record_state, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_recover_records, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_active_records, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_record_page, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_history_listing, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_retry_record, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_retry_commit, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_close_retry, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_delete_record, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_remove_gallery_file, m)?)?;
    Ok(())
}
