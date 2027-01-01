//! История перевода, продолжение по частям и владение исходными сканами.
use crate::document_batches::{
    translation_expired_scan, translation_restore_query, translation_scan_notice,
    translation_set_glossary, translation_subtitle_updates,
};
use crate::document_queries::translation_parts_query;
use crate::document_records::{
    document_outcome, document_restart, translation_insert, translation_mcp_entry,
    translation_previous, translation_remove, translation_remove_scan, translation_resume,
    translation_save_part, translation_source, translation_trash,
};
use crate::reading::joined_translation;
use crate::sqlite::{Db, Obj};
use crate::translation_jobs::{translation_context, translation_parts};
use crate::translation_pieces::{translation_detail, translation_preferences};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet, PyString, PyTuple};

type Pair<'py> = (Obj<'py>, Obj<'py>);
type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Fields<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type Query<'py> = (&'static str, Bound<'py, PyList>);

fn store(db: &Obj<'_>, (row, entries): (Query<'_>, Query<'_>)) -> PyResult<usize> {
    db.run(row.0, row.1)?;
    db.batch(entries.0, &entries.1)?;
    Ok(entries.1.len())
}

fn update(db: &Obj<'_>, (first, second): (Query<'_>, Query<'_>)) -> PyResult<()> {
    db.run(first.0, first.1)?;
    db.run(second.0, second.1)?;
    Ok(())
}

#[pyfunction]
pub(super) fn translation_create(
    db: &Obj<'_>,
    identity: Fields<'_>,
    engine: Triple<'_>,
    document: Fields<'_>,
    languages: Pair<'_>,
    material: Pair<'_>,
    maximum: usize,
) -> PyResult<usize> {
    store(
        db,
        translation_insert(
            identity,
            engine,
            document,
            languages,
            &material.0,
            &material.1,
            maximum,
        )?,
    )
}

#[pyfunction]
pub(super) fn translation_store_source(
    db: &Obj<'_>,
    tid: &Obj<'_>,
    source: &Obj<'_>,
    rows: &Bound<'_, PyList>,
) -> PyResult<()> {
    store(db, translation_source(tid, source, rows)?)?;
    Ok(())
}

#[pyfunction]
fn translation_joined(db: &Obj<'_>, tid: &Obj<'_>) -> PyResult<String> {
    let parts = db.run(
        "SELECT state, text, sep FROM translation_parts WHERE translation_id = ? ORDER BY n",
        (tid,),
    )?;
    joined_translation(&parts)
}

#[pyfunction]
pub(super) fn translation_finish(
    db: &Obj<'_>,
    tid: &Obj<'_>,
    status: &str,
    detail: &str,
    now: &Obj<'_>,
) -> PyResult<bool> {
    let py = db.py();
    let joined = translation_joined(db, tid)?;
    let value = if joined.is_empty() {
        py.None().into_bound(py)
    } else {
        PyString::new(py, &joined).into_any()
    };
    let (sql, args) = document_outcome(tid, status, detail, now, &value, true)?;
    db.run(sql, args)?.getattr("rowcount")?.is_truthy()
}

#[pyfunction]
fn translation_preferences_read<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
) -> PyResult<(Bound<'py, PyTuple>, String)> {
    let rows = db.run(
        "SELECT term, translation FROM translate_glossary WHERE user_id = ? ORDER BY n",
        (uid,),
    )?;
    let tone = db.one("SELECT translate_tone FROM users WHERE id = ?", (uid,))?;
    translation_preferences(&rows, &tone)
}

#[pyfunction]
pub(super) fn translation_preferences_write(
    db: &Obj<'_>,
    uid: i64,
    body: &Obj<'_>,
) -> PyResult<usize> {
    let (erase, insert, tone) = translation_set_glossary(uid, body)?;
    db.run(erase.0, erase.1)?;
    let count = insert.1.len();
    db.batch(insert.0, insert.1)?;
    db.run(tone.0, tone.1)?;
    Ok(count)
}

#[pyfunction]
fn translation_scan_status<'py>(
    db: &Obj<'py>,
    row: &Obj<'py>,
    review: &Obj<'py>,
    unread: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let sid = row.get_item("scan_id")?;
    if sid.is_none() {
        return Ok(None);
    }
    let source = row.get_item("source")?;
    if source.is_none() {
        return Ok(None);
    }
    let scan = db.one("SELECT pages FROM scans WHERE id = ?", (&sid,))?;
    if scan.is_none() {
        return Ok(None);
    }
    let pages=db.all("SELECT n, state, detail FROM scan_pages WHERE scan_id = ? AND state IN ('done', 'layer', 'failed')",(sid,))?;
    translation_scan_notice(source.extract()?, &scan, &pages, review, unread)
}

