//! Лента фото и видео, восстановление серий и фиксация уже готовой части ролика.
use crate::chains::video_counts;
use crate::gallery::video_view;
use crate::gallery_flow::{
    gallery_purge_ids, photo_batch, photo_history, video_checkpoint, video_watch,
};
use crate::gallery_records::{gallery_ancestors, photo_recovery, video_completion};
use crate::gallery_replay::{
    photo_feed, photo_list_entry, photo_restart_job, photo_restart_target, video_feed,
    video_partial,
};
use crate::gallery_state::{video_ancestors, video_repeat_items, video_sources};
use crate::gallery_tasks::video_poll;
use crate::history_queries::history_cursor;
use crate::sqlite::{Db, Obj};
use pyo3::exceptions::{PyIndexError, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet, PyTuple};

type Pair<'py> = (Obj<'py>, Obj<'py>);
type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Fields<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;

#[pyfunction]
pub(super) fn photo_store(
    db: &Obj<'_>,
    job: &Obj<'_>,
    text_kinds: &Obj<'_>,
    restarting: &Obj<'_>,
) -> PyResult<bool> {
    let Some(record) = photo_history(job, text_kinds, restarting)? else {
        return Ok(false);
    };
    let (sql, args, notify): (Obj, Obj, bool) = record.extract()?;
    Ok(db
        .call_method1("execute", (sql, args))?
        .getattr("rowcount")?
        .is_truthy()?
        && notify)
}

#[pyfunction]
pub(super) fn photo_recover(
    db: &Obj<'_>,
    now: f64,
    seconds: f64,
    interrupted: &Obj<'_>,
    restarting: &Obj<'_>,
    resumed: &Obj<'_>,
) -> PyResult<(usize, usize)> {
    let queries = photo_recovery(now, seconds, interrupted, restarting, resumed)?;
    let execute = |index: usize| {
        db.call_method1("execute", queries.get_item(index)?.cast::<PyTuple>()?)?
            .getattr("rowcount")?
            .extract()
    };
    Ok((execute(0)?, execute(1)?))
}

#[pyfunction]
pub(super) fn photo_restore_queue<'py>(
    db: &Obj<'py>,
    jobs: &Dict<'py>,
    labels: (&str, &str),
    targets: Fields<'py>,
    checks: Triple<'py>,
    factory: &Obj<'py>,
    now: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let py = db.py();
    let (resumed, changed) = labels;
    let (chain, gateways, mode, resolve) = targets;
    let (route, mask, error) = checks;
    let rows=db.all("SELECT * FROM images WHERE state = 'queued' AND detail = ? ORDER BY user_id, created DESC, id",(resumed,))?;
    let queues = PyDict::new(py);
    for row in rows.try_iter()? {
        let row = row?;
        let target = match photo_restart_target(&row, &chain, &gateways, &mode, &resolve) {
            Ok(value) => value,
            Err(e)
                if e.matches(py, &error)?
                    || e.is_instance_of::<PyValueError>(py)
                    || e.is_instance_of::<PyIndexError>(py)
                    || e.is_instance_of::<PyTypeError>(py) =>
            {
                None
            }
            Err(e) => return Err(e),
        };
        let target = target.unwrap_or_else(|| py.None().into_bound(py));
        let Some(fields) = photo_restart_job(&row, &target, &route, &mask, resumed)? else {
            db.run(
                "UPDATE images SET state = 'error', detail = ?, finished = ? WHERE id = ?",
                (changed, now.call0()?, row.get_item("id")?),
            )?;
            continue;
        };
        let job = factory.call((), Some(&fields))?;
        jobs.set_item(job.getattr("id")?, &job)?;
        queues
            .call_method1("setdefault", (job.getattr("user_id")?, PyList::empty(py)))?
            .call_method1("append", (job,))?;
    }
    Ok(queues)
}

#[pyfunction]
pub(super) fn photo_make_series<'py>(
    body: &Obj<'py>,
    common: &Dict<'py>,
    series: (usize, List<'py>, List<'py>),
    before: &Obj<'py>,
    options: (Obj<'py>, bool),
    callbacks: Triple<'py>,
    now: f64,
) -> PyResult<(List<'py>, List<'py>)> {
    let (count, seeds, strengths) = series;
    let (label, seed_supported) = options;
    let (new_id, factory, insert) = callbacks;
    let ids = PyList::empty(body.py());
    for _ in 0..count {
        ids.append(new_id.call0()?.getattr("hex")?)?;
    }
    let jobs = photo_batch(&factory, &ids, &seeds, &strengths, now, body, common)?;
    for (job, strength) in jobs.iter().zip(strengths.iter()) {
        insert.call1((job, before, strength, &label, seed_supported))?;
    }
    Ok((ids, jobs))
}

