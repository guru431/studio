//! Группы фото и видео, проверка доступности исходников и ответов шлюза.
use crate::{
    gallery::mcp_video_view,
    gallery_dispatch::gallery_chain_live,
    gallery_inputs::with_image,
    gallery_state::video_mcp_chain,
    gallery_tasks::video_arguments,
    history_sources::{chain_source_image, chain_visible_server},
    media_gateway::video_identifier,
    media_inspection::video_prepare_frame,
    photo::photo_series,
    photo_delivery::{photo_busy, photo_model, photo_released, video_sequence},
    sqlite::Obj as V,
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

type D<'py> = Bound<'py, PyDict>;
type Pair<'py> = (V<'py>, V<'py>);
type Triple<'py> = (V<'py>, V<'py>, V<'py>);
type Quad<'py> = (V<'py>, V<'py>, V<'py>, V<'py>);
type SeriesRequest<'py> = (V<'py>, V<'py>, D<'py>, (usize, String, Vec<Option<f64>>));
type SeriesInput<'py> = (V<'py>, V<'py>, String, V<'py>, V<'py>);

#[pyclass]
struct GallerySources {
    db: Py<PyAny>,
    uid: i64,
    of_image: Py<PyAny>,
}

#[pymethods]
impl GallerySources {
    #[new]
    fn new(db: Py<PyAny>, uid: i64, of_image: Py<PyAny>) -> Self {
        Self { db, uid, of_image }
    }

    fn local<'py>(&self, mid: &V<'py>) -> PyResult<Option<V<'py>>> {
        let py = mid.py();
        let uid = self.uid.into_pyobject(py)?.into_any();
        let row = chain_source_image(self.db.bind(py), &uid, mid)?;
        if row.is_none() {
            return Ok(None);
        }
        self.of_image.bind(py).call1((self.uid, row)).map(Some)
    }

    fn image_row<'py>(&self, mid: &V<'py>) -> PyResult<V<'py>> {
        mid.py()
            .import("chains")?
            .call_method1("_image_row", (self.uid, mid))
    }

    fn source<'py>(&self, mid: &V<'py>) -> PyResult<V<'py>> {
        mid.py()
            .import("chains")?
            .call_method1("of_source", (self.uid, mid))
    }

    fn remote<'py>(&self, mid: &V<'py>) -> PyResult<Option<V<'py>>> {
        let py = mid.py();
        let images = py.import("images")?;
        let row = images.call_method1("_mcp_photo_row", (self.uid, mid))?;
        if row.is_truthy()?
            && chain_visible_server(self.db.bind(py), &row.get_item("server_id")?)?.is_truthy()?
        {
            return images.call_method1("_mcp_photo_out", (row,)).map(Some);
        }
        Ok(None)
    }

    fn live(&self, kind: &str, ident: V<'_>) -> PyResult<bool> {
        let py = ident.py();
        if kind == "mcp" {
            return Ok(!py
                .import("images")?
                .call_method1("_mcp_photo_row", (self.uid, ident))?
                .is_none());
        }
        gallery_chain_live(self.db.bind(py), kind, ident, self.uid)
    }
}

fn sources(py: Python<'_>, uid: i64) -> PyResult<Bound<'_, GallerySources>> {
    let app = py.import("chains")?;
    let db = app.getattr("state")?.getattr("DB")?;
    Bound::new(
        py,
        GallerySources::new(db.unbind(), uid, app.getattr("of_image")?.unbind()),
    )
}

#[pyfunction]
fn gallery_source_chain<'py>(user_id: i64, media_id: &V<'py>) -> PyResult<Bound<'py, PyList>> {
    let py = media_id.py();
    let reader = sources(py, user_id)?;
    crate::photo::source_chain(
        media_id,
        &reader.getattr("local")?,
        &reader.getattr("remote")?,
        py.import("chains")?.getattr("MAX_DEPTH")?.extract()?,
    )
}

#[pyfunction]
fn gallery_image_chain<'py>(user_id: i64, row: &V<'py>) -> PyResult<Bound<'py, PyList>> {
    let py = row.py();
    crate::chains::image_chain(
        row,
        &sources(py, user_id)?.getattr("image_row")?,
        py.import("chains")?.getattr("MAX_DEPTH")?.extract()?,
    )
}

#[pyfunction]
fn gallery_video_chain<'py>(user_id: i64, row: &V<'py>) -> PyResult<Bound<'py, PyList>> {
    crate::chains::video_chain(row, &sources(row.py(), user_id)?.getattr("source")?)
}

