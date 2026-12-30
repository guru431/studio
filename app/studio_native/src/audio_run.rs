//! Очереди речи. Запросы к моделям возобновляются на том же цикле событий.
//! Временные файлы и запись в очередь очистки остаются у вызывающего контекста.
use crate::{
    async_task::{Io, Task, Value},
    audio_dispatch::transcript_prepare,
    audio_execution::transcript_file_records,
    audio_jobs::recording_parts,
    audio_lifecycle::{audio_retry_card, recording_length, recording_measured},
    audio_parts::{SpeechParts, speech_join_parts},
    audio_wire::asr_release,
    narration_operations::speech_allocate_part,
    recording_operations::recording_source,
    recording_report::RecordingBatch,
    speech_history::transcript_payload,
};
use pyo3::IntoPyObjectExt;
use pyo3::prelude::*;
use pyo3::types::PyList;

enum Request<'a> {
    Recognize(&'a Value),
    Say(&'a str, &'a Value, &'a str),
}

async fn free_card(io: &Io, job: &Value, recording: bool) -> PyResult<()> {
    let release = Python::attach(|py| {
        let options = py.import("model_options")?;
        let job = job.bind(py);
        if recording {
            asr_release(
                &job.getattr("conn")?,
                &job.getattr("model")?,
                &options.getattr("get")?,
                false,
            )
        } else {
            job.call_method1("release_photo", (options,))?.is_truthy()
        }
    })?;
    if release {
        io.wait(|py| {
            py.import("speech")?
                .call_method1("free_card", (job.bind(py).getattr("conn")?,))
        })
        .await?;
    }
    Ok(())
}

async fn send(io: &Io, job: &Value, request: Request<'_>) -> PyResult<Value> {
    let (module, label) = match request {
        Request::Recognize(_) => ("transcripts", None),
        Request::Say(_, _, label) => ("speeches", Some(label)),
    };
    let store = || {
        Python::attach(|py| {
            py.import(module)?
                .call_method1("_store", (job, label.unwrap_or("распознаю")))
                .map(|_| ())
        })
    };
    let recording = label.is_none();
    if recording {
        store()?;
    }
    let mut since = None;
    loop {
        // Перед каждой попыткой ASR по возможности снимаем аренду закончившейся генерации фото.
        if recording {
            free_card(io, job, true).await?;
        }
        let answer = io
            .wait(|py| {
                let service = py.import("speech")?;
                let job = job.bind(py);
                let conn = job.getattr("conn")?;
                let model = job.getattr("model")?;
                let language = job.getattr("language")?;
                match request {
                    Request::Recognize(path) => service
                        .call_method1("transcribe", (conn, model, path, "audio/mpeg", language)),
                    Request::Say(text, voice, _) => {
                        service.call_method1("say", (conn, model, text, voice, language))
                    }
                }
            })
            .await;
        match answer {
            Err(e)
                if Python::attach(|py| -> PyResult<bool> {
                    Ok(e.is_instance(py, &py.import("speech")?.getattr("Busy")?))
                })? => {}
            result => return result,
        }
        since = Some(Python::attach(|py| {
            audio_retry_card(job.bind(py), recording, since, label)
        })?);
        io.wait(|py| {
            py.import("clock")?
                .call_method1("SLEEP", (py.import(module)?.getattr("RETRY_SEC")?,))
        })
        .await?;
        if !recording {
            free_card(io, job, false).await?;
        }
        store()?;
    }
}

async fn reference(io: &Io, job: &Value) -> PyResult<Value> {
    let voice = io
        .wait(|py| {
            let job = job.bind(py);
            py.import("voices")?.call_method1(
                "reference",
                (job.getattr("user_id")?, job.getattr("voice")?),
            )
        })
        .await;
    let voice = Python::attach(|py| {
        let app = py.import("speeches")?;
        match voice {
            Err(e) if e.is_instance(py, &app.getattr("HTTPException")?) => Err(PyErr::from_value(
                app.call_method1("JobError", ("голос удалён",))?,
            )),
            result => result,
        }
    })?;
    free_card(io, job, false).await?;
    Ok(voice)
}

enum Speaker {
    Model(Value),
    Tool(Value),
}

#[pyfunction]
fn speech_synthesize(job: Value, stack: Value) -> Task {
    Task::new(move |io| async move {
        let mcp = Python::attach(|py| job.bind(py).getattr("mcp_source")?.is_truthy())?;
        let (pieces, speaker) = if mcp {
            let opened = io
                .wait(|py| {
                    py.import("speeches")?
                        .call_method1("_mcp_speaker", (&job, stack))
                })
                .await?;
            let (pieces, invoke): (Py<SpeechParts>, Value) =
                Python::attach(|py| opened.extract(py))?;
            (pieces, Speaker::Tool(invoke))
        } else {
            let parts = Python::attach(|py| SpeechParts::new(job.bind(py), py.None().bind(py)))?;
            let voice = if parts.local {
                reference(&io, &job).await?
            } else {
                Python::attach(|py| job.getattr(py, "voice"))?
            };
            (
                Python::attach(|py| Py::new(py, parts))?,
                Speaker::Model(voice),
            )
        };
        while let Some((text, label, n)) =
            Python::attach(|py| pieces.try_borrow_mut(py)?.next_piece(job.bind(py)))?
        {
            let result = match &speaker {
                Speaker::Model(voice) => {
                    send(&io, &job, Request::Say(&text, voice, &label)).await?
                }
                Speaker::Tool(invoke) => io.wait(|py| invoke.bind(py).call1((text, label))).await?,
            };
            io.wait(|py| {
                let audio = py.import("audio")?;
                let output = result.bind(py);
                let file = speech_allocate_part(
                    job.bind(py),
                    output.get_item(1)?.extract()?,
                    &audio.getattr("temp")?,
                )?;
                audio.call_method1(
                    "file_io",
                    (file.getattr("write_bytes")?, output.get_item(0)?),
                )
            })
            .await?;
            Python::attach(|py| job.bind(py).setattr("ready", n))?;
        }
        Ok(Python::attach(|py| py.None()))
    })
}

#[pyfunction]
fn speech_publish_audio(job: Value, execution: Value) -> Task {
    Task::new(move |io| async move {
        let (parts, output) = Python::attach(|py| {
            speech_join_parts(job.bind(py), &py.import("audio")?.getattr("temp")?)
                .map(|(parts, output)| (parts.unbind(), output.unbind()))
        })?;
        io.wait(|py| py.import("audio")?.call_method1("mp3_of", (parts, &output)))
            .await?;
        let duration = io
            .wait(|py| py.import("audio")?.call_method1("probe", (&output,)))
            .await?;
        let data = io
            .wait(|py| {
                py.import("audio")?
                    .call_method1("file_io", (output.getattr(py, "read_bytes")?,))
            })
            .await?;
        let id = io
            .wait(|py| {
                let job = job.bind(py);
                let code = job
                    .getattr("id")?
                    .extract::<&str>()?
                    .chars()
                    .take(8)
                    .collect::<String>();
                py.import("media")?.call_method1(
                    "save_async",
                    (
                        job.getattr("user_id")?,
                        data,
                        "audio/mpeg",
                        format!("speech-{code}.mp3"),
                    ),
                )
            })
            .await?;
        Python::attach(|py| execution.call_method1(py, "speech_saved", (id, duration)))
    })
}

#[pyfunction]
fn recording_probe_source(job: Value) -> Task {
    Task::new(move |io| async move {
        let source = Python::attach(|py| {
            let app = py.import("transcripts")?;
            recording_source(
                job.bind(py),
                &app.getattr("media")?.getattr("path")?,
                &app.getattr("HTTPException")?,
                &app.getattr("JobError")?,
            )
            .map(Bound::unbind)
        })?;
        let duration = io
            .wait(|py| py.import("audio")?.call_method1("probe", (&source,)))
            .await?;
        let video = Python::attach(|py| {
            recording_measured(
                &py.import("state")?.getattr("DB")?,
                job.bind(py),
                duration.bind(py),
            )
        })?;
        if video {
            io.wait(|py| {
                py.import("audio")?
                    .call_method1("_operate", ("video_check", PyList::new(py, [&source])?))
            })
            .await?;
        }
        Python::attach(|py| {
            recording_length(job.bind(py), duration.bind(py))?;
            (source, duration).into_py_any(py)
        })
    })
}

#[pyfunction]
fn recording_transcribe(
    job: Value,
    source: Value,
    duration: f64,
    step: f64,
    tmp: Value,
    whole: Value,
    recognize: Option<Value>,
) -> Task {
    Task::new(move |io| async move {
        let (compressed, single, action) = Python::attach(|py| {
            transcript_prepare(
                job.bind(py),
                duration,
                step,
                source.bind(py).clone(),
                tmp.bind(py).clone(),
                whole.into_bound(py),
            )
            .map(|(path, single, action)| (path.unbind(), single, action))
        })?;
        if let Some(action) = action {
            io.wait(|py| {
                let audio = py.import("audio")?;
                if action == "original_voice" {
                    audio.call_method1(
                        "_operate",
                        (action, PyList::new(py, [source])?, &compressed),
                    )
                } else {
                    audio.call_method1("compress", (source, &compressed))
                }
            })
            .await?;
        }
        let mut batch = Python::attach(|py| -> PyResult<_> {
            Ok(RecordingBatch::new(
                py,
                job.bind(py).getattr("minutes_kind")?.is_truthy()?,
            ))
        })?;
        // Равные части исключают короткий хвост. Для каждой части сдвигаем время
        // и начинаем нумерацию собеседников заново.
        let parts = if single {
            vec![(0., duration, String::new(), String::new())]
        } else {
            Python::attach(|py| {
                recording_parts(
                    duration,
                    step,
                    py.import("transcripts")?.getattr("MARKER")?.cast()?,
                )
            })?
        };
        for (start, length, label, marker) in parts {
            let path = if single {
                &compressed
            } else {
                io.wait(|py| {
                    job.bind(py).setattr("part", label)?;
                    py.import("transcripts")?
                        .call_method1("_store", (&job, "готовлю запись"))?;
                    py.import("audio")?
                        .call_method1("cut", (&compressed, start, length, &tmp))
                })
                .await?;
                &tmp
            };
            let segments = if let Some(invoke) = &recognize {
                io.wait(|py| invoke.bind(py).call1((path,))).await?
            } else {
                send(&io, &job, Request::Recognize(path)).await?
            };
            Python::attach(|py| batch.append(segments.bind(py), start, &marker))?;
        }
        Python::attach(|py| (compressed, Py::new(py, batch)?).into_py_any(py))
    })
}

#[pyfunction]
fn recording_publish(
    job: Value,
    source: Value,
    compressed: Value,
    duration: Value,
    recording: Py<RecordingBatch>,
    playback: Value,
) -> Task {
    Task::new(move |io| async move {
        let uid = Python::attach(|py| job.getattr(py, "user_id"))?;
        let raw = Python::attach(|py| recording.getattr(py, "raw"))?;
        if Python::attach(|py| job.bind(py).getattr("dubbing")?.is_truthy())? {
            io.wait(|py| {
                py.import("video_dub")?.call_method1(
                    "create",
                    (
                        &job,
                        source,
                        compressed,
                        &raw,
                        duration,
                        py.import("transcripts")?.getattr("_store")?,
                    ),
                )
            })
            .await?;
        }
        let (segments, speakers, text, draft) = Python::attach(|py| {
            recording
                .try_borrow(py)?
                .result(py)
                .map(|(segments, speakers, text, draft)| (segments.unbind(), speakers, text, draft))
        })?;
        drop(recording);
        if Python::attach(|py| job.bind(py).getattr("minutes_kind")?.is_truthy())? {
            let outputs = io
                .wait(|py| {
                    py.import("asyncio")?.call_method1(
                        "to_thread",
                        (
                            py.import("minutes")?.getattr("build")?,
                            draft,
                            job.getattr(py, "minutes_kind")?,
                        ),
                    )
                })
                .await?;
            let outputs: Vec<(String, Value)> = Python::attach(|py| outputs.extract(py))?;
            for (name, data) in outputs {
                let saved = io
                    .wait(|py| {
                        let mime = if name.ends_with(".md") {
                            "text/markdown".into_pyobject(py)?.into_any()
                        } else {
                            py.import("exports")?.getattr("TYPES")?.get_item("docx")?
                        };
                        py.import("media")?
                            .call_method1("save_async", (&uid, data, mime, name))
                    })
                    .await?;
                Python::attach(|py| {
                    job.getattr(py, "files")?
                        .call_method1(py, "append", (saved,))
                })?;
            }
        }
        let result = io
            .wait(|py| {
                let payload = transcript_payload(segments.bind(py).as_any(), raw.bind(py))?;
                py.import("media")?.call_method1(
                    "save_async",
                    (uid, payload, "application/json", "transcript.json"),
                )
            })
            .await?;
        Python::attach(|py| {
            transcript_file_records(
                &py.import("state")?.getattr("DB")?,
                job.bind(py),
                result.bind(py),
                playback.bind(py),
                speakers.into_pyobject(py)?.as_any(),
                text.into_pyobject(py)?.as_any(),
            )
            .map(Bound::unbind)
        })
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(speech_synthesize, m)?)?;
    m.add_function(wrap_pyfunction!(speech_publish_audio, m)?)?;
    m.add_function(wrap_pyfunction!(recording_probe_source, m)?)?;
    m.add_function(wrap_pyfunction!(recording_transcribe, m)?)?;
    m.add_function(wrap_pyfunction!(recording_publish, m)?)
}
