//! Изготовление и публикация звука. Подготовка команд общая для отдельного
//! воркера и локального запуска. Уборка временных файлов работает при отмене.
use super::prefix;
use crate::{
    async_task::{Io, Task, Value},
    audio_pipeline::{audio_command, dub_captions},
    dubbing_requests::{DubbingWork, dubbing_cues, synthesize_cues, translate_cues},
    narration_operations::{speech_begin_export, speech_begin_join, speech_export_check},
    speech_history::speech_download_headers,
};
use pyo3::exceptions::{PyOSError, PyTimeoutError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};

#[pyfunction]
fn audio_run_command(argv: Vec<String>) -> Task {
    Task::new(move |io| async move {
        let spawned = io
            .wait(|py| {
                let app = py.import("audio")?;
                let pipe = app.getattr("PIPE")?;
                let flags = obj!(py,
                    "stdin" => app.getattr("DEVNULL")?, "stdout" => &pipe,
                    "stderr" => pipe, "env" => app.call_method0("_env")?,
                );
                app.getattr("asyncio")?.call_method(
                    "create_subprocess_exec",
                    PyTuple::new(py, &argv)?,
                    Some(&flags),
                )
            })
            .await;
        let proc = Python::attach(|py| match spawned {
            Err(e) if e.is_instance_of::<PyOSError>(py) => {
                let app = py.import("audio")?;
                app.getattr("log")?
                    .call_method1("warning", ("звук: %s не запустился", &argv[0]))?;
                Err(PyErr::from_value(app.call_method1(
                    "AudioError",
                    ("обработка звука недоступна",),
                )?))
            }
            result => result,
        })?;
        let completed = io
            .wait(|py| {
                let app = py.import("audio")?;
                app.call_method1("communicate", (&proc, app.getattr("TIMEOUT_SEC")?))
            })
            .await;
        Python::attach(|py| {
            let app = py.import("audio")?;
            let result = match completed {
                Err(e) if e.is_instance_of::<PyTimeoutError>(py) => {
                    app.getattr("log")?.call_method1(
                        "warning",
                        (
                            "звук: %s дольше %d с",
                            &argv[0],
                            app.getattr("TIMEOUT_SEC")?,
                        ),
                    )?;
                    return Err(PyErr::from_value(app.call_method1(
                        "AudioError",
                        ("запись обрабатывается слишком долго",),
                    )?));
                }
                result => result?,
            };
            let code = proc.bind(py).getattr("returncode")?;
            if !code.eq(0)? {
                app.getattr("log")?
                    .call_method1("warning", ("звук: %s — код %d", &argv[0], code))?;
                return Err(PyErr::from_value(app.call_method0("AudioError")?));
            }
            result.bind(py).get_item(0).map(Bound::unbind)
        })
    })
}

#[pyfunction]
fn audio_convert(
    operation: String,
    sources: Value,
    destination: Value,
    timing: (Option<f64>, Option<f64>),
    speed: Value,
    options: Py<PyDict>,
    runner: Value,
) -> Task {
    Task::new(move |io| async move {
        let (argv, text, listing) = Python::attach(|py| {
            let app = py.import("audio")?;
            let plan = audio_command(
                app.getattr("FFMPEG")?.extract()?,
                &operation,
                sources.bind(py),
                destination.bind(py),
                timing,
                speed.bind(py),
                options.bind(py),
                app.getattr("EXPORTS")?.cast()?,
            );
            match plan {
                Err(e)
                    if operation == "dub"
                        && e.is_instance_of::<PyValueError>(py)
                        && e.value(py).str()?.as_any().eq("caption")? =>
                {
                    Err(PyErr::from_value(app.call_method0("AudioError")?))
                }
                result => result.map(|(args, text, list)| (args, text, list.map(Bound::unbind))),
            }
        })?;
        let result = async {
            if let Some(path) = &listing {
                io.wait(|py| {
                    py.import("audio")?
                        .call_method1("file_io", (path.getattr(py, "write_text")?, text, "utf-8"))
                })
                .await?;
            }
            io.wait(|py| runner.bind(py).call1((argv,))).await
        }
        .await;
        if let Some(path) = listing {
            io.wait(|py| py.import("audio")?.call_method1("remove_temp", (path,)))
                .await?;
        }
        result
    })
}