#[pyfunction]
fn gallery_video_counts<'py>(user_id: i64, rows: &V<'py>) -> PyResult<D<'py>> {
    let py = rows.py();
    let app = py.import("chains")?;
    let lookup = sources(py, user_id)?.getattr("source")?;
    crate::gallery_history::video_history_counts(
        &app.getattr("state")?.getattr("DB")?,
        user_id,
        rows,
        app.getattr("MAX_DEPTH")?.extract()?,
        &lookup,
    )
}

#[pyfunction]
fn gallery_visible_chain<'py>(user_id: i64, chain: &V<'py>) -> PyResult<Vec<D<'py>>> {
    crate::photo::visible_chain(chain, &sources(chain.py(), user_id)?.getattr("live")?)
}

#[pyfunction]
fn photo_guard(
    uid: i64,
    check: &V<'_>,
    prune: &V<'_>,
    active: &V<'_>,
    error: &V<'_>,
) -> PyResult<()> {
    check.call1((uid,))?;
    prune.call0()?;
    let current = active.call1((uid,))?;
    if !current.is_none() {
        return Err(PyErr::from_value(
            error.call1((409, photo_busy(&current)?))?,
        ));
    }
    Ok(())
}

#[pyfunction]
pub(super) fn photo_series_request<'py>(
    uid: i64,
    body: &V<'py>,
    inputs: Pair<'py>,
    services: Triple<'py>,
    upscale: &V<'py>,
    error: &V<'py>,
    refuse: &V<'py>,
) -> PyResult<SeriesRequest<'py>> {
    let (resolve, policy, options) = services;
    let (image, mask) = inputs;
    let (conn, model): Pair = resolve
        .call1((
            uid,
            "photo",
            body.getattr("connection_id")?,
            body.getattr("model")?,
        ))?
        .extract()?;
    let trusted = policy.call_method1("api_model_trusted", (&conn,))?;
    policy.call_method1(
        "require_media",
        (
            uid,
            trusted,
            body.getattr("source_media_id")?,
            body.getattr("mask_media_id")?,
        ),
    )?;
    let option = options
        .call1((&conn, "photo", &model))?
        .cast_into::<PyDict>()?;
    let kind = conn.getattr("kind")?.extract::<String>()?;
    if let Some(failure) = photo_model(&kind, &option, !mask.is_none(), upscale)? {
        return Err(PyErr::from_value(error.call1((422, failure))?));
    }
    let series = photo_series(
        &body.getattr("series")?,
        body.getattr("strength")?.extract()?,
        !image.is_none(),
        &kind,
        &option,
    );
    let py = body.py();
    match series {
        Err(e) if e.is_instance_of::<PyValueError>(py) => {
            Err(PyErr::from_value(refuse.call1((e.value(py).str()?,))?))
        }
        result => Ok((conn, model, option, result?)),
    }
}

#[pyfunction]
pub(super) fn photo_series_input<'py>(
    body: &V<'py>,
    image: &V<'py>,
    count: usize,
    vary: &str,
    seeds: &V<'py>,
    image_size: &V<'py>,
    sizes: &V<'py>,
) -> PyResult<SeriesInput<'py>> {
    let values = seeds.call1((body.getattr("seed")?, count, vary))?;
    let seed = values.get_item(0)?;
    let size = body.getattr("size")?;
    let size = if size.eq("original")? {
        let (w, h): (usize, usize) = image_size.call1((image,))?.extract()?;
        format!("{w}x{h}")
    } else {
        sizes.get_item(size)?.extract()?
    };
    Ok((
        values,
        seed,
        size,
        body.getattr("source_media_id")?,
        body.getattr("mask_media_id")?,
    ))
}

#[pyfunction]
pub(super) fn photo_live_files(
    uid: i64,
    saved: &V<'_>,
    ids: &V<'_>,
    idle: &V<'_>,
    media: &V<'_>,
    error: &V<'_>,
) -> PyResult<()> {
    if saved.is_truthy()? {
        idle.call1((uid,))?;
    }
    for mid in ids.try_iter()? {
        let mid = mid?;
        if !mid.is_none() && !media.call_method1("alive", (uid, mid))?.is_truthy()? {
            return Err(PyErr::from_value(
                error.call1((404, media.getattr("GONE")?))?,
            ));
        }
    }
    Ok(())
}

