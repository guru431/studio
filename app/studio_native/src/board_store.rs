//! Job history and pending cards. Access is checked again after external work.
use crate::activity_queries::{history_queries, job_results, visible_jobs};
use crate::job_activity::activity_waiting;
use crate::job_board::job_cards;
use crate::jobs::job_lists;
use crate::sqlite::{Db, Obj};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString, PyTuple};
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Readers<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);

#[pyfunction]
pub(super) fn board_queues<'py>(
    db: &Obj<'py>,
    uid: i64,
    hidden: &Obj<'py>,
    ident: &Obj<'py>,
    tables: &Dict<'py>,
    queues: &Obj<'py>,
    size: i64,
) -> PyResult<Dict<'py>> {
    let by_section = PyDict::new(db.py());
    for plan in history_queries(uid, hidden, ident, tables)? {
        let (section, counts, items, values): (Obj<'_>, String, String, List<'_>) =
            plan.extract()?;
        if !queues.is_none() {
            let row = db.one(&counts, &values)?;
            let total = row.get_item(0)?.extract::<i64>()?;
            let queued = row.get_item(1)?.extract::<i64>()?;
            queues.set_item(
                &section,
                obj!(db.py(),"queued"=>queued,"running"=>total-queued),
            )?;
        }
        values.append(size)?;
        by_section.set_item(section, db.all(&items, values)?)?;
    }
    Ok(by_section)
}

#[pyfunction]
fn board_result<'py>(
    db: &Obj<'py>,
    uid: i64,
    item: &Dict<'py>,
    tables: &Dict<'py>,
    access: Readers<'py>,
    readers: Readers<'py>,
) -> PyResult<()> {
    let (protected, media_protected, require_media) = access;
    let (private, read_scan, joined) = readers;
    let section = item.as_any().get_item("section")?.extract::<String>()?;
    let ident = item.as_any().get_item("id")?;
    let Some(table) = tables.get_item(&section)? else {
        return Ok(());
    };
    if !table.is_truthy()? || item.as_any().get_item("state")?.ne("done")? {
        return Ok(());
    }
    let sql = format!(
        "SELECT * FROM {} WHERE id=? AND user_id=? AND state='done' AND deleted IS NULL",
        table.extract::<&str>()?
    );
    let row = db.one(&sql, (&ident, uid))?;
    if !row.is_truthy()?
        || (!matches!(section.as_str(), "photo" | "video")
            && protected.call1((table, uid, &ident))?.is_truthy()?)
    {
        return Ok(());
    }
    let mut mids = Vec::new();
    let mut text = PyString::new(db.py(), "").into_any();
    match section.as_str() {
        "photo" | "video" | "speech" => mids.push(row.get_item("media_id")?),
        "transcribe" => {
            text = row.get_item("text")?;
            for file in db
                .run(
                    "SELECT media_id FROM transcript_files WHERE transcript_id=? AND user_id=?",
                    (&ident, uid),
                )?
                .try_iter()?
            {
                mids.push(file?.get_item(0)?);
            }
        }
        "ocr" if !private.call1((&ident,))?.is_truthy()? => text = read_scan.call1((&ident,))?,
        "translate" => text = joined.call1((&ident,))?,
        _ => {}
    }
    let files = PyList::empty(db.py());
    for mid in mids {
        if !mid.is_truthy()? {
            continue;
        }
        let info = db.one(
            "SELECT download_name FROM media WHERE user_id=? AND id=?",
            (uid, &mid),
        )?;
        if info.is_truthy()? && !media_protected.call1((uid, &mid))?.is_truthy()? {
            require_media.call1((uid, &mid))?;
            files.append((mid, info.get_item(0)?))?;
        }
    }
    job_results(item, &text, &files)
}

#[pyfunction]
fn board_waiting<'py>(
    db: &Obj<'py>,
    uid: i64,
    hidden: &Obj<'py>,
    now: f64,
    lifetime: f64,
    sources: (Dict<'py>, Dict<'py>, Obj<'py>),
    waiting: &Dict<'py>,
) -> PyResult<List<'py>> {
    let chats = if hidden.contains("chat")? {
        PyTuple::empty(db.py()).into_any()
    } else {
        db.run(
            "SELECT c.id,c.title,min(p.created) FROM chat_pending p JOIN chats c ON c.id=p.chat_id \
                JOIN messages m ON m.id=p.message_id WHERE c.user_id=? AND c.deleted IS NULL \
                AND p.resolved IS NULL AND p.created>=? AND NOT m.unchosen GROUP BY c.id",
            (uid, now - lifetime),
        )?
    };
    let cards = job_cards(uid, hidden, &sources.0, &sources.1, &sources.2)?;
    activity_waiting(
        uid.into_pyobject(db.py())?.as_any(),
        &chats,
        cards.as_any(),
        waiting,
        hidden.contains("owui")?,
        now,
        lifetime,
    )
}

#[pyfunction]
pub(super) fn board_overview<'py>(
    db: &Obj<'py>,
    uid: i64,
    digest: &Obj<'py>,
    items: &List<'py>,
    hidden: &Obj<'py>,
    chat: &Obj<'py>,
    limit: usize,
) -> PyResult<(List<'py>, List<'py>, bool)> {
    let visible = visible_jobs(items, hidden)?;
    let chats = if hidden.contains("chat")? {
        PyList::empty(db.py())
    } else {
        chat.call1((uid,))?.cast_into::<PyList>()?
    };
    let (running, finished) = job_lists(&visible, &chats, limit)?;
    let subscribed=db.one("SELECT 1 FROM push_subs WHERE digest = ? UNION ALL \
                           SELECT 1 FROM ntfy_devices WHERE user_id = ? AND digest = ? AND enabled = 1",
                           (digest,uid,digest))?;
    Ok((running, finished, !subscribed.is_none()))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(board_queues, m)?)?;
    m.add_function(wrap_pyfunction!(board_result, m)?)?;
    m.add_function(wrap_pyfunction!(board_waiting, m)?)?;
    m.add_function(wrap_pyfunction!(board_overview, m)?)?;
    Ok(())
}
