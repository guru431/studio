//! Приём задания шлюзом, восстановление после потери ответа и наблюдение за готовыми сегментами.
use crate::{
    async_task::{Io, Task, Value},
    gallery_dispatch::{
        gallery_release_video, gallery_start_video, gallery_update_video, gallery_video_results,
    },
    gallery_flow::{video_request_state, video_submission},
    gallery_history::video_prefix,
    gallery_operations::{video_followup, video_model_request, video_submit_reply},
    gallery_replay::video_unreachable,
    gallery_state::video_repeat_source,
    gallery_tasks::{video_error, video_request, video_segment},
    gallery_updates::{video_drop_unbound, video_has_reservation, video_move_to_trash},
    sqlite::Obj,
    video_transfer::video_submission_result,
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList};

type D<'py> = Bound<'py, PyDict>;
type Request<'py> = (Option<Obj<'py>>, Obj<'py>, Obj<'py>);
type Step<'py> = (&'static str, Option<Obj<'py>>);

#[pyfunction]
pub(super) fn video_parse_request<'py>(uid: i64, fields: &D<'py>) -> PyResult<Request<'py>> {
    let py = fields.py();
    let app = py.import("videos")?;
    let (source, values) = video_request(fields)?;
    let body = app
        .getattr("VideoIn")?
        .call_method1("model_validate", (values,))?;
    let conn = video_model_request(
        uid,
        &body,
        &app.getattr("sections")?.getattr("resolve")?,
        &app.getattr("model_options")?.getattr("get")?,
        &app.getattr("_profile")?,
        &app.getattr("UploadError")?,
    )?;
    Ok((source, body, conn))
}

#[pyclass(module = "studio_native._core")]
struct VideoAttempt {
    #[pyo3(get)]
    id: Py<PyAny>,
    #[pyo3(get)]
    started: Py<PyAny>,
    #[pyo3(get)]
    chosen: bool,
    #[pyo3(get)]
    form: Py<PyAny>,
    uid: i64,
    conn: Py<PyAny>,
    source: Py<PyAny>,
    body: Py<PyAny>,
    seed: Py<PyAny>,
    prompt: Py<PyAny>,
}

impl VideoAttempt {
    fn insert<'py>(
        &self,
        db: &Obj<'py>,
        app: &Obj<'py>,
        gateway: Obj<'py>,
        reply: &D<'py>,
    ) -> PyResult<()> {
        let py = db.py();
        let uid = self.uid.into_pyobject(py)?.into_any();
        let source = self.source.bind(py);
        let before = app
            .getattr("chains")?
            .call_method1("of_source", (&uid, source))?;
        let key = (
            self.id.bind(py).clone(),
            uid,
            self.conn.bind(py).getattr("id")?,
            gateway,
            source.clone(),
        );
        let details = (
            self.prompt.bind(py).clone(),
            self.body.bind(py).clone(),
            self.started.bind(py).clone(),
        );
        gallery_start_video(
            db,
            reply,
            &app.getattr("ACTIVE")?,
            self.seed.bind(py),
            before.cast()?,
            key,
            details,
        )
    }
}

#[pymethods]
impl VideoAttempt {
    #[new]
    fn new(
        db: &Obj<'_>,
        uid: i64,
        conn: &Obj<'_>,
        source: &Obj<'_>,
        body: &Obj<'_>,
    ) -> PyResult<Self> {
        let py = db.py();
        let app = py.import("videos")?;
        app.call_method1("_profile", (conn, body))?;
        let policy = app.getattr("protected_policy")?;
        policy.call_method1(
            "require_media",
            (
                uid,
                policy.call_method1("api_model_trusted", (conn,))?,
                source,
            ),
        )?;
        let model = app
            .getattr("model_options")?
            .call_method1("api_id", (conn, "video", body.getattr("model")?))?;
        let (chosen, seed, prompt, form): (bool, Py<PyAny>, Py<PyAny>, Py<PyAny>) =
            video_submission(body, &model, &app.getattr("secrets")?.getattr("randbelow")?)?
                .extract()?;
        let attempt = Self {
            id: app
                .getattr("uuid")?
                .call_method0("uuid4")?
                .getattr("hex")?
                .unbind(),
            started: app.getattr("clock")?.call_method0("NOW")?.unbind(),
            chosen,
            form,
            uid,
            seed,
            prompt,
            conn: conn.clone().unbind(),
            source: source.clone().unbind(),
            body: body.clone().unbind(),
        };
        // Ручной seed не доказывает владение записью общего списка. До ответа сохраняем только свой seed.
        if chosen {
            let placeholder = obj!(py, "detail"=>app.getattr("SENDING")?);
            attempt.insert(db, &app, py.None().into_bound(py), &placeholder)?;
        }
        Ok(attempt)
    }