struct Dubbing {
    job: Value,
    source: Value,
    duration: f64,
    work: Py<DubbingWork>,
}

impl Dubbing {
    async fn assemble(
        &self,
        io: &Io,
        compressed: Value,
        segments: Value,
        delta: Value,
    ) -> PyResult<()> {
        let (original, job) = Python::attach(|py| -> PyResult<_> {
            let cues = dubbing_cues(
                segments.bind(py),
                self.duration,
                py.import("video_dub")?.getattr("MAX_CUES")?.extract()?,
                &py.import("audio")?.getattr("AudioError")?,
            )?;
            self.work.try_borrow(py)?.stage(py, "перевожу реплики")?;
            Ok((PyList::new(py, cues)?.unbind(), self.job.clone_ref(py)))
        })?;
        let translated = translate_cues(
            io.clone(),
            job,
            Python::attach(|py| original.clone_ref(py).into_any()),
            delta,
        )
        .await?;
        let (vot, requested) = Python::attach(|py| -> PyResult<_> {
            let track = self.work.try_borrow(py)?.temporary(py, ".wav")?;
            let requested = self
                .job
                .bind(py)
                .getattr("dubbing")?
                .get_item("mode")?
                .eq("vot")?;
            Ok((track.unbind(), requested))
        })?;
        let verified = if requested {
            let checked = io
                .wait(|py| {
                    py.import("video_dub")?
                        .call_method1("vot_track", (&self.source, self.duration, &vot))
                })
                .await?;
            Python::attach(|py| checked.is_truthy(py))?
        } else {
            false
        };
        let (sounds, times): (Value, Value) = if verified {
            Python::attach(|py| -> PyResult<_> {
                Ok((PyList::new(py, [vot])?.into_any().unbind(), py.None()))
            })?
        } else {
            let (work, source, lines) = Python::attach(|py| -> PyResult<_> {
                Ok((
                    self.work.clone_ref(py),
                    original.clone_ref(py),
                    translated.extract(py)?,
                ))
            })?;
            let result = synthesize_cues(io.clone(), work, compressed, source, lines).await?;
            Python::attach(|py| result.extract(py))?
        };
        let (subtitles, marked, downloads) = Python::attach(|py| -> PyResult<_> {
            let work = self.work.try_borrow(py)?;
            work.stage(py, "собираю видео")?;
            let subtitles = work.temporary(py, ".srt")?;
            let (marked, downloads) =
                dub_captions(py, translated.extract(py)?, original.extract(py)?)?;
            let downloads: Vec<(String, Value)> = downloads.extract()?;
            Ok((subtitles.unbind(), marked, downloads))
        })?;
        io.wait(|py| {
            py.import("audio")?.call_method1(
                "file_io",
                (subtitles.getattr(py, "write_text")?, marked, "utf-8"),
            )
        })
        .await?;
        let (output, inputs, options) = Python::attach(|py| {
            self.work
                .try_borrow(py)?
                .output(
                    self.source.bind(py),
                    subtitles.bind(py),
                    sounds.bind(py),
                    self.duration,
                    verified,
                    times.bind(py),
                )
                .map(|(output, inputs, options)| {
                    (output.unbind(), inputs.unbind(), options.unbind())
                })
        })?;
        io.wait(|py| {
            py.import("audio")?.call_method(
                "_operate",
                ("dub", inputs, &output),
                Some(options.bind(py).cast()?),
            )
        })
        .await?;
        let uid = Python::attach(|py| self.job.getattr(py, "user_id"))?;
        let video = io
            .wait(|py| {
                py.import("media")?.call_method1(
                    "save_temporary",
                    (&uid, output, "video/mp4", "voiceover.mp4", 1_u64 << 30),
                )
            })
            .await?;
        let append = |id: Value| {
            Python::attach(|py| {
                self.job
                    .getattr(py, "files")?
                    .call_method1(py, "append", (id,))
                    .map(drop)
            })
        };
        append(video)?;
        for (name, data) in downloads {
            let mid = io
                .wait(|py| {
                    py.import("media")?
                        .call_method1("save_async", (&uid, data, "text/plain", name))
                })
                .await?;
            append(mid)?;
        }
        Ok(())
    }
}