#[pyfunction]
pub(super) fn photo_upscale_job<'py>(
    uid: i64,
    engine: Pair<'py>,
    source: Triple<'py>,
    scale: &V<'py>,
    ids: Triple<'py>,
    chain: &V<'py>,
    insert: &V<'py>,
) -> PyResult<V<'py>> {
    let py = scale.py();
    let (job, new_id, now) = ids;
    let (id, image, size) = source;
    let fields = obj!(py,"id"=>new_id.call0()?.getattr("hex")?,"user_id"=>uid,"conn"=>engine.0,"model"=>engine.1,"prompt"=>"","size"=>size,"seed"=>0,"started"=>now.call0()?,"kind"=>"edit","image"=>image,"source_media_id"=>&id,"upscale_scale"=>scale);
    let item = job.call((), Some(&fields))?;
    let history = chain.call1((uid, id))?;
    insert.call1((
        &item,
        history,
        py.None(),
        item.getattr("options")?.call_method1("get", ("label",))?,
        false,
    ))?;
    Ok(item)
}

#[pyfunction]
pub(super) fn photo_text_job<'py>(
    uid: i64,
    engine: Pair<'py>,
    prompt: &V<'py>,
    picture: &V<'py>,
    jobs: &V<'py>,
    ids: Triple<'py>,
) -> PyResult<V<'py>> {
    let py = prompt.py();
    let (job, new_id, now) = ids;
    let fields = obj!(py,"id"=>new_id.call0()?.getattr("hex")?,"user_id"=>uid,"conn"=>engine.0,"model"=>engine.1,"prompt"=>prompt,"size"=>"","seed"=>0,"started"=>now.call0()?);
    if picture.is_none() {
        fields.set_item("kind", "translation")?;
        fields.set_item("detail", "жду карту или перевожу")?;
    } else {
        let (image, upload, input): Triple = picture.extract()?;
        fields.set_item("kind", "description")?;
        fields.set_item("detail", "жду карту или описываю фото")?;
        fields.set_item("image", image)?;
        let mid = if upload.is_none() {
            input.call_method1("get", ("source_media_id",))?
        } else {
            py.None().into_bound(py)
        };
        fields.set_item("source_media_id", mid)?;
    }
    let item = job.call((), Some(&fields))?;
    jobs.set_item(item.getattr("id")?, &item)?;
    Ok(item)
}

#[pyfunction]
pub(super) fn photo_release_result<'py>(
    reply: &V<'py>,
    conn: &V<'py>,
    upstream: &V<'py>,
) -> PyResult<D<'py>> {
    let code = reply.getattr("status_code")?.extract()?;
    let message = match code {
        409 => upstream.call_method1("message", (reply,))?,
        200 => reply.py().None().into_bound(reply.py()),
        _ => upstream.call_method1("gateway_error", (reply, conn))?,
    };
    photo_released(code, &message)
}

#[pyfunction]
fn video_remote_view<'py>(
    row: &V<'py>,
    with_chain: bool,
    active: &V<'py>,
    now: &V<'py>,
    chains: &V<'py>,
) -> PyResult<D<'py>> {
    let uid = row.get_item("user_id")?;
    let source = chains.call_method1("of_source", (&uid, row.get_item("source_media_id")?))?;
    let out = mcp_video_view(
        row,
        source.len()? + 1,
        now.call0()?.extract()?,
        active,
        with_chain,
    )?;
    if with_chain {
        video_mcp_chain(
            &out,
            chains.call_method1("annotate", (uid, source))?.cast()?,
        )?;
    }
    Ok(out)
}

#[pyfunction]
fn video_connection<'py>(
    row: &V<'py>,
    gate: bool,
    get: &V<'py>,
    error: &V<'py>,
) -> PyResult<Option<V<'py>>> {
    let py = row.py();
    match get.call(
        (row.get_item("user_id")?, row.get_item("connection_id")?),
        Some(&obj!(py,"gate"=>gate)),
    ) {
        Err(e) if e.is_instance(py, error) => Ok(None),
        result => result.map(Some),
    }
}

#[pyfunction]
pub(super) fn video_gateway_list<'py>(reply: &V<'py>, decode: &V<'py>) -> PyResult<Option<V<'py>>> {
    if !reply.getattr("is_success")?.is_truthy()? {
        return Ok(None);
    }
    let data = decode.call1((reply,))?.call_method1("get", ("data",))?;
    Ok(data.is_instance_of::<PyList>().then_some(data))
}