    fn accept(&self, db: &Obj<'_>, reply: &D<'_>) -> PyResult<&'static str> {
        let py = db.py();
        let app = py.import("videos")?;
        let id = self.id.bind(py);
        if !app
            .getattr("media")?
            .call_method1("alive", (self.uid, self.source.bind(py)))?
            .is_truthy()?
        {
            return Ok("gone");
        }
        let gateway = reply.as_any().get_item("id")?;
        if !self.chosen {
            self.insert(db, &app, gateway, reply)?;
        } else if !app
            .call_method1("_attach", (id, gateway, reply))?
            .is_truthy()?
        {
            return Ok("cancelled");
        }
        Ok("accepted")
    }

    fn submitted<'py>(
        &self,
        db: &Obj<'py>,
        reply: &Obj<'py>,
        failure: &Obj<'py>,
    ) -> PyResult<Step<'py>> {
        let py = db.py();
        let app = py.import("videos")?;
        if !failure.is_none() {
            app.getattr("log")?.call_method1(
                "warning",
                (
                    "ролик пользователя %d не создан: %s",
                    self.uid,
                    failure.getattr("status_code")?,
                ),
            )?;
            return Ok(("failed", Some(failure.clone())));
        }
        // Пока шлюз принимал запрос, владелец мог очистить историю. Принятое
        // задание следует снять до удаления временной записи и исходника.
        if let Err(e) = app
            .getattr("operations")?
            .call_method1("check", (self.uid,))
        {
            if e.is_instance(py, &app.getattr("HTTPException")?) {
                return Ok(("inactive", Some(e.into_value(py).into_bound(py).into_any())));
            }
            return Err(e);
        }
        let status = self.accept(db, reply.cast()?)?;
        if status == "accepted" {
            let body = self.body.bind(py);
            let prefix: String = self
                .id
                .bind(py)
                .extract::<&str>()?
                .chars()
                .take(8)
                .collect();
            app.getattr("log")?.call_method1(
                "info",
                (
                    "ролик %s: создан, %d с, %s",
                    prefix,
                    body.getattr("seconds")?,
                    body.getattr("quality")?,
                ),
            )?;
        }
        Ok((status, None))
    }

    fn cleanup(&self, db: &Obj<'_>, status: &str, owned: bool) -> PyResult<bool> {
        let py = db.py();
        let app = py.import("videos")?;
        let id = self.id.bind(py);
        match status {
            "inactive" => video_drop_unbound(db, id)?,
            "failed" if owned => return Ok(true),
            "failed" | "gone" => {
                gallery_release_video(db, id, app.getattr("WHERE_ACTIVE")?.extract()?)?;
                if status == "gone" {
                    let gone = app.getattr("media")?.getattr("GONE")?;
                    return Err(PyErr::from_value(
                        app.call_method1("HTTPException", (404, gone))?,
                    ));
                }
            }
            "cancelled" => {
                app.call_method1("_row", (self.uid, id))?;
                return Ok(false);
            }
            _ => return Err(PyValueError::new_err("unexpected video submission state")),
        }
        Ok(owned)
    }
}

