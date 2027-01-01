//! Запись и восстановление сканов, обновление вложений и поиск по распознанному тексту.
use crate::agent_json::json_decode;
use crate::document_jobs::{scan_page_change, scan_users};
use crate::document_queries::{scan_retry_query, scan_retry_updates};
use crate::document_records::{
    document_outcome, document_restart, scan_attachment_update, scan_insert, scan_layer_finish,
};
use crate::scan_jobs::{scan_repeat, scan_text};
use crate::scan_lifecycle::{document_cancel, scan_excerpt, scan_terminal};
use crate::sqlite::{Db, Obj};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PySet, PyString};

type Fields<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type Dict<'py> = Bound<'py, PyDict>;
type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);

#[pyfunction]
#[pyo3(signature = (db, identity, engine, document, pages, handwriting=false))]
pub(super) fn scan_create(
    db: &Obj<'_>,
    identity: Fields<'_>,
    engine: Triple<'_>,
    document: Fields<'_>,
    pages: &Obj<'_>,
    handwriting: bool,
) -> PyResult<()> {
    let (sid, uid) = (identity.0.clone(), identity.1.clone());
    let ((sql, args), (batch, entries)) = scan_insert(identity, engine, document, pages)?;
    db.run(sql, args)?;
    db.batch(batch, entries)?;
    if handwriting {
        db.run(
            "UPDATE scans SET handwriting=1 WHERE id=? AND user_id=?",
            (sid, uid),
        )?;
    }
    Ok(())
}

#[pyfunction]
fn scan_private(
    db: &Obj<'_>,
    sid: &Obj<'_>,
    attachment: &Obj<'_>,
    routed: &Obj<'_>,
) -> PyResult<bool> {
    let row = db.one("SELECT attachment_id FROM scans WHERE id = ?", (sid,))?;
    if !row.is_none() {
        let id = row.get_item("attachment_id")?;
        if !id.is_none() && attachment.call1((id,))?.is_truthy()? {
            return Ok(true);
        }
    }
    let translations = db.all(
        "SELECT cleaner_used, user_id, connection_id FROM translations WHERE scan_id = ?",
        (sid,),
    )?;
    for row in translations.try_iter()? {
        let row = row?;
        if row.get_item("cleaner_used")?.is_truthy()?
            || routed
                .call1((row.get_item("user_id")?, row.get_item("connection_id")?))?
                .is_truthy()?
        {
            return Ok(true);
        }
    }
    Ok(false)
}

#[pyfunction]
pub(super) fn scan_retry_input<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    sid: &Obj<'py>,
    page: &Obj<'py>,
    terminal: &Obj<'py>,
    error: &Obj<'py>,
) -> PyResult<(Obj<'py>, Obj<'py>)> {
    let row=db.one("SELECT state, connection_id, attachment_id, mcp_source FROM scans WHERE id = ? AND user_id = ? AND deleted IS NULL",(sid,uid))?;
    scan_terminal(&row, terminal, error)?;
    let (sql, args) = scan_retry_query(sid, page)?;
    let pages = db.all(&sql, args)?;
    if !pages.is_truthy()? {
        let message = obj!(db.py(),"code"=>"nothing","message"=>"распознавать заново нечего");
        return Err(PyErr::from_value(error.call1((409, message))?));
    }
    Ok((row, pages))
}

