//! Выбор страниц, приём загруженных сканов и повторные задания.
use crate::{
    document_flows::scan_retry_engine, gallery_inputs::with_image, scan_jobs::scan_waiting,
    scan_lifecycle::scan_tiff_files, scan_pipeline::scan_tiff, scans::scan_numbers,
    sqlite::Obj as V,
};
use pyo3::exceptions::{PyEOFError, PyOSError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

type Triple<'py> = (V<'py>, V<'py>, V<'py>);
type Bounds<'a> = (Option<usize>, Option<usize>, &'a str);

#[pyfunction]
pub(super) fn document_stem(name: &str) -> &str {
    name.rsplit_once('.').map_or(name, |(stem, _)| stem)
}

#[pyfunction]
pub(super) fn scan_selection(
    count: usize,
    bounds: Bounds<'_>,
    tiff: bool,
    limit: usize,
    error: &V<'_>,
    messages: (&str, V<'_>),
) -> PyResult<Vec<usize>> {
    let py = error.py();
    match scan_numbers(count, bounds.0, bounds.1, bounds.2, tiff, limit) {
        Err(e) if e.is_instance_of::<PyValueError>(py) => {
            let words = if e.value(py).str()? == "many" {
                messages.0.to_owned()
            } else {
                messages.1.call_method1("format", (count,))?.extract()?
            };
            Err(PyErr::from_value(error.call1((words, count))?))
        }
        result => result,
    }
}

#[pyfunction]
pub(super) fn scan_tiff_input<'py>(
    files: &Bound<'py, PyList>,
    bounds: Bounds<'_>,
    render: &V<'py>,
    maximum: usize,
    error: &V<'py>,
    messages: (&str, V<'py>),
) -> PyResult<(V<'py>, Vec<&'static str>)> {
    let py = files.py();
    let file = files.get_item(0)?;
    let scan_error = render.getattr("ScanError")?;
    let many = messages.0;
    let result = with_image(&file.get_item(1)?, Some(&["TIFF"]), |image| {
        let pages = scan_selection(
            image.getattr("n_frames")?.extract()?,
            bounds,
            true,
            render.getattr("PAGES_MAX")?.extract()?,
            error,
            messages,
        )?;
        let pages = PyList::new(py, pages)?;
        let limits = (
            render
                .getattr("image_upload")?
                .getattr("VIDEO_PIXELS")?
                .extract()?,
            render.getattr("MAX_SIDE")?.extract()?,
            maximum,
        );
        let converted = scan_tiff(
            image,
            &pages,
            &file.get_item(0)?.extract::<String>()?,
            limits,
            &py.import("PIL.ImageOps")?.getattr("exif_transpose")?,
            &render.getattr("_png")?,
        )?;
        let large = render.getattr("PHOTO_TOO_BIG")?.extract::<String>()?;
        scan_tiff_files(files, &converted, &pages, &scan_error, (&large, many))
    });
    match result {
        Err(e)
            if e.is_instance_of::<PyOSError>(py)
                || e.is_instance_of::<PyEOFError>(py)
                || e.is_instance(
                    py,
                    &py.import("PIL.Image")?.getattr("DecompressionBombError")?,
                ) =>
        {
            Err(PyErr::from_value(
                scan_error.call1((render.getattr("BROKEN")?,))?,
            ))
        }
        other => other,
    }
}

#[pyfunction]
pub(super) fn scan_admit(
    uid: i64,
    conn: &V<'_>,
    source: &V<'_>,
    attachment: &V<'_>,
    operations: &V<'_>,
    cleaner: &V<'_>,
    queue: &V<'_>,
) -> PyResult<()> {
    operations.call_method1("check", (uid,))?;
    if source.is_none() {
        let private = !attachment.is_none()
            && cleaner
                .call_method1("attachment_routed", (attachment,))?
                .is_truthy()?;
        cleaner.call_method1("refuse_ocr", (conn, private))?;
    }
    queue.call1((uid,))?;
    Ok(())
}

#[pyfunction]
pub(super) fn scan_track(
    jobs: &V<'_>,
    job: &V<'_>,
    sid: &V<'_>,
    uid: i64,
    engine: (V<'_>, V<'_>),
    now: &V<'_>,
    capture: &V<'_>,
) -> PyResult<()> {
    let fields = obj!(jobs.py(),"id"=>sid,"user_id"=>uid,"conn"=>engine.0,"mcp_source"=>engine.1,"stage_at"=>now,"epoch"=>capture.call1((uid,))?);
    jobs.set_item(sid, job.call((), Some(&fields))?)
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
#[pyo3(signature = (uid, engine, name, upload, alive, create, error, handwriting=false))]
pub(super) fn scan_accept_upload<'py>(
    uid: i64,
    engine: Triple<'py>,
    name: &V<'py>,
    upload: Triple<'py>,
    alive: &V<'py>,
    create: &V<'py>,
    error: &V<'py>,
    handwriting: bool,
) -> PyResult<(V<'py>, usize)> {
    let py = name.py();
    let (numbers, saved, formats) = upload;
    for mid in saved.try_iter()? {
        if !alive.call1((uid, mid?))?.is_truthy()? {
            return Err(PyErr::from_value(error.call1((
                409,
                obj!(py,"code"=>"gone","message"=>"файл удалён во время загрузки"),
            ))?));
        }
    }
    let none = py.None().into_bound(py);
    let photos = formats.is_truthy()?;
    let pages = scan_waiting(&numbers, if photos { &saved } else { &none })?;
    let count = pages.len();
    let args = obj!(py,"origin"=>"section","source_media_id"=>if photos {none}else{saved.get_item(0)?},"pages"=>pages,"mcp_source"=>engine.2);
    if handwriting {
        args.set_item("handwriting", true)?;
    }
    Ok((
        create.call((uid, engine.0, engine.1, name), Some(&args))?,
        count,
    ))
}

#[pyfunction]
pub(super) fn scan_retry_request<'py>(
    uid: i64,
    sid: &V<'py>,
    row: &V<'py>,
    body: &V<'py>,
    actions: Triple<'py>,
    error: &V<'py>,
) -> PyResult<(V<'py>, bool)> {
    let (source, again, retry) = actions;
    if scan_retry_engine(body, error)? {
        let (conn, model, mcp): Triple = source
            .call1((
                uid,
                body.getattr("mcp")?,
                body.getattr("connection_id")?,
                body.getattr("model")?,
            ))?
            .extract()?;
        if mcp.is_truthy()?
            || !conn.getattr("id")?.eq(row.get_item("connection_id")?)?
            || !model.eq(row.get_item("model")?)?
        {
            let args = obj!(sid.py(),"mcp_source"=>mcp);
            return Ok((again.call((uid, sid, conn, model), Some(&args))?, true));
        }
    }
    retry.call1((uid, sid, body.getattr("page")?))?;
    Ok((sid.clone(), false))
}