#[pyfunction]
fn video_submit_error<'py>(error: &Obj<'py>, conn: &Obj<'py>) -> PyResult<(Obj<'py>, bool)> {
    let py = error.py();
    let app = py.import("videos")?;
    let upstream = app.getattr("upstream")?;
    if error.is_instance(&upstream.getattr("UpstreamRefused")?)? {
        let words = upstream.call_method1("refused_words", (error, conn))?;
        let detail = obj!(py,"code"=>"refused","message"=>words);
        return Ok((app.call_method1("HTTPException", (409, detail))?, false));
    }
    let http = app.getattr("httpx")?;
    // При отказе подключения шлюз ещё не получил задания. Повторный поиск нужен лишь при потере ответа.
    let connected = !error.is_instance(&http.getattr("ConnectError")?)?
        && !error.is_instance(&http.getattr("ConnectTimeout")?)?
        && !error.is_instance(&http.getattr("PoolTimeout")?)?;
    let info = video_unreachable(
        error,
        &http.getattr("TimeoutException")?,
        &app.getattr("VIDEO_TIMEOUT_SEC")?,
    )?;
    Ok((app.call_method1("HTTPException", info)?, connected))
}

#[pyfunction]
pub(super) fn video_repeat_reply<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    body: &Obj<'py>,
    reply: &Obj<'py>,
) -> PyResult<Bound<'py, PyList>> {
    let py = db.py();
    let app = py.import("videos")?;
    let (job, id) = video_repeat_source(reply)?;
    if let Some(source) = id {
        if source.is_truthy()? {
            let value = app.getattr("mcp_sections")?.call_method(
                "FileIn",
                (),
                Some(&obj!(py,"media_id"=>source)),
            )?;
            body.getattr("files")?.set_item("artifact_id", value)?;
        }
    }
    gallery_video_results(
        db,
        app.getattr("MCP_VIDEOS")?.extract()?,
        uid,
        &job,
        &app.getattr("_mcp_video_out")?,
    )
}

#[pyfunction]
pub(super) fn video_stop_record<'py>(
    db: &Obj<'py>,
    uid: i64,
    id: &Obj<'py>,
    words: &Obj<'py>,
    trash: bool,
) -> PyResult<bool> {
    let py = db.py();
    let app = py.import("videos")?;
    if !words.is_none() {
        let detail = obj!(py,"code"=>"gateway","message"=>words);
        return Err(PyErr::from_value(
            app.call_method1("HTTPException", (502, detail))?,
        ));
    }
    if trash {
        app.call_method1("_row", (uid, id))?;
        video_move_to_trash(db, &app.getattr("clock")?.call_method0("NOW")?, id)?;
    }
    app.call_method1("_settle", (id, "cancelled", "отменено"))?
        .is_truthy()
}

#[pyfunction]
fn video_segment_saved(
    db: &Obj<'_>,
    row: &Obj<'_>,
    combined: &Obj<'_>,
    owned: &Obj<'_>,
) -> PyResult<bool> {
    let app = db.py().import("videos")?;
    let (assembled, remaining, next) = video_segment(row)?;
    let seed = app
        .getattr("secrets")?
        .call_method1("randbelow", (1_u64 << 32,))?
        .extract()?;
    if !video_prefix(
        db,
        row,
        combined,
        (assembled, next, seed),
        &app.getattr("SENDING")?,
        app.getattr("WHERE_ACTIVE")?.extract()?,
        owned,
    )? {
        return Ok(false);
    }
    if remaining == 0 {
        app.call_method1("_settle", (row.get_item("id")?, "done", "готово", combined))?;
    }
    Ok(remaining != 0)
}

#[pyfunction]
fn video_last_frame<'py>(path: &Obj<'py>, maximum: usize) -> PyResult<Obj<'py>> {
    if path.call_method0("stat")?.getattr("st_size")?.gt(maximum)? {
        return Err(PyValueError::new_err(()));
    }
    let data = path.call_method0("read_bytes")?;
    let bytes = data.cast::<PyBytes>()?.as_bytes();
    if bytes.len() > maximum || !bytes.starts_with(b"\x89PNG") {
        return Err(PyValueError::new_err(()));
    }
    Ok(data)
}