#[pyfunction]
pub(super) fn scan_requeue(
    db: &Obj<'_>,
    sid: &Obj<'_>,
    pages: &Obj<'_>,
    row: &Obj<'_>,
    queued: &str,
) -> PyResult<()> {
    for (sql, args) in scan_retry_updates(sid, pages, row, queued)? {
        db.run(&sql, args)?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn scan_repeat_input<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    sid: &Obj<'py>,
    terminal: &Obj<'py>,
    error: &Obj<'py>,
) -> PyResult<(Obj<'py>, Vec<Dict<'py>>)> {
    let row=db.one("SELECT name, state, source_media_id FROM scans WHERE id = ? AND user_id = ? AND deleted IS NULL", (sid,uid))?;
    scan_terminal(&row, terminal, error)?;
    let pages=db.run("SELECT n, state, media_id, coalesce(recognized, text) AS text FROM scan_pages WHERE scan_id = ? ORDER BY n",(sid,))?;
    Ok((row, scan_repeat(&pages)?))
}

#[pyfunction]
fn scan_history_text(db: &Obj<'_>, sid: &Obj<'_>) -> PyResult<String> {
    scan_text(&db.run(
        "SELECT text FROM scan_pages WHERE scan_id = ? AND state IN ('done', 'layer') ORDER BY n",
        (sid,),
    )?)
}

#[pyfunction]
fn scan_attachment_text(
    db: &Obj<'_>,
    sid: &Obj<'_>,
    marks: bool,
    limit: usize,
) -> PyResult<String> {
    let rows = db.run(
        "SELECT n, state, text, detail FROM scan_pages WHERE scan_id = ? ORDER BY n",
        (sid,),
    )?;
    scan_excerpt(&rows, marks, limit)
}

fn update_attachment(db: &Obj<'_>, id: &Obj<'_>, value: &Obj<'_>, edited: bool) -> PyResult<()> {
    if let Some((sql, args)) = scan_attachment_update(id, value, edited)? {
        db.run(sql, args)?;
    }
    Ok(())
}

fn text_value<'py>(db: &Obj<'py>, sid: &Obj<'py>) -> PyResult<Obj<'py>> {
    let text = scan_history_text(db, sid)?;
    let py = db.py();
    Ok(if text.is_empty() {
        py.None().into_bound(py)
    } else {
        PyString::new(py, &text).into_any()
    })
}

#[pyfunction]
fn scan_complete<'py>(
    db: &Obj<'py>,
    sid: &Obj<'py>,
    outcome: (&str, &str, Obj<'py>),
    served: &str,
    now: &Obj<'py>,
    handlers: Triple<'py>,
    limit: usize,
) -> PyResult<()> {
    let (status, detail, mut text) = outcome;
    let (failed, notify, marker) = handlers;
    let prior = db.one(
        "SELECT layer_prior FROM scans WHERE id = ? AND finished IS NULL",
        (sid,),
    )?;
    if let Some((sql, args)) = scan_layer_finish(&prior, sid)? {
        // Поиск координат для PDF не меняет прежний текст и не создаёт уведомления.
        db.run(sql, args)?;
        if status == "error" {
            failed.set_item(sid, detail)?;
        }
        return Ok(());
    }
    if text.is_none() {
        text = text_value(db, sid)?;
    }
    let (sql, args) = document_outcome(sid, status, detail, &now.call0()?, &text, false)?;
    if !db.run(sql, args)?.getattr("rowcount")?.is_truthy()? {
        return Ok(());
    }
    if db
        .one(
            &format!("SELECT 1 FROM scans WHERE id = ? AND {served}"),
            (sid,),
        )?
        .is_none()
    {
        notify.call1(("scans", sid))?;
    }
    let row = db.one("SELECT attachment_id FROM scans WHERE id = ?", (sid,))?;
    if !row.is_none() {
        let id = row.get_item("attachment_id")?;
        if !id.is_none() {
            let value = if status == "done" {
                PyString::new(db.py(), &scan_attachment_text(db, sid, true, limit)?).into_any()
            } else {
                marker.call1((detail,))?
            };
            update_attachment(db, &id, &value, false)?;
        }
    }
    Ok(())
}

#[pyfunction]
pub(super) fn scan_edit_page<'py>(
    db: &Obj<'py>,
    row: &Obj<'py>,
    n: &Obj<'py>,
    text: &Obj<'py>,
    labels: (Obj<'py>, &str),
    limit: usize,
) -> PyResult<()> {
    let sid = row.get_item("id")?;
    let restore = text.is_none();
    let value = if restore {
        db.one(
            "SELECT recognized FROM scan_pages WHERE scan_id = ? AND n = ?",
            (&sid, n),
        )?
        .get_item(0)?
    } else {
        text.clone()
    };
    if let Some((sql, args)) =
        scan_page_change(&sid, n, value.extract()?, restore, &labels.0, labels.1)?
    {
        db.run(sql, args)?;
    }
    db.run(
        "UPDATE scans SET text = ? WHERE id = ?",
        (text_value(db, &sid)?, &sid),
    )?;
    let id = row.get_item("attachment_id")?;
    if !id.is_none() && row.get_item("state")?.eq("done")? {
        let excerpt = PyString::new(db.py(), &scan_attachment_text(db, &sid, true, limit)?);
        update_attachment(db, &id, &excerpt, true)?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn scan_recover(
    db: &Obj<'_>,
    lease_key: &str,
    lease_lost: &Obj<'_>,
    finish: &Obj<'_>,
    interrupted: &str,
) -> PyResult<usize> {
    let kept = db.one("SELECT value FROM settings WHERE key = ?", (lease_key,))?;
    db.run("DELETE FROM settings WHERE key = ?", (lease_key,))?;
    if !kept.is_none() {
        for pair in json_decode(&kept.get_item(0)?)?.try_iter()? {
            let pair = pair?;
            lease_lost.call1((pair.get_item(0)?, pair.get_item(1)?))?;
        }
    }
    let rows = db.all(document_restart(false).0, ())?;
    for row in rows.try_iter()? {
        let row = row?;
        finish.call1((row.get_item("id")?, "error", interrupted))?;
        if !row.get_item("state")?.eq("queued")? {
            lease_lost.call1((row.get_item("user_id")?, row.get_item("connection_id")?))?;
        }
    }
    rows.len()
}

#[pyfunction]
pub(super) fn scan_restore_queue<'py>(
    db: &Obj<'py>,
    jobs: &Dict<'py>,
    handlers: Fields<'py>,
    finish: &Obj<'py>,
    labels: (&str, &str),
    error: &Obj<'py>,
) -> PyResult<Bound<'py, PySet>> {
    let py = db.py();
    let (resolve, job_type, now, snapshot) = handlers;
    let (cancelled, missing) = labels;
    let rows = db.all(document_restart(false).1, ())?;
    let kwargs = obj!(py,"gate"=>false);
    for row in rows.try_iter()? {
        let row = row?;
        let sid = row.get_item("id")?;
        let uid = row.get_item("user_id")?;
        if row.get_item("disabled")?.is_truthy()? || !row.get_item("deleted")?.is_none() {
            finish.call1((sid, "cancelled", cancelled))?;
            continue;
        }
        let (conn, source): (Obj, Obj) = match resolve.call((&uid, &row), Some(&kwargs)) {
            Ok(pair) => pair.extract()?,
            Err(e) if e.matches(py, error)? => {
                finish.call1((sid, "error", missing))?;
                continue;
            }
            Err(e) => return Err(e),
        };
        let fields = obj!(py,"id"=>&sid,"user_id"=>&uid,"conn"=>conn,"mcp_source"=>source,"stage_at"=>now.call0()?,"epoch"=>snapshot.call1((&uid,))?);
        jobs.set_item(sid, job_type.call((), Some(&fields))?)?;
    }
    scan_users(&rows, jobs)
}

#[pyfunction]
pub(super) fn document_stop_waiting(
    db: &Obj<'_>,
    uid: &Obj<'_>,
    translation: bool,
    jobs: &Obj<'_>,
    finish: &Obj<'_>,
    cancelled: &str,
) -> PyResult<()> {
    let table = if translation { "translations" } else { "scans" };
    let rows = db.all(
        &format!("SELECT id FROM {table} WHERE user_id = ? AND state = 'queued'"),
        (uid,),
    )?;
    for row in rows.try_iter()? {
        let sid = row?.get_item("id")?;
        finish.call1((&sid, "cancelled", cancelled))?;
        jobs.call_method1("pop", (sid, db.py().None()))?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn document_interrupt(
    db: &Obj<'_>,
    ident: &Obj<'_>,
    job: &Obj<'_>,
    state: &str,
    message: &str,
    translation: bool,
) -> PyResult<String> {
    if let Some((sql, args)) = document_cancel(ident, job, state, message, translation)? {
        db.run(sql, args)?;
        if translation {
            let request = job.getattr("request")?;
            if !request.is_none() {
                request.call_method0("cancel")?;
            }
        }
        return Ok("cancelling".to_owned());
    }
    Ok(state.to_owned())
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(scan_create, m)?)?;
    m.add_function(wrap_pyfunction!(scan_private, m)?)?;
    m.add_function(wrap_pyfunction!(scan_retry_input, m)?)?;
    m.add_function(wrap_pyfunction!(scan_requeue, m)?)?;
    m.add_function(wrap_pyfunction!(scan_repeat_input, m)?)?;
    m.add_function(wrap_pyfunction!(scan_history_text, m)?)?;
    m.add_function(wrap_pyfunction!(scan_attachment_text, m)?)?;
    m.add_function(wrap_pyfunction!(scan_complete, m)?)?;
    m.add_function(wrap_pyfunction!(scan_edit_page, m)?)?;
    m.add_function(wrap_pyfunction!(scan_recover, m)?)?;
    m.add_function(wrap_pyfunction!(scan_restore_queue, m)?)?;
    m.add_function(wrap_pyfunction!(document_stop_waiting, m)?)?;
    m.add_function(wrap_pyfunction!(document_interrupt, m)?)?;
    Ok(())
}
