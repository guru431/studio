//! Очередь повторов API и MCP и решения наблюдателя при отмене или сбое передачи.
use crate::{
    async_task::{Task, Value},
    gallery_dispatch::gallery_active_videos,
    gallery_dispatch::gallery_video_detail,
    gallery_history::video_repeated,
    gallery_operations::video_repeat_request,
    gallery_replay::video_repeat_note,
    gallery_tasks::video_repeat,
    sqlite::Obj,
    video_flow::video_repeat_reply,
};
use pyo3::exceptions::PyTimeoutError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

type Pair<'py> = (Obj<'py>, Obj<'py>);
type D<'py> = Bound<'py, PyDict>;

fn prefix(id: &Obj<'_>) -> PyResult<String> {
    Ok(id.extract::<String>()?.chars().take(8).collect())
}

enum Target {
    Gateway {
        conn: Py<PyAny>,
        clip: Option<Py<PyAny>>,
    },
    Mcp {
        body: Py<PyAny>,
    },
}

#[pyclass(module = "studio_native._core")]
struct VideoRepeats {
    uid: i64,
    row: Py<PyAny>,
    total: usize,
    sent: usize,
    target: Target,
    made: Py<PyList>,
}

#[pymethods]
impl VideoRepeats {
    #[new]
    fn new(uid: i64, id: &Obj<'_>, remote: &Obj<'_>, repeat: &Obj<'_>) -> PyResult<Self> {
        let py = id.py();
        let app = py.import("videos")?;
        let (row, target) = if remote.is_none() {
            let row = app.call_method1("_row", (uid, id))?;
            // У удалённого или недоступного подключения выбираем текущую связь с этой моделью.
            let prior = app.call_method("_connection", (&row,), Some(&obj!(py,"gate"=>true)))?;
            let old = if prior.is_none() {
                py.None().into_bound(py)
            } else {
                row.get_item("connection_id")?
            };
            let conn = app.call_method1("_video_connection", (uid, old, row.get_item("model")?))?;
            (
                row.unbind(),
                Target::Gateway {
                    conn: conn.unbind(),
                    clip: None,
                },
            )
        } else {
            let body = video_repeat_request(
                remote,
                repeat,
                &app.getattr("mcp_sections")?,
                &app.getattr("_mcp_video_out")?,
                &app.getattr("HTTPException")?,
            )?;
            (
                remote.clone().unbind(),
                Target::Mcp {
                    body: body.unbind(),
                },
            )
        };
        Ok(Self {
            uid,
            row,
            target,
            total: repeat.getattr("count")?.extract()?,
            sent: 0,
            made: PyList::empty(py).unbind(),
        })
    }

    #[getter]
    fn source<'py>(&self, py: Python<'py>) -> PyResult<Obj<'py>> {
        self.row.bind(py).get_item("source_media_id")
    }

    fn next_request<'py>(&mut self, image: &Obj<'py>) -> PyResult<Option<Obj<'py>>> {
        if self.sent == self.total {
            return Ok(None);
        }
        let py = image.py();
        let app = py.import("videos")?;
        let row = self.row.bind(py);
        let uid = self.uid;
        let request = match &mut self.target {
            Target::Gateway { conn, clip } => {
                if clip.is_none() {
                    app.getattr("operations")?.call_method1("check", (uid,))?;
                    *clip = Some(
                        app.call_method("VideoIn", (), Some(&video_repeat(row)?))?
                            .unbind(),
                    );
                }
                app.call_method(
                    "_send",
                    (
                        uid,
                        conn.bind(py),
                        image,
                        row.get_item("source_media_id")?,
                        clip.as_ref(),
                    ),
                    Some(&obj!(py,"owned"=>false)),
                )?
            }
            Target::Mcp { body } => app.getattr("mcp_sections")?.call_method(
                "run_tool",
                ("video", row.get_item("server_id")?, uid, body.bind(py)),
                Some(&obj!(py,"stamp"=>row.get_item("stamp")?)),
            )?,
        };
        self.sent += 1;
        Ok(Some(request))
    }

    fn received(&self, db: &Obj<'_>, reply: &Obj<'_>) -> PyResult<()> {
        let py = db.py();
        let made = self.made.bind(py);
        match &self.target {
            Target::Gateway { .. } => made.append(reply),
            Target::Mcp { body } => {
                // Следующий вызов использует уже сохранённое фото первого результата.
                let uid = self.uid.into_pyobject(py)?.into_any();
                let items = video_repeat_reply(db, &uid, body.bind(py), reply)?;
                made.call_method1("extend", (items,))?;
                Ok(())
            }
        }
    }

    fn finish<'py>(&self, db: &Obj<'py>, error: &Obj<'py>) -> PyResult<D<'py>> {
        let py = db.py();
        let made = self.made.bind(py);
        let note = if error.is_none() {
            py.None().into_bound(py)
        } else {
            if made.is_empty() {
                return Err(PyErr::from_value(error.clone()));
            }
            video_repeat_note(&error.getattr("detail")?)?
        };
        match &self.target {
            Target::Gateway { .. } => {
                let app = py.import("videos")?;
                let id = self.row.bind(py).get_item("id")?;
                app.getattr("log")?.call_method1(
                    "info",
                    (
                        "ролик %s: повтор — %d из %d",
                        prefix(&id)?,
                        made.len(),
                        self.total,
                    ),
                )?;
                video_repeated(db, self.uid, made, &app.getattr("_out")?, &note)
            }
            Target::Mcp { .. } => Ok(obj!(py,"items"=>made,"message"=>note)),
        }
    }
}