#[pyfunction]
pub(super) fn video_resume_state<'py>(
    db: &Obj<'py>,
    row: &Obj<'py>,
    conn: &Obj<'py>,
    data: &Obj<'py>,
) -> PyResult<Step<'py>> {
    let app = db.py().import("videos")?;
    let since = row.get_item("created")?;
    if data.is_none() {
        let now = app.getattr("clock")?.call_method0("NOW")?;
        if !since.lt(now.sub(app.getattr("RESUME_GIVEUP_SEC")?)?)? {
            return Ok(("retry", None));
        }
    } else {
        let form = app.call_method1("_form_of", (row, conn))?;
        let found = app.call_method1("_pick", (data, form, since))?;
        if !found.is_none() {
            let gateway = found.get_item("id")?;
            if app
                .call_method1("_attach", (row.get_item("id")?, &gateway, found))?
                .is_truthy()?
            {
                return Ok(("found", None));
            }
            if !video_has_reservation(db, &gateway)?.is_truthy()? {
                return Ok(("drop", Some(gateway)));
            }
            return Ok(("claimed", None));
        }
    }
    let stopped = app.getattr("INTERRUPTED")?;
    let detail = app.getattr("LOST_UNFOUND")?;
    Ok((
        "fail",
        Some(
            format!("{stopped} — {detail}")
                .into_pyobject(db.py())?
                .into_any(),
        ),
    ))
}

#[pyfunction]
pub(super) fn video_watch_reply<'py>(
    db: &Obj<'py>,
    row: &Obj<'py>,
    conn: &Obj<'py>,
    reply: &Obj<'py>,
    content: bool,
) -> PyResult<Step<'py>> {
    let py = db.py();
    let app = py.import("videos")?;
    let status = reply.getattr("status_code")?.extract()?;
    let success = if content {
        status == 200
    } else {
        reply.getattr("is_success")?.is_truthy()?
    };
    let upstream = app.getattr("upstream")?;
    match video_request_state(status, success) {
        "forgotten" => {
            let detail = row.get_item("detail")?;
            let key = if detail.eq(app.getattr("RETRYING")?)? {
                "UNSAVED"
            } else if detail.eq(app.getattr("EMPTY_RETRYING")?)? {
                "EMPTY_UNSAVED"
            } else {
                "FORGOTTEN"
            };
            return Ok(("fail", Some(app.getattr(key)?)));
        }
        "refused" => {
            return Ok((
                "fail",
                Some(upstream.call_method1("gateway_error", (reply, conn))?),
            ));
        }
        "retry" => return Ok(("retry", None)),
        _ if content => return Ok(("accept", None)),
        _ => {}
    }
    let data = upstream.call_method1("json_body", (reply,))?;
    let body = data.cast::<PyDict>()?;
    let (active, seed) = gallery_update_video(
        db,
        row,
        body,
        &app.getattr("ACTIVE")?,
        app.getattr("WHERE_ACTIVE")?.extract()?,
    )?;
    if active {
        let state = data.call_method1("get", ("status",))?;
        if state.eq("completed")? {
            return Ok(("fetch", Some(seed)));
        }
        if state.eq("failed")? {
            return Ok((
                "failed",
                Some(video_error(body)?.into_pyobject(py)?.into_any()),
            ));
        }
    }
    Ok(("wait", None))
}

