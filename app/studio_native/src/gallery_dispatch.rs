//! Job registration, gateway handoff and lifetime checks for original files.
use crate::broker_session::media_cookie_query;
use crate::gallery_flow::{gallery_chain_query, video_bind, video_progress};
use crate::gallery_records::{photo_record, video_record};
use crate::media_inventory::media_usage;
use crate::media_stream::media_usage_query;
use crate::sqlite::{Db, Obj};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Identity<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);

#[pyfunction]
fn gallery_start_photo<'py>(
    db: &Obj<'py>,
    jobs: &Obj<'py>,
    job: &Obj<'py>,
    before: &List<'py>,
    settings: (Obj<'py>, Obj<'py>, bool),
    route: &Obj<'py>,
) -> PyResult<()> {
    let (strength, label, supported) = settings;
    let (sql, args) = photo_record(job, before, &strength, &label, supported, route)?;
    db.run(sql, args)?;
    jobs.set_item(job.getattr("id")?, job)
}

#[pyfunction]
pub(super) fn gallery_start_video<'py>(
    db: &Obj<'py>,
    answer: &Dict<'py>,
    active: &Obj<'py>,
    seed: &Obj<'py>,
    before: &List<'py>,
    ids: Identity<'py>,
    request: (Obj<'py>, Obj<'py>, Obj<'py>),
) -> PyResult<()> {
    let (video, uid, connection, gateway, source) = ids;
    let (prompt, body, started) = request;
    let (sql, args) = video_record(
        answer,
        active,
        seed,
        before,
        &video,
        &uid,
        &connection,
        &gateway,
        &source,
        &prompt,
        &body,
        &started,
    )?;
    db.run(sql, args)?;
    Ok(())
}

#[pyfunction]
pub(super) fn gallery_active_videos<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    clause: &str,
) -> PyResult<Obj<'py>> {
    db.all(
        &format!("SELECT * FROM videos WHERE user_id = ? AND {clause}"),
        (uid,),
    )
}

#[pyfunction]
pub(super) fn gallery_release_video(db: &Obj<'_>, id: &Obj<'_>, clause: &str) -> PyResult<()> {
    db.run(
        &format!("DELETE FROM videos WHERE id = ? AND gateway_id IS NULL AND {clause}"),
        (id,),
    )?;
    Ok(())
}

#[pyfunction]
fn gallery_bind_video<'py>(
    db: &Obj<'py>,
    id: &Obj<'py>,
    gateway: &Obj<'py>,
    answer: &Dict<'py>,
    active: &Obj<'py>,
    clause: &str,
) -> PyResult<bool> {
    let (sql, args) = video_bind(id, gateway, answer, active, clause)?;
    db.run(&sql, args)?.getattr("rowcount")?.eq(1)
}

#[pyfunction]
pub(super) fn gallery_video_results<'py>(
    db: &Obj<'py>,
    base: &str,
    uid: &Obj<'py>,
    job: &Obj<'py>,
    render: &Obj<'py>,
) -> PyResult<List<'py>> {
    let args = obj!(db.py(),"with_chain"=>false);
    let list = PyList::empty(db.py());
    let sql = format!("{base} AND j.user_id = ? AND j.id = ? ORDER BY f.media_id");
    for row in db.run(&sql, (uid, job))?.try_iter()? {
        list.append(render.call((row?,), Some(&args))?)?;
    }
    Ok(list)
}

#[pyfunction]
pub(super) fn gallery_update_video<'py>(
    db: &Obj<'py>,
    row: &Obj<'py>,
    body: &Dict<'py>,
    active: &Obj<'py>,
    clause: &str,
) -> PyResult<(bool, Obj<'py>)> {
    let (sql, args) = video_progress(row, body, active, clause)?;
    let changed = db.run(&sql, &args)?.getattr("rowcount")?.eq(1)?;
    Ok((changed, args.get_item(-2)?))
}

#[pyfunction]
pub(super) fn gallery_video_detail(
    db: &Obj<'_>,
    id: &Obj<'_>,
    detail: &Obj<'_>,
    clause: &str,
) -> PyResult<()> {
    db.run(
        &format!("UPDATE videos SET detail = ? WHERE id = ? AND {clause}"),
        (detail, id),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn gallery_chain_live<'py>(
    db: &Obj<'py>,
    kind: &str,
    id: Obj<'py>,
    uid: i64,
) -> PyResult<bool> {
    let (sql, args) = gallery_chain_query(kind, id, uid)?;
    Ok(!db.one(sql, args)?.is_none())
}

#[pyfunction]
fn media_space_by_type<'py>(
    db: &Obj<'py>,
    uid: Obj<'py>,
    docx: Obj<'py>,
    kinds: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let (sql, args) = media_usage_query(uid, docx);
    media_usage(&db.run(sql, args)?, kinds)
}

#[pyfunction]
fn media_has_links<'py>(
    db: &Obj<'py>,
    sql: &str,
    count: usize,
    uid: &Obj<'py>,
    medium: &Obj<'py>,
) -> PyResult<bool> {
    let args = PyTuple::new(db.py(), [uid, medium])?.as_any().mul(count)?;
    Ok(!db.one(sql, args)?.is_none())
}

#[pyfunction]
fn media_forget_cookies<'py>(db: &Obj<'py>, uid: &Obj<'py>) -> PyResult<()> {
    let (sql, args) = media_cookie_query(uid, "remove", None)?;
    db.run(sql, args)?;
    Ok(())
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(gallery_start_photo, m)?)?;
    m.add_function(wrap_pyfunction!(gallery_start_video, m)?)?;
    m.add_function(wrap_pyfunction!(gallery_active_videos, m)?)?;
    m.add_function(wrap_pyfunction!(gallery_release_video, m)?)?;
    m.add_function(wrap_pyfunction!(gallery_bind_video, m)?)?;
    m.add_function(wrap_pyfunction!(gallery_video_results, m)?)?;
    m.add_function(wrap_pyfunction!(gallery_update_video, m)?)?;
    m.add_function(wrap_pyfunction!(gallery_video_detail, m)?)?;
    m.add_function(wrap_pyfunction!(gallery_chain_live, m)?)?;
    m.add_function(wrap_pyfunction!(media_space_by_type, m)?)?;
    m.add_function(wrap_pyfunction!(media_has_links, m)?)?;
    m.add_function(wrap_pyfunction!(media_forget_cookies, m)?)?;
    Ok(())
}