#[pyfunction]
fn video_cancel_target<'py>(row: &Obj<'py>, boot: f64, stale: f64) -> PyResult<(Pair<'py>, bool)> {
    let app = row.py().import("videos")?;
    let conn = app.call_method1("_connection", (row,))?;
    let gateway = row.get_item("gateway_id")?;
    let mut search = false;
    if gateway.is_none() {
        app.call_method1("_settle", (row.get_item("id")?, "cancelled", "отменено"))?;
        if !conn.is_none() {
            let created = row.get_item("created")?.extract::<f64>()?;
            search = created < boot
                || created
                    < app
                        .getattr("clock")?
                        .call_method0("NOW")?
                        .extract::<f64>()?
                        - stale;
        }
    }
    Ok(((conn, gateway), search))
}

#[pyfunction]
pub(super) fn video_fetch_failure<'py>(
    db: &Obj<'py>,
    row: &Obj<'py>,
    conn: &Obj<'py>,
    error: &Obj<'py>,
) -> PyResult<(&'static str, Option<Obj<'py>>)> {
    let py = db.py();
    let app = py.import("videos")?;
    let id = row.get_item("id")?;
    let label = prefix(&id)?;
    let log = app.getattr("log")?;
    let upstream = app.getattr("upstream")?;
    if error.is_instance(&upstream.getattr("UpstreamRefused")?)? {
        return Ok((
            "fail",
            Some(upstream.call_method1("refused_words", (error, conn))?),
        ));
    }
    if error.is_instance_of::<PyTimeoutError>() {
        log.call_method1(
            "info",
            (
                "ролик %s: mp4 не скачан за %d с — следующий проход",
                label,
                app.getattr("FETCH_SEC")?,
            ),
        )?;
    } else if error.is_instance(&app.getattr("TooBig")?)? {
        let limit = app.getattr("VIDEO_CONTENT_MAX")?.extract::<u64>()? >> 20;
        log.call_method1("warning", ("ролик %s: mp4 больше %d МиБ", label, limit))?;
        let detail = format!("ролик больше {limit} МиБ — в историю не взят");
        return Ok(("reject", Some(detail.into_pyobject(py)?.into_any())));
    } else if error.is_instance(&app.getattr("HTTPException")?)? {
        return Ok(("drop", None));
    } else if error.is_instance(&app.getattr("httpx")?.getattr("HTTPError")?)? {
        log.call_method1(
            "info",
            (
                "ролик %s: mp4 не скачан (%s) — следующий проход",
                label,
                error.get_type().name()?,
            ),
        )?;
    } else {
        let key = if error.is_instance(&app.getattr("EmptyContent")?)? {
            "EMPTY_RETRYING"
        } else {
            "RETRYING"
        };
        let detail = app.getattr(key)?;
        log.call_method1("warning", ("ролик %s: %s", label, &detail))?;
        gallery_video_detail(db, &id, &detail, app.getattr("WHERE_ACTIVE")?.extract()?)?;
    }
    Ok(("retry", None))
}