#[pyfunction]
fn dubbing_create(
    job: Value,
    source: Value,
    compressed: Value,
    segments: Value,
    duration: f64,
    store: Value,
    delta: Value,
) -> Task {
    Task::new(move |io| async move {
        let work =
            Python::attach(|py| Py::new(py, DubbingWork::new(py, job.clone_ref(py), store)))?;
        let session = Dubbing {
            job,
            source,
            duration,
            work,
        };
        let result = session.assemble(&io, compressed, segments, delta).await;
        io.wait(|py| {
            let paths = session
                .work
                .try_borrow(py)?
                .paths
                .bind(py)
                .extract::<Vec<Value>>()?;
            py.import("audio")?
                .call_method1("remove_temp", PyTuple::new(py, paths)?)
        })
        .await?;
        Python::attach(|py| match result {
            Err(e)
                if e.is_instance_of::<PyOSError>(py)
                    || e.is_instance_of::<PyValueError>(py)
                    || e.is_instance(
                        py,
                        &py.import("translate_text")?.getattr("TranslateError")?,
                    ) =>
            {
                Err(PyErr::from_value(py.import("audio")?.call_method1(
                    "AudioError",
                    ("Не удалось собрать видео с озвучкой",),
                )?))
            }
            Err(e) => Err(e),
            Ok(()) => Ok(py.None()),
        })
    })
}

// Если выгрузка прервана до создания TempFileResponse, временный файл
// удаляется здесь. После передачи ответу за него отвечает сам ответ.
async fn end_export(
    io: &Io,
    uid: i64,
    file: Option<Value>,
    result: PyResult<Value>,
) -> PyResult<Value> {
    let cleaned = if let (Err(_), Some(file)) = (&result, file) {
        io.wait(|py| py.import("audio")?.call_method1("remove_temp", (file,)))
            .await
            .map(drop)
    } else {
        Ok(())
    };
    Python::attach(|py| {
        let app = py.import("speeches")?;
        app.getattr("GLUING")?.call_method1("discard", (uid,))?;
        cleaned?;
        match result {
            Err(e) if e.is_instance(py, &py.import("audio")?.getattr("AudioError")?) => {
                let detail = obj!(py,"code"=>"audio","message"=>e.value(py).str()?);
                Err(PyErr::from_value(
                    app.call_method1("HTTPException", (502, detail))?,
                ))
            }
            other => other,
        }
    })
}

