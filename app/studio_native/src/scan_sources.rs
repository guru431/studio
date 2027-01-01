//! Выбор движка и сохранённого источника документа, выдача страниц и очереди.
use crate::{
    agent_json::json_decode,
    document_batches::{document_visible_query, scan_coordinates_query},
    document_flows::document_mcp_model,
    document_queries::{
        scan_occupancy_query, scan_pending_query, scan_progress_query, translation_queue_query,
    },
    document_records::{scan_layer_start, scan_queue_query},
    scan_history::scan_repeat_input,
    scan_lifecycle::{document_queue_limit, scan_editable, scan_runners_idle, scan_terminal},
    scan_review::{scan_external, scan_repeat_files},
    sqlite::{Db, Obj as V},
    translation_delivery::translation_routes,
};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};
type D<'py> = Bound<'py, PyDict>;
type Triple<'py> = (V<'py>, V<'py>, V<'py>);

fn fail<T>(error: &V<'_>, status: u16, code: &str, message: &str) -> PyResult<T> {
    Err(PyErr::from_value(error.call1((
        status,
        obj!(error.py(),"code"=>code,"message"=>message),
    ))?))
}

#[pyfunction]
fn document_source<'py>(
    uid: i64,
    section: &str,
    selection: &V<'py>,
    connection: &V<'py>,
    model: &V<'py>,
    resolve: &V<'py>,
    pin: &V<'py>,
) -> PyResult<Triple<'py>> {
    let none = selection.py().None().into_bound(selection.py());
    if selection.is_none() {
        let (conn, model) = resolve
            .call1((uid, section, connection, model))?
            .extract()?;
        return Ok((conn, model, none));
    }
    let source = pin.call1((uid, section, selection))?;
    Ok((none, document_mcp_model(&source)?, source))
}

#[pyfunction]
fn document_saved_source<'py>(
    uid: i64,
    row: &V<'py>,
    section: &str,
    gate: bool,
    lookup: Triple<'py>,
    error: &V<'py>,
    missing: &str,
) -> PyResult<Triple<'py>> {
    let py = row.py();
    let (get, resolve, check) = lookup;
    let mcp = row.get_item("mcp_source")?;
    let none = py.None().into_bound(py);
    if mcp.is_truthy()? {
        let source = json_decode(&mcp)?;
        check.call1((uid, section, &source))?;
        let model = if section == "ocr" {
            none.clone()
        } else {
            row.get_item("model")?
        };
        return Ok((none, model, source));
    }
    let id = row.get_item("connection_id")?;
    let options = obj!(py,"gate"=>gate);
    let conn = match get.call((uid, &id), Some(&options)) {
        Ok(conn) => conn,
        Err(e) if e.is_instance(py, error) => return fail(error, 409, "no_connection", missing),
        Err(e) => return Err(e),
    };
    if section == "ocr" {
        return Ok((conn, none.clone(), none));
    }
    let (conn, model) = resolve
        .call((uid, section, id, row.get_item("model")?), Some(&options))?
        .extract()?;
    Ok((conn, model, none))
}

fn check_lock(uid: i64, sid: &V<'_>, lock: &V<'_>, error: &V<'_>) -> PyResult<()> {
    let rules = lock.getattr("RESTRICTED")?;
    if rules.call_method0("get")?.is_truthy()?
        && lock
            .call_method1("scan_sections", (uid, sid))?
            .bitand(rules.call_method0("get")?)?
            .is_truthy()?
    {
        return fail(error, 423, "locked", "Раздел заблокирован");
    }
    Ok(())
}

