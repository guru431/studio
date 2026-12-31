//! Запросы к сервисам образцов и подготовка звуковой дорожки для дубляжа.
use crate::{
    async_task::{Task, Value},
    audio_parts::speech_post_failure,
    dubbing_requests::speech_gateway_reply,
    sample_exchange::FaceSample,
};
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::{PyEOFError, PyFileNotFoundError, PyOSError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

#[pyfunction]
fn sample_voice_request(send: Value, files: Value, options: Value) -> Task {
    Task::new(move |io| async move {
        let body = io
            .wait(|py| {
                let app = py.import("sample_tools")?;
                py.import("asyncio")?.call_method1(
                    "to_thread",
                    (
                        app.getattr("core")?.getattr("sample_voice_input")?,
                        files,
                        options,
                        app.getattr("LANGUAGES")?,
                        app.getattr("documents")?,
                    ),
                )
            })
            .await?;
        let result = io
            .wait(|py| {
                send.bind(py).call(
                    ("/v1/audio/speech/clone",),
                    Some(&obj!(py, "method"=>"POST", "limit"=>24 << 20, "json"=>body)),
                )
            })
            .await?;
        let data = io
            .wait(|py| {
                let validate = py
                    .import("sample_tools")?
                    .getattr("core")?
                    .getattr("sample_voice_output")?;
                py.import("asyncio")?
                    .call_method1("to_thread", (validate, result))
            })
            .await?;
        Python::attach(|py| ("speech.wav", data).into_py_any(py))
    })
}

#[pyfunction]
fn sample_face_request_job(send: Value, files: Value, options: Value) -> Task {
    Task::new(move |io| async move {
        let prepared = io
            .wait(|py| {
                let app = py.import("sample_tools")?;
                py.import("asyncio")?.call_method1(
                    "to_thread",
                    (
                        app.getattr("core")?.getattr("FaceSample")?,
                        files,
                        options,
                        app.getattr("uuid")?.getattr("uuid4")?,
                        app.getattr("graph")?,
                        app.getattr("image_upload")?.getattr("normalize_image")?,
                    ),
                )
            })
            .await?;
        let job = Python::attach(|py| -> PyResult<_> {
            Ok(prepared.into_bound(py).cast_into::<FaceSample>()?.unbind())
        })?;
        let mut result = Python::attach(|py| py.None());
        loop {
            let next = Python::attach(|py| {
                job.try_borrow_mut(py)?
                    .step(result.bind(py))
                    .map(|step| step.map(|(route, args, wait)| (route, args.unbind(), wait)))
            })?;
            let Some((route, args, wait)) = next else {
                break;
            };
            if wait {
                io.wait(|py| py.import("clock")?.call_method1("SLEEP", (1,)))
                    .await?;
            }
            result = io
                .wait(|py| send.bind(py).call((route,), Some(args.bind(py))))
                .await?;
        }
        let picture = io
            .wait(|py| {
                let changed = py.import("sample_tools")?.getattr("changed")?;
                py.import("asyncio")?
                    .call_method1("to_thread", (changed, result, &job.try_borrow(py)?.target))
            })
            .await?;
        Python::attach(|py| ("portrait.png", picture).into_py_any(py))
    })
}

#[pyfunction]
fn speech_send_request(conn: Value, url: Value, timeout: Value, options: Py<PyDict>) -> Task {
    Task::new(move |io| async move {
        let response = io
            .wait(|py| {
                let args = options.bind(py).copy()?;
                args.set_item("timeout", timeout)?;
                py.import("upstream")?
                    .call_method("request", (&conn, "POST", url), Some(&args))
            })
            .await;
        Python::attach(|py| {
            let app = py.import("speech")?;
            let upstream = app.getattr("upstream")?;
            let reply = match response {
                Err(e)
                    if e.is_instance(py, &upstream.getattr("UpstreamRefused")?)
                        || e.is_instance(py, &app.getattr("httpx")?.getattr("HTTPError")?) =>
                {
                    return Err(PyErr::from_value(speech_post_failure(
                        conn.bind(py),
                        e.value(py),
                    )?));
                }
                result => result?,
            };
            let errors = (
                app.getattr("Busy")?,
                app.getattr("BadRequest")?,
                app.getattr("SpeechError")?,
            );
            speech_gateway_reply(reply.bind(py), conn.bind(py), &upstream, errors)
                .map(Bound::unbind)
        })
    })
}

#[pyfunction]
fn dubbing_cut_sample(source: Value, sample: Value, span: Value, start: f64) -> Task {
    Task::new(move |io| async move {
        let result = async {
            let actual = io
                .wait(|py| {
                    py.import("audio")?.call_method(
                        "to_wav",
                        (source, &sample),
                        Some(&obj!(py, "max_sec"=>span, "start"=>start / 1000.)),
                    )
                })
                .await?;
            if Python::attach(|py| actual.extract::<f64>(py))? >= 4.5 {
                return io
                    .wait(|py| {
                        py.import("audio")?
                            .call_method1("file_io", (sample.getattr(py, "read_bytes")?,))
                    })
                    .await;
            }
            Ok(Python::attach(|py| py.None()))
        }
        .await;
        io.wait(|py| py.import("audio")?.call_method1("remove_temp", (sample,)))
            .await?;
        Python::attach(|py| match result {
            Err(e) if e.is_instance(py, &py.import("audio")?.getattr("AudioError")?) => {
                Ok(py.None())
            }
            other => other,
        })
    })
}

#[pyfunction]
fn dubbing_voice_track(source: Value, duration: Value, target: Value) -> Task {
    Task::new(move |io| async move {
        let result = async {
            io.wait(|py| {
                py.import("audio")?.call_method1(
                    "_operate",
                    ("vot_voice", PyList::new(py, [source])?, &target),
                )
            })
            .await?;
            io.wait(|py| {
                let audible = py.import("video_dub")?.getattr("audible")?;
                py.import("audio")?
                    .call_method1("file_io", (audible, target, duration))
            })
            .await
        }
        .await;
        Python::attach(|py| match result {
            Err(e)
                if e.is_instance_of::<PyOSError>(py)
                    || e.is_instance_of::<PyEOFError>(py)
                    || e.is_instance(py, &py.import("audio")?.getattr("AudioError")?)
                    || e.is_instance(py, &py.import("wave")?.getattr("Error")?) =>
            {
                false.into_py_any(py)
            }
            other => other,
        })
    })
}

#[pyfunction]
fn voice_read_reference(uid: i64, id: Value) -> Task {
    Task::new(move |io| async move {
        let row = Python::attach(|py| {
            py.import("voices")?
                .call_method1("_row", (uid, id))
                .map(Bound::unbind)
        })?;
        let bytes = io
            .wait(|py| {
                let path = py
                    .import("media")?
                    .call_method1("path", (uid, row.bind(py).get_item("media_id")?))?;
                py.import("asyncio")?
                    .call_method1("to_thread", (path.getattr("read_bytes")?,))
            })
            .await;
        Python::attach(|py| match bytes {
            Err(e) if e.is_instance_of::<PyFileNotFoundError>(py) => {
                let gone = py.import("media")?.getattr("GONE")?;
                Err(PyErr::from_value(
                    py.import("voices")?
                        .call_method1("HTTPException", (404, gone))?,
                ))
            }
            result => (result?, row.bind(py).get_item("ref_text")?).into_py_any(py),
        })
    })
}

#[pyfunction]
fn voice_prepare_draft(uid: i64, request: Value) -> Task {
    Task::new(move |io| async move {
        let form = io
            .wait(|py| py.import("voices")?.call_method1("_form", (request,)))
            .await?;
        let sample = io
            .wait(|py| {
                let (fields, data, mime): (Value, Value, Value) = form.extract(py)?;
                py.import("voices")?
                    .call_method1("_sample", (uid, fields, data, mime))
            })
            .await?;
        let result = io
            .wait(|py| {
                let (data, duration): (Value, Value) = sample.extract(py)?;
                py.import("voices")?
                    .call_method1("_draft_of", (uid, data, duration))
            })
            .await;
        Python::attach(|py| match result {
            Err(e) if e.is_instance(py, &py.import("media")?.getattr("StorageError")?) => {
                let details = obj!(py, "code"=>"storage", "message"=>e.value(py).str()?);
                Err(PyErr::from_value(
                    py.import("voices")?
                        .call_method1("HTTPException", (503, details))?,
                ))
            }
            value => Ok(obj!(py, "upload"=>value?).into_any().unbind()),
        })
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(sample_voice_request, m)?)?;
    m.add_function(wrap_pyfunction!(sample_face_request_job, m)?)?;
    m.add_function(wrap_pyfunction!(speech_send_request, m)?)?;
    m.add_function(wrap_pyfunction!(dubbing_cut_sample, m)?)?;
    m.add_function(wrap_pyfunction!(dubbing_voice_track, m)?)?;
    m.add_function(wrap_pyfunction!(voice_read_reference, m)?)?;
    m.add_function(wrap_pyfunction!(voice_prepare_draft, m)?)
}