#[pyfunction]
pub(super) fn translation_record_part(
    db: &Obj<'_>,
    tid: &Obj<'_>,
    n: i64,
    text: &Obj<'_>,
    failure: &Obj<'_>,
) -> PyResult<()> {
    for (sql, args) in translation_save_part(tid, n, text, failure)? {
        db.run(sql, args)?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn translation_record_subtitles(
    db: &Obj<'_>,
    tid: &Obj<'_>,
    waiting: &Obj<'_>,
    firsts: Vec<usize>,
    lang: &str,
) -> PyResult<()> {
    let completed = db.run(
        "SELECT n,text FROM translation_parts WHERE translation_id=? AND state='done'",
        (tid,),
    )?;
    let py = db.py();
    let none = py.None().into_bound(py);
    for (n, value, duplicate) in translation_subtitle_updates(waiting, firsts, &completed, lang)? {
        if duplicate {
            translation_record_part(db, tid, n as i64, &PyString::new(py, &value), &none)?;
        } else {
            db.run(
                "UPDATE translation_parts SET text=? WHERE translation_id=? AND n=?",
                (value, tid, n),
            )?;
        }
    }
    Ok(())
}

#[pyfunction]
pub(super) fn translation_prior_text(
    db: &Obj<'_>,
    job: &Obj<'_>,
    n: i64,
    source: &str,
    limit: usize,
    sentences: usize,
) -> PyResult<String> {
    let Some((sql, args)) = translation_previous(job, n)? else {
        return Ok(String::new());
    };
    translation_context(&db.one(sql, args)?, source, limit, sentences)
}

#[pyfunction]
pub(super) fn translation_requeue(db: &Obj<'_>, tid: &Obj<'_>, queued: &str) -> PyResult<()> {
    update(db, translation_resume(tid, queued)?)
}

#[pyfunction]
pub(super) fn translation_recover(
    db: &Obj<'_>,
    finish: &Obj<'_>,
    interrupted: &str,
    reader: &Obj<'_>,
    lease_lost: &Obj<'_>,
    error: &Obj<'_>,
) -> PyResult<usize> {
    let py = db.py();
    let rows = db.all(document_restart(true).0, ())?;
    let options = obj!(py,"gate"=>false);
    for row in rows.try_iter()? {
        let row = row?;
        finish.call1((row.get_item("id")?, "error", interrupted))?;
        if row.get_item("spotting")?.is_truthy()? {
            let uid = row.get_item("user_id")?;
            let result = reader
                .call((&uid,), Some(&options))
                .and_then(|value| lease_lost.call1((&uid, value.get_item(0)?.getattr("id")?)));
            if let Err(e) = result {
                if !e.matches(py, error)? {
                    return Err(e);
                }
            }
        }
    }
    rows.len()
}

#[pyfunction]
pub(super) fn translation_restore_queue<'py>(
    db: &Obj<'py>,
    jobs: &Obj<'py>,
    handlers: Fields<'py>,
    finish: &Obj<'py>,
    lane_of: &Obj<'py>,
    error: &Obj<'py>,
) -> PyResult<Bound<'py, PySet>> {
    let (source_of, photo_reader, job_type, now) = handlers;
    let py = db.py();
    let rows = db.all(document_restart(true).1, ())?;
    let lanes = PySet::empty(py)?;
    let options = obj!(py,"gate"=>false);
    let resolve = |uid: &Obj<'py>, row: &Obj<'py>| -> PyResult<(Triple<'py>, Pair<'py>)> {
        let source = source_of.call((uid, row), Some(&options))?.extract()?;
        let reader =
            if row.get_item("kind")?.eq("photo")? && !row.get_item("has_source")?.is_truthy()? {
                photo_reader.call((uid,), Some(&options))?.extract()?
            } else {
                (py.None().into_bound(py), py.None().into_bound(py))
            };
        Ok((source, reader))
    };
    for row in rows.try_iter()? {
        let row = row?;
        let tid = row.get_item("id")?;
        let uid = row.get_item("user_id")?;
        let ((conn, model, source), (ocr_conn, ocr_model)) = match resolve(&uid, &row) {
            Ok(values) => values,
            Err(e) if e.matches(py, error)? => {
                finish.call1((
                    tid,
                    "error",
                    e.value(py).getattr("detail")?.get_item("message")?,
                ))?;
                continue;
            }
            Err(e) => return Err(e),
        };
        let fields = obj!(py,"id"=>&tid,"user_id"=>&uid,"conn"=>conn,"model"=>model,"ocr_conn"=>ocr_conn,"ocr_model"=>ocr_model,"stage_at"=>now.call0()?,"mcp_source"=>source);
        jobs.set_item(tid, job_type.call((), Some(&fields))?)?;
        lanes.add((uid, lane_of.call1((row.get_item("kind")?,))?))?;
    }
    Ok(lanes)
}