#[pyfunction]
fn document_visible<'py>(
    db: &V<'py>,
    uid: i64,
    id: &V<'py>,
    columns: &str,
    translation: bool,
    lock: &V<'py>,
    error: &V<'py>,
) -> PyResult<V<'py>> {
    if !translation {
        check_lock(uid, id, lock, error)?;
    }
    let (query, params) = document_visible_query(uid, id, columns, translation);
    let row = db.one(&query, params)?;
    if row.is_none() {
        return fail(
            error,
            404,
            "gone",
            if translation {
                "такого перевода нет"
            } else {
                "такого документа нет"
            },
        );
    }
    if translation
        && row.get_item("scan_id")?.is_truthy()?
        && row.get_item("source_media_id")?.is_none()
    {
        check_lock(uid, &row.get_item("scan_id")?, lock, error)?;
    }
    Ok(row)
}

#[pyfunction]
pub(super) fn scan_page_access(
    db: &V<'_>,
    row: &V<'_>,
    sid: &V<'_>,
    page: &V<'_>,
    terminal: &V<'_>,
    error: &V<'_>,
) -> PyResult<()> {
    if !page.is_none() {
        scan_terminal(row, terminal, error)?;
        let p = db.one(
            "SELECT state FROM scan_pages WHERE scan_id = ? AND n = ?",
            (sid, page),
        )?;
        return scan_editable(&p, error);
    }
    if !terminal.contains(row.get_item("state")?)? {
        return fail(error, 409, "running", "документ ещё не распознан");
    }
    if db
        .one(
            "SELECT 1 FROM scan_pages WHERE scan_id = ? AND state IN ('done', 'layer') LIMIT 1",
            (sid,),
        )?
        .is_none()
    {
        return fail(error, 409, "empty", "в документе нет распознанного текста");
    }
    Ok(())
}

#[pyfunction]
fn document_queue_check(
    db: &V<'_>,
    uid: i64,
    kinds: &V<'_>,
    limit: usize,
    error: &V<'_>,
) -> PyResult<()> {
    let row = if kinds.is_none() {
        let (sql, args) = scan_queue_query(uid, true);
        db.one(sql, args)?
    } else {
        let (sql, args) = translation_queue_query(uid, kinds, true)?;
        db.one(&sql, args)?
    };
    document_queue_limit(row.get_item(0)?.extract()?, limit, !kinds.is_none(), error)
}

#[pyfunction]
fn scan_pending_ids<'py>(
    db: &V<'py>,
    uid: i64,
    running: &V<'py>,
    ids: &V<'py>,
) -> PyResult<Vec<V<'py>>> {
    if !ids.is_truthy()? {
        return Ok(vec![]);
    }
    let (sql, args) = scan_pending_query(uid, running, ids)?;
    db.run(&sql, args)?
        .try_iter()?
        .map(|r| r?.get_item("id"))
        .collect()
}

#[pyfunction]
fn scan_counts<'py>(db: &V<'py>, ids: &V<'py>) -> PyResult<(V<'py>, V<'py>)> {
    let (sql, args) = scan_progress_query(ids)?;
    let row = db.one(&sql, args)?;
    Ok((row.get_item(1)?, row.get_item(0)?))
}

#[pyfunction]
fn scan_slot(
    db: &V<'_>,
    uid: i64,
    running: &V<'_>,
    outside: (D<'_>, D<'_>),
    key: &V<'_>,
    tasks: Option<(D<'_>, V<'_>)>,
) -> PyResult<bool> {
    if scan_external(&outside.0, &outside.1, uid, key)? {
        return Ok(tasks.is_none());
    }
    let (sql, args) = scan_occupancy_query(Some(uid), running)?;
    let occupied = !db.one(&sql, args)?.is_none();
    match tasks {
        Some((runners, settling)) if !occupied => scan_runners_idle(&runners, uid, &settling),
        _ => Ok(occupied),
    }
}