#[pyfunction]
fn video_input_frame<'py>(
    data: &V<'py>,
    body: &V<'py>,
    render: &V<'py>,
    error: &V<'py>,
) -> PyResult<(V<'py>, String)> {
    let py = data.py();
    let source = with_image(data, Some(&["PNG", "JPEG", "WEBP"]), |frame| {
        frame.call_method1("convert", ("RGB",))
    })?;
    let ops = py.import("PIL.ImageOps")?;
    let blur = py.import("PIL.ImageFilter")?.getattr("GaussianBlur")?;
    video_prepare_frame(data, &source, body, &ops, &blur, render, error)
}

#[pyfunction]
pub(super) fn video_model_request<'py>(
    uid: i64,
    body: &V<'py>,
    resolve: &V<'py>,
    options: &V<'py>,
    profile: &V<'py>,
    error: &V<'py>,
) -> PyResult<V<'py>> {
    let py = body.py();
    let (conn, model): Pair = resolve
        .call1((
            uid,
            "video",
            body.getattr("connection_id")?,
            body.getattr("model")?,
        ))?
        .extract()?;
    body.setattr("model", model)?;
    if body.getattr("sequence_seconds")?.is_truthy()? {
        let configure = || -> PyResult<()> {
            let option = options.call1((&conn, "video", body.getattr("model")?))?;
            video_sequence(body, option.cast()?)
        };
        match configure() {
            Err(e) if e.is_instance_of::<PyValueError>(py) => {
                return Err(PyErr::from_value(error.call1((e.value(py).str()?,))?));
            }
            other => other?,
        }
    }
    profile.call1((&conn, body))?;
    Ok(conn)
}

#[pyfunction]
pub(super) fn video_edit_frame(
    uid: i64,
    source: &V<'_>,
    body: &V<'_>,
    protected: &V<'_>,
    error: &V<'_>,
) -> PyResult<bool> {
    let orient = !body.getattr("orientation")?.eq("source")?;
    if source.is_truthy()? && orient && protected.call1((uid, source))?.is_truthy()? {
        return Err(PyErr::from_value(
            error.call1(("Нельзя менять ориентацию защищённого источника",))?,
        ));
    }
    Ok(orient || body.getattr("refine_motion")?.is_truthy()?)
}

#[pyfunction]
pub(super) fn video_submit_reply<'py>(
    reply: &V<'py>,
    conn: &V<'py>,
    decode: &V<'py>,
    refusal: &V<'py>,
    error: &V<'py>,
) -> PyResult<(V<'py>, Option<V<'py>>, bool)> {
    let answer = decode.call1((reply,))?;
    if !reply.getattr("is_success")?.is_truthy()? {
        let failure = refusal.call1((reply, conn))?;
        let code = reply.getattr("status_code")?.extract::<u16>()?;
        return Ok((answer, Some(failure), matches!(code, 502 | 504)));
    }
    if !video_identifier(&answer.call_method1("get", ("id",))?) {
        let e = error.call1((
            502,
            obj!(reply.py(),"code"=>"gateway","message"=>"шлюз вернул ролик без id"),
        ))?;
        return Ok((answer, Some(e), false));
    }
    Ok((answer, None, false))
}

#[pyfunction]
pub(super) fn video_repeat_request<'py>(
    row: &V<'py>,
    repeat: &V<'py>,
    sections: &V<'py>,
    output: &V<'py>,
    error: &V<'py>,
) -> PyResult<V<'py>> {
    let py = row.py();
    let id = row.get_item("source_media_id")?;
    let source = if id.is_truthy()? {
        sections.call_method("FileIn", (), Some(&obj!(py,"media_id"=>id)))?
    } else {
        repeat.getattr("source")?
    };
    if sections
        .getattr("GALLERY_ACTIVE")?
        .contains(row.get_item("status")?)?
        || source.is_none()
    {
        return Err(PyErr::from_value(error.call1((
            409,
            obj!(py,"code"=>"source","message"=>"Для повтора выберите исходное фото"),
        ))?));
    }
    let seconds = if row.get_item("video")?.is_truthy()? {
        py.None().into_bound(py)
    } else {
        output
            .call((row,), Some(&obj!(py,"with_chain"=>false)))?
            .get_item("seconds")?
    };
    let fields = obj!(py,"tool"=>row.get_item("tool")?,"arguments"=>video_arguments(row,&seconds)?,"record"=>true,"files"=>obj!(py,"artifact_id"=>source));
    sections.call_method("RunIn", (), Some(&fields))
}