#[pyfunction]
fn speech_join_chat(uid: i64, cid: Value) -> Task {
    Task::new(move |io| async move {
        let (rows, ready) = Python::attach(|py| -> PyResult<_> {
            let app = py.import("speeches")?;
            let rows = app.call_method1("_chat_rows", (uid, &cid))?;
            let ready = speech_begin_join(
                uid,
                &rows,
                &app.getattr("GLUING")?,
                &app.getattr("HTTPException")?,
            )?;
            Ok((rows.unbind(), ready.unbind()))
        })?;
        let mut file = None;
        let result = async {
            let (parts, out) = Python::attach(|py| -> PyResult<_> {
                let media = py.import("media")?;
                let parts = PyList::empty(py);
                for mid in ready.bind(py).iter() {
                    parts.append(media.call_method1("path", (uid, mid))?)?;
                }
                let out = py.import("audio")?.call_method1("temp", (".mp3",))?;
                Ok((parts.unbind(), out.unbind()))
            })?;
            file = Some(Python::attach(|py| out.clone_ref(py)));
            io.wait(|py| py.import("audio")?.call_method1("join_mp3", (parts, &out)))
                .await?;
            Python::attach(|py| {
                let app = py.import("speeches")?;
                let code = prefix(cid.bind(py))?;
                app.getattr("log")?.call_method1(
                    "info",
                    ("чат озвучки %s: один mp3 из %d", code, ready.bind(py).len()),
                )?;
                let first = rows.bind(py).get_item(0)?.get_item("text")?;
                let name = app.call_method1("_file_name", (first,))?;
                let disposition = py.import("media")?.call_method1("disposition", (name,))?;
                let headers =
                    obj!(py, "Content-Disposition" => disposition, "Cache-Control" => "no-store");
                let options = obj!(py, "media_type" => "audio/mpeg", "headers" => headers);
                app.call_method("TempFileResponse", (out,), Some(&options))
                    .map(Bound::unbind)
            })
        }
        .await;
        end_export(&io, uid, file, result).await
    })
}

#[pyfunction]
fn speech_convert_file(uid: i64, sid: Value, body: Value, request: Value) -> Task {
    Task::new(move |io| async move {
        let (mid, source, destination, format) = Python::attach(|py| -> PyResult<_> {
            let app = py.import("speeches")?;
            let row = app.call_method1("_row", (uid, &sid))?;
            let format = body.bind(py).getattr("format")?.extract::<String>()?;
            let (mid, source, destination) = speech_begin_export(
                uid,
                &row,
                &format,
                &app.getattr("GLUING")?,
                (
                    py.import("protected_policy")?
                        .getattr("media_is_protected")?,
                    py.import("media")?.getattr("path")?,
                    py.import("audio")?.getattr("temp")?,
                ),
                &app.getattr("HTTPException")?,
            )?;
            Ok((mid.unbind(), source.unbind(), destination.unbind(), format))
        })?;
        let result = async {
            io.wait(|py| {
                py.import("audio")?.call_method(
                    "_operate",
                    (
                        format!("speech-{format}"),
                        PyList::new(py, [source])?,
                        &destination,
                    ),
                    Some(&obj!(py,"speed"=>body.getattr(py,"speed")?)),
                )
            })
            .await?;
            Python::attach(|py| {
                let app = py.import("speeches")?;
                py.import("auth")?.call_method1("recheck", (request,))?;
                let row = app.call_method1("_row", (uid, sid))?;
                speech_export_check(
                    uid,
                    &row,
                    mid.bind(py),
                    &py.import("protected_policy")?
                        .getattr("media_is_protected")?,
                    &app.getattr("HTTPException")?,
                )?;
                let headers = speech_download_headers(
                    py,
                    body.bind(py).getattr("filename")?.extract()?,
                    app.getattr("NAME_CHARS")?.extract()?,
                    &format,
                )?;
                let mime = py
                    .import("audio")?
                    .getattr("EXPORTS")?
                    .get_item(&format)?
                    .get_item(1)?;
                app.call_method(
                    "TempFileResponse",
                    (&destination,),
                    Some(&obj!(py,"media_type"=>mime,"headers"=>headers)),
                )
                .map(Bound::unbind)
            })
        }
        .await;
        end_export(&io, uid, Some(destination), result).await
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(audio_run_command, m)?)?;
    m.add_function(wrap_pyfunction!(audio_convert, m)?)?;
    m.add_function(wrap_pyfunction!(dubbing_create, m)?)?;
    m.add_function(wrap_pyfunction!(speech_join_chat, m)?)?;
    m.add_function(wrap_pyfunction!(speech_convert_file, m)?)
}