fn end_time(row: &Obj<'_>, now: &Obj<'_>) -> PyResult<f64> {
    let stamp = row.get_item("finished")?;
    if stamp.is_none() {
        now.call0()?.extract()
    } else {
        stamp.extract()
    }
}

#[pyfunction]
pub(super) fn photo_history_entry<'py>(
    row: &Obj<'py>,
    jobs: &Dict<'py>,
    with_chain: bool,
    now: &Obj<'py>,
    chain_of: &Obj<'py>,
    annotate: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let end = end_time(row, now)?;
    let uid = row.get_item("user_id")?;
    let chain = chain_of.call1((&uid, row))?;
    let out = photo_list_entry(row, &chain, jobs, end)?;
    if with_chain {
        out.set_item("chain", annotate.call1((uid, chain))?)?;
    }
    Ok(out)
}

#[pyfunction]
pub(super) fn video_history_entry<'py>(
    row: &Obj<'py>,
    with_chain: bool,
    steps: &Obj<'py>,
    active: &Obj<'py>,
    now: &Obj<'py>,
    chain_of: &Obj<'py>,
    annotate: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let end = end_time(row, now)?;
    if !with_chain {
        return video_view(row, steps, end, active);
    }
    let uid = row.get_item("user_id")?;
    let chain = chain_of.call1((&uid, row))?;
    let count = chain.len()?.into_pyobject(row.py())?;
    let out = video_view(row, &count, end, active)?;
    out.set_item("chain", annotate.call1((uid, chain))?)?;
    Ok(out)
}

#[pyfunction]
pub(super) fn gallery_listing<'py>(
    db: &Obj<'py>,
    uid: i64,
    source: &str,
    cursor: Triple<'py>,
    filters: Fields<'py>,
    render: &Obj<'py>,
    videos: Option<Pair<'py>>,
) -> PyResult<Dict<'py>> {
    let (before, before_id, limit) = cursor;
    let (extra, remote_extra, args, newer) = filters;
    let page = |table: &str, suffix: &str| {
        let (sql, values) = history_cursor(
            (table, "*", suffix),
            uid,
            &args,
            &before,
            &before_id,
            &newer,
            &limit,
        )?;
        db.run(&sql, values)
    };
    let table = if videos.is_some() { "videos" } else { "images" };
    let native = page(table, extra.extract()?)?;
    let native = if videos.is_some() {
        native.call_method0("fetchall")?
    } else {
        native
    };
    let remote = page(&format!("({source})"), remote_extra.extract()?)?;
    let limit = limit.extract()?;
    if let Some((counts, external)) = videos {
        let steps = counts.call1((uid, &native))?;
        video_feed(
            &native,
            &remote,
            &steps,
            limit,
            !newer.is_none(),
            render,
            &external,
        )
    } else {
        photo_feed(&native, &remote, limit, !newer.is_none(), render)
    }
}

#[pyfunction]
pub(super) fn video_history_counts<'py>(
    db: &Obj<'py>,
    uid: i64,
    rows: &Obj<'py>,
    depth: usize,
    lookup: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let sources = video_sources(rows)?;
    let parents = if sources.is_empty() {
        PyDict::new(db.py())
    } else {
        let (sql, args) = gallery_ancestors(uid, &sources, depth)?;
        video_ancestors(&db.run(&sql, args)?)?
    };
    video_counts(rows, &parents, lookup, depth)
}

#[pyfunction]
pub(super) fn video_settle(
    db: &Obj<'_>,
    vid: &Obj<'_>,
    status: &str,
    detail: &str,
    mid: &Obj<'_>,
    now: &Obj<'_>,
    active: &str,
) -> PyResult<bool> {
    let partial = if let Some((sql, args)) = video_partial(vid.clone(), status, active) {
        db.one(&sql, args)?
    } else {
        db.py().None().into_bound(db.py())
    };
    let (sql, args) = video_completion(
        vid,
        status,
        detail,
        mid,
        &partial,
        now.call0()?.extract()?,
        active,
    )?;
    db.run(&sql, args)?.getattr("rowcount")?.eq(1)
}