#[pyfunction]
pub(super) fn video_followup<'py>(
    uid: i64,
    row: &V<'py>,
    conn: &V<'py>,
    combined: &V<'py>,
    active: &V<'py>,
    services: Quad<'py>,
    policy: &V<'py>,
) -> PyResult<Option<Pair<'py>>> {
    let (get, check, resolve, form) = services;
    let live = get.call1((uid, row.get_item("id")?))?;
    if !active.contains(live.get_item("state")?)? || !live.get_item("media_id")?.eq(combined)? {
        return Ok(None);
    }
    check.call1((uid,))?;
    let current = resolve.call1((uid, row.get_item("connection_id")?, row.get_item("model")?))?;
    if !current.getattr("base_url")?.eq(conn.getattr("base_url")?)? {
        return Err(PyValueError::new_err(()));
    }
    let trusted = policy.call_method1("api_model_trusted", (&current,))?;
    policy.call_method1(
        "require_media",
        (uid, trusted, row.get_item("source_media_id")?),
    )?;
    let fields = form.call1((live, &current))?;
    Ok(Some((current, fields)))
}

// Запоздалое уведомление не должно снять наблюдателя следующего прохода.
#[pyclass]
struct ReleaseTask {
    watching: Py<PyAny>,
    key: Py<PyAny>,
}

#[pymethods]
impl ReleaseTask {
    fn __call__(&self, task: &V<'_>) -> PyResult<()> {
        let py = task.py();
        let watching = self.watching.bind(py);
        let key = self.key.bind(py);
        if watching.call_method1("get", (key,))?.is(task) {
            watching.del_item(key)?;
        }
        Ok(())
    }
}

pub(super) fn watch_task(watching: &V<'_>, key: &V<'_>, task: &V<'_>) -> PyResult<()> {
    let release = ReleaseTask {
        watching: watching.clone().unbind(),
        key: key.clone().unbind(),
    };
    task.call_method1("add_done_callback", (Py::new(task.py(), release)?,))?;
    Ok(())
}

#[pyfunction]
pub(super) fn video_start_tasks<'py>(
    groups: &V<'py>,
    watching: &V<'py>,
    schedule: &V<'py>,
    poll: &V<'py>,
) -> PyResult<Bound<'py, PyList>> {
    let tasks = PyList::empty(groups.py());
    for pair in groups.try_iter()? {
        let (conn_id, group): Pair = pair?.extract()?;
        let task = schedule.call1((poll.call1((group,))?,))?;
        watching.set_item(&conn_id, &task)?;
        watch_task(watching, &conn_id, &task)?;
        tasks.append(task)?;
    }
    Ok(tasks)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<GallerySources>()?;
    m.add_function(wrap_pyfunction!(gallery_source_chain, m)?)?;
    m.add_function(wrap_pyfunction!(gallery_image_chain, m)?)?;
    m.add_function(wrap_pyfunction!(gallery_video_chain, m)?)?;
    m.add_function(wrap_pyfunction!(gallery_video_counts, m)?)?;
    m.add_function(wrap_pyfunction!(gallery_visible_chain, m)?)?;
    m.add_function(wrap_pyfunction!(photo_guard, m)?)?;
    m.add_function(wrap_pyfunction!(photo_series_request, m)?)?;
    m.add_function(wrap_pyfunction!(photo_series_input, m)?)?;
    m.add_function(wrap_pyfunction!(photo_live_files, m)?)?;
    m.add_function(wrap_pyfunction!(photo_upscale_job, m)?)?;
    m.add_function(wrap_pyfunction!(photo_text_job, m)?)?;
    m.add_function(wrap_pyfunction!(photo_release_result, m)?)?;
    m.add_function(wrap_pyfunction!(video_remote_view, m)?)?;
    m.add_function(wrap_pyfunction!(video_connection, m)?)?;
    m.add_function(wrap_pyfunction!(video_gateway_list, m)?)?;
    m.add_function(wrap_pyfunction!(video_input_frame, m)?)?;
    m.add_function(wrap_pyfunction!(video_model_request, m)?)?;
    m.add_function(wrap_pyfunction!(video_edit_frame, m)?)?;
    m.add_function(wrap_pyfunction!(video_submit_reply, m)?)?;
    m.add_function(wrap_pyfunction!(video_repeat_request, m)?)?;
    m.add_function(wrap_pyfunction!(video_followup, m)?)?;
    m.add_function(wrap_pyfunction!(video_start_tasks, m)?)?;
    Ok(())
}