// В общей очереди допускается восстановление потерянного ответа только по seed Studio.
async fn submit(
    io: &Io,
    uid: i64,
    conn: &Value,
    form: &Value,
    image: Value,
    started: &Value,
    chosen: bool,
) -> PyResult<(Value, Value)> {
    let reply = io
        .wait(|py| {
            let app = py.import("videos")?;
            let url = app
                .getattr("connections")?
                .call_method1("slot_url", (conn, "/videos"))?;
            let files = obj!(py,"input_reference"=>("input.png",image,"image/png"));
            let opts =
                obj!(py,"timeout"=>app.getattr("VIDEO_TIMEOUT_SEC")?,"data"=>form,"files"=>files);
            app.getattr("upstream")?
                .call_method("request", (conn, "POST", url), Some(&opts))
        })
        .await;
    let (answer, failure, lost) = Python::attach(|py| -> PyResult<_> {
        let app = py.import("videos")?;
        let upstream = app.getattr("upstream")?;
        match reply {
            Ok(reply) => {
                let (answer, failure, lost) = video_submit_reply(
                    reply.bind(py),
                    conn.bind(py),
                    &upstream.getattr("json_body")?,
                    &app.getattr("_refusal")?,
                    &app.getattr("HTTPException")?,
                )?;
                Ok((
                    answer.unbind(),
                    failure.map_or_else(|| py.None(), Bound::unbind),
                    lost,
                ))
            }
            Err(e)
                if e.is_instance(py, &upstream.getattr("UpstreamRefused")?)
                    || e.is_instance(py, &app.getattr("httpx")?.getattr("HTTPError")?) =>
            {
                let (failure, lost) = video_submit_error(e.value(py), conn.bind(py))?;
                Ok((PyDict::new(py).into_any().unbind(), failure.unbind(), lost))
            }
            Err(e) => Err(e),
        }
    })?;
    let found = if chosen && lost {
        io.wait(|py| {
            py.import("videos")?
                .call_method1("_adopt", (conn, form, started))
        })
        .await?
    } else {
        Python::attach(|py| py.None())
    };
    Python::attach(|py| {
        video_submission_result(
            uid,
            answer.bind(py),
            failure.bind(py),
            lost,
            chosen,
            found.bind(py),
        )
        .map(|(data, error)| (data.unbind(), error.unbind()))
    })
}

#[pyfunction]
fn video_send(
    db: &Obj<'_>,
    uid: i64,
    conn: &Obj<'_>,
    image: Value,
    source: &Obj<'_>,
    body: &Obj<'_>,
    owned: bool,
) -> PyResult<Task> {
    let attempt = VideoAttempt::new(db, uid, conn, source, body)?;
    let db = db.clone().unbind();
    Ok(Task::new(move |io| async move {
        let (answer, failure) = submit(
            &io,
            uid,
            &attempt.conn,
            &attempt.form,
            image,
            &attempt.started,
            attempt.chosen,
        )
        .await?;
        let (status, error) = Python::attach(|py| {
            attempt
                .submitted(db.bind(py), answer.bind(py), failure.bind(py))
                .map(|(status, error)| (status, error.map(Bound::unbind)))
        })?;
        if status != "accepted" {
            if status != "failed" {
                io.wait(|py| {
                    py.import("videos")?.call_method1(
                        "_drop_quietly",
                        (&attempt.conn, answer.bind(py).get_item("id")?, &attempt.id),
                    )
                })
                .await?;
            }
            if Python::attach(|py| attempt.cleanup(db.bind(py), status, owned))? {
                io.wait(|py| {
                    py.import("media")?.call_method(
                        "delete_async",
                        (uid, &attempt.source),
                        Some(&obj!(py,"video_attempt"=>&attempt.id)),
                    )
                })
                .await?;
            }
            if let Some(error) = error {
                return Err(Python::attach(|py| PyErr::from_value(error.into_bound(py))));
            }
        }
        Ok(attempt.id)
    }))
}