#[pyfunction]
fn video_repeat_series(
    uid: i64,
    id: &Obj<'_>,
    remote: &Obj<'_>,
    repeat: &Obj<'_>,
) -> PyResult<Task> {
    let mut series = VideoRepeats::new(uid, id, remote, repeat)?;
    let local = remote.is_none();
    Ok(Task::new(move |io| async move {
        let input = if local {
            let image = io
                .wait(|py| {
                    let app = py.import("videos")?;
                    app.getattr("forms")?.call_method1(
                        "photo",
                        (
                            uid,
                            py.None(),
                            series.source(py)?,
                            app.getattr("VIDEO_PIXELS")?,
                        ),
                    )
                })
                .await;
            Python::attach(|py| {
                let app = py.import("videos")?;
                match image {
                    Err(e) if e.is_instance(py, &app.getattr("UploadError")?) => {
                        let details = obj!(py,"code"=>"image","message"=>e.value(py).str()?);
                        Err(PyErr::from_value(app.call_method1(
                            "HTTPException",
                            (e.value(py).getattr("status")?, details),
                        )?))
                    }
                    result => result,
                }
            })?
        } else {
            Python::attach(|py| py.None())
        };
        let mut failure = None;
        while let Some(request) = Python::attach(|py| {
            series
                .next_request(input.bind(py))
                .map(|next| next.map(Bound::unbind))
        })? {
            let reply = io.wait(|py| Ok(request.into_bound(py))).await;
            let error = Python::attach(|py| -> PyResult<_> {
                match reply {
                    Err(e)
                        if e.is_instance(py, &py.import("videos")?.getattr("HTTPException")?) =>
                    {
                        Ok(Some(e.into_value(py).into_any()))
                    }
                    result => {
                        series.received(&py.import("state")?.getattr("DB")?, result?.bind(py))?;
                        Ok(None)
                    }
                }
            })?;
            if error.is_some() {
                failure = error;
                break;
            }
        }
        Python::attach(|py| {
            series
                .finish(
                    &py.import("state")?.getattr("DB")?,
                    failure.unwrap_or_else(|| py.None()).bind(py),
                )
                .map(|out| out.into_any().unbind())
        })
    }))
}

#[pyfunction]
fn video_cancel_owner(db: &Obj<'_>, uid: i64) -> PyResult<Task> {
    let py = db.py();
    let app = py.import("videos")?;
    let rows: Vec<Value> = gallery_active_videos(
        db,
        uid.into_pyobject(py)?.as_any(),
        app.getattr("WHERE_ACTIVE")?.extract()?,
    )?
    .extract()?;
    Ok(Task::new(move |io| async move {
        for row in rows {
            let (conn, mut remote, search) = Python::attach(|py| {
                let app = py.import("videos")?;
                video_cancel_target(
                    row.bind(py),
                    app.getattr("BOOT")?.extract()?,
                    app.getattr("SEND_STALE_SEC")?.extract()?,
                )
                .map(|((conn, id), search)| (conn.unbind(), id.unbind(), search))
            })?;
            if search {
                let data = io
                    .wait(|py| py.import("videos")?.call_method1("_listing", (&conn,)))
                    .await?;
                remote = Python::attach(|py| -> PyResult<_> {
                    let app = py.import("videos")?;
                    let list = if data.is_truthy(py)? {
                        data.into_bound(py)
                    } else {
                        PyList::empty(py).into_any()
                    };
                    let form = app.call_method1("_form_of", (&row, &conn))?;
                    let found =
                        app.call_method1("_pick", (list, form, row.bind(py).get_item("created")?))?;
                    if found.is_none() {
                        Ok(py.None())
                    } else {
                        Ok(found.get_item("id")?.unbind())
                    }
                })?;
            }
            let id = Python::attach(|py| row.bind(py).get_item("id").map(Bound::unbind))?;
            if Python::attach(|py| !conn.is_none(py) && !remote.is_none(py)) {
                io.wait(|py| {
                    py.import("videos")?
                        .call_method1("_drop_quietly", (conn, remote, &id))
                })
                .await?;
            }
            Python::attach(|py| {
                py.import("videos")?
                    .call_method1("_settle", (id, "cancelled", "отменено"))
                    .map(|_| ())
            })?;
        }
        Ok(Python::attach(|py| py.None()))
    }))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(video_repeat_series, m)?)?;
    m.add_function(wrap_pyfunction!(video_cancel_owner, m)?)?;
    m.add_class::<VideoRepeats>()?;
    m.add_function(wrap_pyfunction!(video_cancel_target, m)?)?;
    m.add_function(wrap_pyfunction!(video_fetch_failure, m)?)?;
    Ok(())
}