#[pyfunction]
fn scan_restore_lease(
    leased: &V<'_>,
    uid: i64,
    ident: &V<'_>,
    get: &V<'_>,
    error: &V<'_>,
) -> PyResult<()> {
    let py = get.py();
    match get.call((uid, ident), Some(&obj!(py,"gate"=>false))) {
        Ok(conn) => leased.set_item(conn.getattr("base_url")?, conn),
        Err(e) if e.is_instance(py, error) => Ok(()),
        Err(e) => Err(e),
    }
}

#[pyfunction]
pub(super) fn scan_finish_lease(
    leased: &V<'_>,
    url: &V<'_>,
    conn: &V<'_>,
    scanning: &V<'_>,
) -> PyResult<()> {
    if leased.call_method1("get", (url,))?.is(conn) && !scanning.call0()?.is_truthy()? {
        leased.del_item(url)?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn scan_layer_status<'py>(
    uid: i64,
    sid: &V<'py>,
    row: &V<'py>,
    terminal: &V<'py>,
    lines: &V<'py>,
    failed: &V<'py>,
) -> PyResult<Bound<'py, PyDict>> {
    let ready = terminal.contains(row.get_item("state")?)? && lines.call1((uid, row))?.is_none();
    Ok(obj!(row.py(),"ready"=>ready,"error"=>failed.call_method1("get",(sid,))?))
}
pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(document_stem, m)?)?;
    m.add_function(wrap_pyfunction!(scan_selection, m)?)?;
    m.add_function(wrap_pyfunction!(scan_tiff_input, m)?)?;
    m.add_function(wrap_pyfunction!(scan_admit, m)?)?;
    m.add_function(wrap_pyfunction!(scan_track, m)?)?;
    m.add_function(wrap_pyfunction!(scan_accept_upload, m)?)?;
    m.add_function(wrap_pyfunction!(scan_retry_request, m)?)?;
    m.add_function(wrap_pyfunction!(scan_restore_lease, m)?)?;
    m.add_function(wrap_pyfunction!(scan_finish_lease, m)?)?;
    m.add_function(wrap_pyfunction!(scan_layer_status, m)?)?;
    Ok(())
}