#[pyfunction]
fn video_continue(
    row: Value,
    conn: Value,
    current: Value,
    joined: Value,
    image: Value,
    owned: Value,
) -> Task {
    Task::new(move |io| async move {
        let (uid, vid, previous) = Python::attach(|py| -> PyResult<_> {
            let row = row.bind(py);
            Ok((
                row.get_item("user_id")?.extract::<i64>()?,
                row.get_item("id")?.unbind(),
                row.get_item("media_id")?.unbind(),
            ))
        })?;
        let combined = if Python::attach(|py| previous.is_truthy(py))? {
            io.wait(|py| {
                let media = py.import("media")?;
                let inputs = PyList::new(
                    py,
                    [
                        media.call_method1("path", (uid, &previous))?,
                        media.call_method1("path", (uid, &current))?,
                    ],
                )?;
                py.import("audio")?
                    .call_method1("_operate", ("concat_video", inputs, &joined))
            })
            .await?;
            let saved = io
                .wait(|py| {
                    py.import("media")?.call_method1(
                        "save_temporary",
                        (
                            uid,
                            joined,
                            "video/mp4",
                            "sequence.mp4",
                            py.import("videos")?.getattr("VIDEO_CONTENT_MAX")?,
                        ),
                    )
                })
                .await?;
            Python::attach(|py| owned.call_method1(py, "add", (&saved,)))?;
            saved
        } else {
            Python::attach(|py| current.clone_ref(py))
        };
        // Сначала фиксируем воспроизводимую часть. После ожидания заново проверяем
        // принадлежность исходника, адрес подключения и доступ к модели.
        let more = Python::attach(|py| {
            video_segment_saved(
                &py.import("state")?.getattr("DB")?,
                row.bind(py),
                combined.bind(py),
                owned.bind(py),
            )
        })?;
        if !more {
            return Ok(Python::attach(|py| py.None()));
        }
        io.wait(|py| {
            let file = py.import("media")?.call_method1("path", (uid, current))?;
            py.import("audio")?
                .call_method1("_operate", ("last_frame", PyList::new(py, [file])?, &image))
        })
        .await?;
        let frame = io
            .wait(|py| {
                let app = py.import("videos")?;
                py.import("asyncio")?.call_method1(
                    "to_thread",
                    (
                        app.getattr("core")?.getattr("video_last_frame")?,
                        image,
                        app.getattr("VIDEO_UPLOAD")?,
                    ),
                )
            })
            .await?;
        let plan = Python::attach(|py| {
            let app = py.import("videos")?;
            let services = (
                app.getattr("_row")?,
                app.getattr("operations")?.getattr("check")?,
                app.getattr("_video_connection")?,
                app.getattr("_form_of")?,
            );
            video_followup(
                uid,
                row.bind(py),
                conn.bind(py),
                combined.bind(py),
                &app.getattr("ACTIVE")?,
                services,
                &app.getattr("protected_policy")?,
            )
            .map(|pair| pair.map(|(active, form)| (active.unbind(), form.unbind())))
        })?;
        if let Some((active, form)) = plan {
            let started =
                Python::attach(|py| py.import("clock")?.call_method0("NOW").map(Bound::unbind))?;
            let (answer, failure) = submit(&io, uid, &active, &form, frame, &started, true).await?;
            let (gateway, bound) = Python::attach(|py| -> PyResult<_> {
                if !failure.is_none(py) {
                    return Err(PyErr::from_value(failure.into_bound(py)));
                }
                let gateway = answer.bind(py).get_item("id")?;
                let bound = py
                    .import("videos")?
                    .call_method1("_attach", (&vid, &gateway, answer))?
                    .is_truthy()?;
                Ok((gateway.unbind(), bound))
            })?;
            if !bound {
                io.wait(|py| {
                    py.import("videos")?
                        .call_method1("_drop_quietly", (active, gateway, vid))
                })
                .await?;
            }
        }
        Ok(Python::attach(|py| py.None()))
    })
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(video_send, m)?)?;
    m.add_function(wrap_pyfunction!(video_continue, m)?)?;
    m.add_class::<VideoAttempt>()?;
    m.add_function(wrap_pyfunction!(video_parse_request, m)?)?;
    m.add_function(wrap_pyfunction!(video_submit_error, m)?)?;
    m.add_function(wrap_pyfunction!(video_repeat_reply, m)?)?;
    m.add_function(wrap_pyfunction!(video_stop_record, m)?)?;
    m.add_function(wrap_pyfunction!(video_segment_saved, m)?)?;
    m.add_function(wrap_pyfunction!(video_last_frame, m)?)?;
    m.add_function(wrap_pyfunction!(video_resume_state, m)?)?;
    m.add_function(wrap_pyfunction!(video_watch_reply, m)?)?;
    Ok(())
}