#[pyfunction]
fn translation_import(
    db: &Obj<'_>,
    uid: i64,
    rid: &Obj<'_>,
    meta: &Obj<'_>,
    text: &Obj<'_>,
    stamp: (&str, Obj<'_>),
    maximum: usize,
) -> PyResult<bool> {
    let row = db.one(
        "SELECT j.created, j.model, j.server FROM mcp_section_jobs j JOIN mcp_servers s \
        ON s.id = j.server_id AND s.protected = 0 WHERE j.user_id = ? AND j.id = ?",
        (uid, rid),
    )?;
    if row.is_none() {
        return Ok(false);
    }
    update(
        db,
        translation_mcp_entry(
            uid,
            rid,
            meta,
            text,
            &row,
            (stamp.0, stamp.1.call0()?),
            maximum,
        )?,
    )?;
    Ok(true)
}

#[pyfunction]
pub(super) fn translation_fetch<'py>(
    db: &Obj<'py>,
    tid: &Obj<'py>,
    row: &Obj<'py>,
    start: &Obj<'py>,
    render: &Obj<'py>,
    job: &Obj<'py>,
) -> PyResult<Bound<'py, PyDict>> {
    let (sql, args) = translation_parts_query(tid, row.get_item("kind")?.extract()?, start)?;
    let parts = PyList::new(db.py(), translation_parts(&db.run(&sql, args)?, false)?)?;
    let out = translation_detail(row, render.call1((row,))?.cast()?, &parts, job)?;
    if start.eq(0)? {
        out.set_item(
            "source",
            db.one("SELECT source FROM translations WHERE id = ?", (tid,))?
                .get_item(0)?,
        )?;
    }
    Ok(out)
}

#[pyfunction]
pub(super) fn translation_discard(db: &Obj<'_>, row: &Obj<'_>, now: &Obj<'_>) -> PyResult<()> {
    for (sql, args) in translation_trash(row, now)? {
        db.run(sql, args)?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn translation_restore_scans<'py>(
    db: &Obj<'py>,
    uid: i64,
    ids: &Obj<'py>,
    condition: &str,
    reindex: &Obj<'py>,
) -> PyResult<Vec<Obj<'py>>> {
    let (sql, args) = translation_restore_query(uid, ids, condition)?;
    let mut scans = Vec::new();
    for row in db.all(&sql, args)?.try_iter()? {
        let sid = row?.get_item(0)?;
        db.run("UPDATE scans SET deleted = NULL, trashed_with_translation = 0 WHERE id = ? AND user_id = ?",(&sid,uid))?;
        reindex.call1(("ocr", &sid))?;
        scans.push(sid);
    }
    Ok(scans)
}

type Purge<'py> = Option<(Option<Obj<'py>>, Obj<'py>)>;

#[pyfunction]
pub(super) fn translation_purge<'py>(
    db: &Obj<'py>,
    uid: i64,
    tid: &Obj<'py>,
    expires: &Obj<'py>,
    terminal: &Obj<'py>,
    error: &Obj<'py>,
) -> PyResult<Purge<'py>> {
    let row = db.one(
        "SELECT scan_id, source_media_id FROM translations WHERE id = ? AND user_id = ?",
        (tid, uid),
    )?;
    if row.is_none() {
        return Ok(None);
    }
    let scan =
        if let Some((sql, args)) = translation_remove_scan(uid, tid, &row.get_item("scan_id")?)? {
            translation_expired_scan(&db.one(sql, args)?, expires, terminal, error)?
        } else {
            None
        };
    update(db, translation_remove(uid, tid)?)?;
    Ok(Some((scan, row.get_item("source_media_id")?)))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(translation_create, m)?)?;
    m.add_function(wrap_pyfunction!(translation_store_source, m)?)?;
    m.add_function(wrap_pyfunction!(translation_joined, m)?)?;
    m.add_function(wrap_pyfunction!(translation_finish, m)?)?;
    m.add_function(wrap_pyfunction!(translation_preferences_read, m)?)?;
    m.add_function(wrap_pyfunction!(translation_preferences_write, m)?)?;
    m.add_function(wrap_pyfunction!(translation_scan_status, m)?)?;
    m.add_function(wrap_pyfunction!(translation_record_part, m)?)?;
    m.add_function(wrap_pyfunction!(translation_record_subtitles, m)?)?;
    m.add_function(wrap_pyfunction!(translation_prior_text, m)?)?;
    m.add_function(wrap_pyfunction!(translation_requeue, m)?)?;
    m.add_function(wrap_pyfunction!(translation_recover, m)?)?;
    m.add_function(wrap_pyfunction!(translation_restore_queue, m)?)?;
    m.add_function(wrap_pyfunction!(translation_import, m)?)?;
    m.add_function(wrap_pyfunction!(translation_fetch, m)?)?;
    m.add_function(wrap_pyfunction!(translation_discard, m)?)?;
    m.add_function(wrap_pyfunction!(translation_restore_scans, m)?)?;
    m.add_function(wrap_pyfunction!(translation_purge, m)?)?;
    Ok(())
}