#[pyfunction]
pub(super) fn video_prefix(
    db: &Obj<'_>,
    row: &Obj<'_>,
    combined: &Obj<'_>,
    segment: (i64, i64, u64),
    sending: &Obj<'_>,
    active: &str,
    owned: &Obj<'_>,
) -> PyResult<bool> {
    let (assembled, seconds, seed) = segment;
    let (sql, args) = video_checkpoint(row, combined, assembled, seconds, seed, sending, active)?;
    if !db.run(&sql, args)?.getattr("rowcount")?.is_truthy()? {
        return Ok(false);
    }
    // Только принятая контрольная точка передаёт новый файл записи истории.
    owned.call_method1("remove", (combined,))?;
    let previous = row.get_item("media_id")?;
    if previous.is_truthy()? {
        owned.call_method1("add", (previous,))?;
    }
    Ok(true)
}

#[pyfunction]
pub(super) fn video_repeated<'py>(
    db: &Obj<'py>,
    uid: i64,
    made: &Obj<'py>,
    render: &Obj<'py>,
    message: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let rows = PyList::empty(db.py());
    for id in made.try_iter()? {
        rows.append(db.one(
            "SELECT * FROM videos WHERE id = ? AND user_id = ?",
            (id?, uid),
        )?)?;
    }
    video_repeat_items(&rows, render, message)
}

#[pyfunction]
pub(super) fn video_poll_groups<'py>(
    db: &Obj<'py>,
    boot: f64,
    now: f64,
    stale: f64,
    clause: &str,
    watches: (Dict<'py>, Dict<'py>, Obj<'py>),
    limit: usize,
) -> PyResult<List<'py>> {
    let (paused, watching, turns) = watches;
    let (sql, args) = video_watch(boot, now, stale, clause);
    let rows = db.all(&sql, args)?;
    video_poll(rows.cast()?, &paused, &watching, limit, &turns, now)
}

#[pyfunction]
pub(super) fn gallery_purge<'py>(
    db: &Obj<'py>,
    uid: i64,
    ident: &Obj<'py>,
    image: bool,
) -> PyResult<Option<Bound<'py, PySet>>> {
    let table = if image { "images" } else { "videos" };
    let row = db.one(
        &format!("SELECT * FROM {table} WHERE id = ? AND user_id = ?"),
        (ident, uid),
    )?;
    if row.is_none() {
        return Ok(None);
    }
    db.run(
        &format!("DELETE FROM {table} WHERE id = ? AND user_id = ?"),
        (ident, uid),
    )?;
    Ok(Some(gallery_purge_ids(&row, image)?))
}

#[pyfunction]
pub(super) fn card_videos<'py>(
    db: &Obj<'py>,
    lookup: &Obj<'py>,
    error: &Obj<'py>,
) -> PyResult<Vec<Pair<'py>>> {
    let py = db.py();
    let rows=db.all("SELECT id, user_id, connection_id, model, state, created FROM videos WHERE state IN ('queued', 'in_progress')",())?;
    let options = obj!(py,"gate"=>false);
    let mut jobs = Vec::new();
    for row in rows.try_iter()? {
        let row = row?;
        let args = (row.get_item("user_id")?, row.get_item("connection_id")?);
        match lookup.call(args, Some(&options)) {
            Ok(conn) => jobs.push((row, conn)),
            Err(e) if e.matches(py, error)? => (),
            Err(e) => return Err(e),
        }
    }
    Ok(jobs)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(photo_store, m)?)?;
    m.add_function(wrap_pyfunction!(photo_recover, m)?)?;
    m.add_function(wrap_pyfunction!(photo_restore_queue, m)?)?;
    m.add_function(wrap_pyfunction!(photo_make_series, m)?)?;
    m.add_function(wrap_pyfunction!(photo_history_entry, m)?)?;
    m.add_function(wrap_pyfunction!(video_history_entry, m)?)?;
    m.add_function(wrap_pyfunction!(gallery_listing, m)?)?;
    m.add_function(wrap_pyfunction!(video_history_counts, m)?)?;
    m.add_function(wrap_pyfunction!(video_settle, m)?)?;
    m.add_function(wrap_pyfunction!(video_prefix, m)?)?;
    m.add_function(wrap_pyfunction!(video_repeated, m)?)?;
    m.add_function(wrap_pyfunction!(video_poll_groups, m)?)?;
    m.add_function(wrap_pyfunction!(gallery_purge, m)?)?;
    m.add_function(wrap_pyfunction!(card_videos, m)?)?;
    Ok(())
}