#[pyfunction]
fn scan_lines_source<'py>(
    db: &V<'py>,
    uid: i64,
    row: &V<'py>,
    wanted: &str,
    get: &V<'py>,
    error: &V<'py>,
) -> PyResult<Option<V<'py>>> {
    let (sql, args) = scan_coordinates_query(&row.get_item("id")?, wanted, true);
    if db.one(&sql, args)?.is_none() {
        return Ok(None);
    }
    match get.call1((uid, row.get_item("connection_id")?)) {
        Ok(conn) => Ok((!conn.getattr("s06")?.is_truthy()?).then_some(conn)),
        Err(e) if e.is_instance(row.py(), error) => Ok(None),
        Err(e) => Err(e),
    }
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub(super) fn scan_launch_layer<'py>(
    db: &V<'py>,
    uid: i64,
    sid: &V<'py>,
    row: &V<'py>,
    queued: &str,
    lookup: Triple<'py>,
    check: Triple<'py>,
    state: (D<'py>, D<'py>, V<'py>),
    now: &V<'py>,
) -> PyResult<bool> {
    let (lines, private, refuse) = lookup;
    let (active, queue, capture) = check;
    let (failed, jobs, job) = state;
    let conn = lines.call1((uid, row))?;
    if conn.is_none() {
        return Ok(false);
    }
    refuse.call1((&conn, private.call1((sid,))?))?;
    active.call1((uid,))?;
    queue.call1((uid,))?;
    let (sql, args) = scan_layer_start(row, queued)?;
    db.run(sql, args)?;
    failed.call_method1("pop", (sid, db.py().None()))?;
    let params = obj!(db.py(),"id"=>sid,"user_id"=>uid,"conn"=>conn,"stage_at"=>now.call0()?,"epoch"=>capture.call1((uid,))?);
    jobs.set_item(sid, job.call((), Some(&params))?)?;
    Ok(true)
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn scan_repeat_job<'py>(
    db: &V<'py>,
    uid: &V<'py>,
    sid: &V<'py>,
    conn: &V<'py>,
    model: &V<'py>,
    mcp: &V<'py>,
    terminal: &V<'py>,
    error: &V<'py>,
    services: Triple<'py>,
    private: &V<'py>,
    create: &V<'py>,
) -> PyResult<V<'py>> {
    let py = db.py();
    let (media, sections, cleaner) = services;
    let (row, pages) = scan_repeat_input(db, uid, sid, terminal, error)?;
    let pages = PyList::new(py, pages)?;
    let source = row.get_item("source_media_id")?;
    let (files, ids) = scan_repeat_files(&source, &pages)?;
    let mut args = vec![
        uid.clone(),
        "scans".into_pyobject(py)?.into_any(),
        sid.clone(),
        mcp.clone(),
        source.clone(),
    ];
    args.extend(ids);
    sections.call_method1("require_repeat_target", PyTuple::new(py, args)?)?;
    for file in files {
        if file.is_none() || !media.call_method1("alive", (uid, file))?.is_truthy()? {
            return Err(PyErr::from_value(
                error.call1((404, media.getattr("GONE")?))?,
            ));
        }
    }
    let hidden = private.call1((sid,))?;
    if mcp.is_none() {
        cleaner.call_method1("refuse_ocr", (conn, hidden))?;
    } else if hidden.is_truthy()? {
        let item = sections.call_method1("media_source_item", (uid, "ocr", mcp))?;
        if cleaner
            .call_method1("is_external_url", (item.get_item("url")?,))?
            .is_truthy()?
        {
            return fail(
                error,
                409,
                "cleaner_ocr",
                cleaner.getattr("OCR_PRIVATE")?.extract()?,
            );
        }
    }
    let opts =
        obj!(py,"origin"=>"section","source_media_id"=>source,"pages"=>pages,"mcp_source"=>mcp);
    create.call((uid, conn, model, row.get_item("name")?), Some(&opts))
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub(super) fn translation_scan_route(
    uid: i64,
    sid: &V<'_>,
    conn: &V<'_>,
    source: &V<'_>,
    private: &V<'_>,
    lookup: &V<'_>,
    cleaner: &V<'_>,
    error: &V<'_>,
) -> PyResult<()> {
    if !sid.is_truthy()? || !private.call1((sid,))?.is_truthy()? {
        return Ok(());
    }
    let external = if source.is_truthy()? {
        let item = lookup.call1((uid, "translate", source))?;
        cleaner
            .call_method1("is_external_url", (item.get_item("url")?,))?
            .is_truthy()?
    } else {
        cleaner.call_method1("is_external", (conn,))?.is_truthy()?
            && !conn.getattr("cleaner")?.is_truthy()?
            && !conn.getattr("routed")?.is_truthy()?
    };
    if external {
        return fail(
            error,
            409,
            "cleaner_ocr",
            cleaner.getattr("OCR_PRIVATE")?.extract()?,
        );
    }
    Ok(())
}

#[pyfunction]
pub(super) fn translation_scan_ready(
    db: &V<'_>,
    uid: i64,
    sid: &V<'_>,
    unread: &V<'_>,
) -> PyResult<bool> {
    if sid.is_none() {
        return Ok(false);
    }
    let scan = db.one(
        "SELECT state FROM scans WHERE id = ? AND user_id = ? AND deleted IS NULL",
        (sid, uid),
    )?;
    Ok(!scan.is_none() && scan.get_item("state")?.eq("done")? && unread.call1((sid,))?.is_none())
}

#[pyfunction]
pub(super) fn translation_enqueue_file<'py>(
    uid: i64,
    engine: Triple<'py>,
    file: Triple<'py>,
    languages: (V<'py>, V<'py>),
    parts: Triple<'py>,
    reader: &V<'py>,
    enqueue: Triple<'py>,
) -> PyResult<(V<'py>, V<'py>)> {
    let py = reader.py();
    let (conn, model, mcp) = engine;
    let (kind, name, media_id) = file;
    let (text, pages, blocks) = parts;
    let (check, scan, create) = enqueue;
    let sid = if pages.is_none() {
        py.None().into_bound(py)
    } else {
        check.call1((uid, "file"))?;
        let opts = obj!(py,"origin"=>"section","source_media_id"=>&media_id,"pages"=>pages);
        scan.call(
            (uid, reader.get_item(0)?, reader.get_item(1)?, &name),
            Some(&opts),
        )?
    };
    let opts = translation_routes(&mcp, reader, kind.extract()?)?;
    opts.set_item("kind", kind)?;
    opts.set_item("name", name)?;
    opts.set_item("source_lang", languages.0)?;
    opts.set_item("target_lang", languages.1)?;
    opts.set_item("source", text)?;
    opts.set_item("source_media_id", media_id)?;
    opts.set_item("scan_id", &sid)?;
    opts.set_item("blocks", blocks)?;
    Ok((create.call((uid, conn, model), Some(&opts))?, sid))
}
pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(document_source, m)?)?;
    m.add_function(wrap_pyfunction!(document_saved_source, m)?)?;
    m.add_function(wrap_pyfunction!(document_visible, m)?)?;
    m.add_function(wrap_pyfunction!(scan_page_access, m)?)?;
    m.add_function(wrap_pyfunction!(document_queue_check, m)?)?;
    m.add_function(wrap_pyfunction!(scan_pending_ids, m)?)?;
    m.add_function(wrap_pyfunction!(scan_counts, m)?)?;
    m.add_function(wrap_pyfunction!(scan_slot, m)?)?;
    m.add_function(wrap_pyfunction!(scan_lines_source, m)?)?;
    m.add_function(wrap_pyfunction!(scan_launch_layer, m)?)?;
    m.add_function(wrap_pyfunction!(scan_repeat_job, m)?)?;
    m.add_function(wrap_pyfunction!(translation_scan_route, m)?)?;
    m.add_function(wrap_pyfunction!(translation_scan_ready, m)?)?;
    m.add_function(wrap_pyfunction!(translation_enqueue_file, m)?)?;
    Ok(())
}
