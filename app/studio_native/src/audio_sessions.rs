//! Выполнение и завершение заданий речи. Сначала публикуем результаты,
//! после очистки файлов ставим конечное состояние и освобождаем очередь.
use super::prefix;
use crate::{
    async_task::{Io, Task, Value},
    audio_parts::{SpeechParts, audio_complete_job},
    audio_run::{probe_source, publish_audio, publish_recording, recording_transcribe},
    narration::speech_options,
    recording_report::RecordingBatch,
    speech_runtime::AudioExecution,
    transcript_actions::TranscriptIndex,
    transcript_history::transcript_limits,
};
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::{PyFileNotFoundError, PyOSError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PySet, PyTuple};

#[pyclass(module = "studio_native._core")]
struct ToolSession {
    job: Value,
    session: Value,
    tool: Value,
    listed: Value,
    values: Py<PyDict>,
}

impl ToolSession {
    async fn transcribe(&self, io: Io, path: Value) -> PyResult<Value> {
        let data = io
            .wait(|py| {
                py.import("transcripts")?
                    .call_method1("_store", (&self.job, "распознаю"))?;
                py.import("speech")?.call_method1("read_recording", (path,))
            })
            .await?;
        let result = io
            .wait(|py| {
                let job = self.job.bind(py);
                py.import("mcp_sections")?.call_method1(
                    "run_media",
                    (
                        job.getattr("user_id")?,
                        "transcribe",
                        job.getattr("mcp_source")?,
                        &self.session,
                        &self.tool,
                        &self.listed,
                        data,
                        "audio/mpeg",
                        "audio.mp3",
                        &self.values,
                    ),
                )
            })
            .await?;
        let segments = io
            .wait(|py| {
                py.import("mcp_sections")?
                    .call_method1("transcript_segments", (&self.session, &result))
            })
            .await?;
        let files = Python::attach(|py| {
            py.import("mcp_sections")?
                .call_method1("transcript_files", (&self.session, result))?
                .call_method0("__aiter__")
                .map(Bound::unbind)
        })?;
        while let Some(file) = io.next(&files).await? {
            Python::attach(|py| {
                self.job
                    .getattr(py, "files")?
                    .call_method1(py, "append", (file,))
            })?;
        }
        Ok(segments)
    }

    async fn say(&self, io: Io, piece: Value) -> PyResult<Value> {
        let result = io
            .wait(|py| {
                let job = self.job.bind(py);
                let section = py.import("mcp_sections")?;
                let values = self.values.bind(py).copy()?;
                values.set_item("text", piece)?;
                let args = section.call_method1(
                    "media_arguments",
                    ("speech", &self.tool, values, PySet::empty(py)?),
                )?;
                section.call_method1(
                    "media_result",
                    (
                        job.getattr("user_id")?,
                        "speech",
                        job.getattr("mcp_source")?,
                        &self.session,
                        &self.tool,
                        &self.listed,
                        args,
                    ),
                )
            })
            .await?;
        io.wait(|py| {
            py.import("mcp_sections")?
                .call_method1("speech_audio", (&self.session, result))
        })
        .await
    }
}

// Жизненным циклом сеанса владеет media_tool. Объект не ставит вызовы в
// отдельную задачу и не удерживает PyRef во время работы обработчика.
#[pymethods]
impl ToolSession {
    #[pyo3(signature=(value,label=None))]
    fn __call__<'py>(
        &self,
        py: Python<'py>,
        value: Value,
        label: Option<Value>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let service = Self {
            job: self.job.clone_ref(py),
            session: self.session.clone_ref(py),
            tool: self.tool.clone_ref(py),
            listed: self.listed.clone_ref(py),
            values: self.values.clone_ref(py),
        };
        let operation = Task::new(move |io| async move {
            if label.is_some() {
                service.say(io, value).await
            } else {
                service.transcribe(io, value).await
            }
        });
        py.import("studio_native")?
            .call_method1("execute", (Py::new(py, operation)?,))
    }
}

#[pyfunction]
fn recording_tool_session(
    py: Python<'_>,
    job: Value,
    toolkit: (Value, Value, Value),
) -> PyResult<(Value, Py<ToolSession>)> {
    let (session, tool, listed) = toolkit;
    let source = job.bind(py).getattr("mcp_source")?;
    let options = py
        .import("mcp_sections")?
        .call_method1("asr_model_options", (&tool, source.get_item("arguments")?))?;
    let (step, values) = transcript_limits(
        &tool.bind(py).get_item("limits")?.get_item("max_seconds")?,
        options.cast()?,
        py.import("speech")?.getattr("LIMITS_MIN_SEC")?.extract()?,
        &job.bind(py).getattr("language")?,
    )?;
    let adapter = ToolSession {
        job,
        session,
        tool,
        listed,
        values: values.unbind(),
    };
    Ok((step.unbind(), Py::new(py, adapter)?))
}

#[pyfunction]
fn recording_from_tool(
    py: Python<'_>,
    toolkit: (Value, Value, Value),
    job: Value,
    source: Value,
    duration: f64,
    tmp: Value,
    whole: Value,
) -> PyResult<Task> {
    let (step, recognize) = recording_tool_session(py, job.clone_ref(py), toolkit)?;
    Ok(recording_transcribe(
        job,
        source,
        duration,
        step.extract(py)?,
        tmp,
        whole,
        Some(recognize.into_any()),
    ))
}

#[pyfunction]
fn recording_recognize(job: Value, source: Value, duration: f64, tmp: Value, whole: Value) -> Task {
    Task::new(move |io| async move {
        let mcp = Python::attach(|py| job.getattr(py, "mcp_source"))?;
        if !Python::attach(|py| mcp.is_none(py)) {
            return io
                .wait(|py| {
                    let context = py.import("mcp_sections")?.call_method1(
                        "media_tool",
                        (job.getattr(py, "user_id")?, "transcribe", mcp),
                    )?;
                    let native = py.import("studio_native")?;
                    let callback = native.getattr("core")?.getattr("recording_from_tool")?;
                    native.call_method1(
                        "within",
                        (context, callback, job, source, duration, tmp, whole),
                    )
                })
                .await;
        }
        let limits = io
            .wait(|py| {
                let conn = job.getattr(py, "conn")?;
                if conn.is_none(py) {
                    return Err(PyErr::from_value(py.import("transcripts")?.call_method1(
                        "JobError",
                        ("подключение раздела удалено из профиля",),
                    )?));
                }
                py.import("speech")?
                    .call_method1("limits", (conn, job.getattr(py, "model")?))
            })
            .await?;
        io.wait(|py| {
            let step = limits.bind(py).getattr("max_seconds")?.extract()?;
            let plan = recording_transcribe(job, source, duration, step, tmp, whole, None);
            py.import("studio_native")?
                .call_method1("execute", (Py::new(py, plan)?,))
        })
        .await
    })
}

#[pyfunction]
fn speech_open_session(job: Value, stack: Value) -> Task {
    Task::new(move |io| async move {
        let opened = io
            .wait(|py| {
                let job = job.bind(py);
                let context = py.import("mcp_sections")?.call_method1(
                    "media_tool",
                    (
                        job.getattr("user_id")?,
                        "speech",
                        job.getattr("mcp_source")?,
                    ),
                )?;
                stack
                    .bind(py)
                    .call_method1("enter_async_context", (context,))
            })
            .await?;
        let (session, tool, listed): (Value, Value, Value) =
            Python::attach(|py| opened.extract(py))?;
        let (values, voice) = Python::attach(|py| -> PyResult<_> {
            let job = job.bind(py);
            let source = job.getattr("mcp_source")?;
            let values =
                speech_options(&source, &job.getattr("language")?, &job.getattr("voice")?)?;
            let voice = source.call_method1("get", ("voice_id",))?;
            Ok((values.unbind(), voice.is_truthy()?.then(|| voice.unbind())))
        })?;
        if let Some(voice) = voice {
            io.wait(|py| session.bind(py).call_method0("ensure"))
                .await?;
            let extra = io
                .wait(|py| {
                    py.import("mcp_sections")?.call_method1(
                        "voice_arguments",
                        (&session, "speech", &tool, voice, PyDict::new(py), &values),
                    )
                })
                .await?;
            Python::attach(|py| values.call_method1(py, "update", (extra,)))?;
        }
        Python::attach(|py| {
            let parts = SpeechParts::new(job.bind(py), tool.bind(py))?;
            let adapter = ToolSession {
                job,
                session,
                tool,
                listed,
                values,
            };
            (Py::new(py, parts)?, Py::new(py, adapter)?).into_py_any(py)
        })
    })
}

struct Recording {
    tmp: Value,
    whole: Value,
    copy: Value,
}

impl Recording {
    fn new(py: Python<'_>) -> PyResult<Self> {
        let audio = py.import("audio")?;
        Ok(Self {
            tmp: audio.call_method1("temp", (".mp3",))?.unbind(),
            whole: audio.call_method1("temp", (".mp3",))?.unbind(),
            copy: py.None(),
        })
    }

    async fn run(&mut self, io: &Io, job: &Value, execution: &Py<AudioExecution>) -> PyResult<()> {
        let probe = probe_source(io.clone(), Python::attach(|py| job.clone_ref(py))).await?;
        let (source, duration): (Value, Value) = Python::attach(|py| probe.extract(py))?;
        let result = io
            .wait(|py| {
                py.import("transcripts")?.call_method1(
                    "_recognizer",
                    (job, &source, &duration, &self.tmp, &self.whole),
                )
            })
            .await?;
        let (compressed, batch): (Value, Py<RecordingBatch>) =
            Python::attach(|py| result.extract(py))?;
        let name = Python::attach(|py| {
            job.call_method1(py, "playback_name", (batch.getattr(py, "raw")?,))
        })?;
        if Python::attach(|py| name.is_truthy(py))? {
            self.copy = io
                .wait(|py| {
                    py.import("media")?.call_method1(
                        "save_temporary",
                        (
                            job.getattr(py, "user_id")?,
                            &compressed,
                            "audio/mpeg",
                            name,
                            py.import("transcripts")?.getattr("UPLOAD_MAX")?,
                        ),
                    )
                })
                .await?;
        }
        let (job, playback) = Python::attach(|py| (job.clone_ref(py), self.copy.clone_ref(py)));
        let outcome = publish_recording(
            io.clone(),
            job,
            source,
            compressed,
            duration,
            batch,
            playback,
        )
        .await?;
        Python::attach(|py| -> PyResult<()> {
            execution.try_borrow_mut(py)?.outcome = outcome;
            Ok(())
        })
    }

    async fn cleanup(&self, io: &Io, job: &Value, execution: &Py<AudioExecution>) -> PyResult<()> {
        io.wait(|py| {
            py.import("audio")?
                .call_method1("remove_temp", (&self.tmp, &self.whole))
        })
        .await?;
        let files: Vec<Value> = Python::attach(|py| {
            execution
                .try_borrow(py)?
                .discard(self.copy.bind(py))?
                .extract()
        })?;
        for file in files {
            io.wait(|py| {
                py.import("media")?
                    .call_method1("delete_async", (job.getattr(py, "user_id")?, file))
            })
            .await?;
        }
        Ok(())
    }
}

async fn synthesize(io: &Io, job: &Value, execution: &Py<AudioExecution>) -> PyResult<()> {
    io.wait(|py| py.import("speeches")?.call_method1("_synthesize", (job,)))
        .await?;
    let (job, execution) =
        Python::attach(|py| (job.clone_ref(py), execution.clone_ref(py).into_any()));
    publish_audio(io.clone(), job, execution).await?;
    Ok(())
}

#[pyfunction]
fn audio_run_item(job: Value, recording: bool) -> Task {
    Task::new(move |io| async move {
        let (execution, mut files) = Python::attach(|py| -> PyResult<_> {
            let files = recording.then(|| Recording::new(py)).transpose()?;
            Ok((Py::new(py, AudioExecution::new(job.bind(py))?)?, files))
        })?;
        let section = if recording { "transcripts" } else { "speeches" };
        let result = async {
            if let Some(files) = &mut files {
                files.run(&io, &job, &execution).await?
            } else {
                synthesize(&io, &job, &execution).await?
            }
            Python::attach(|py| {
                let message = if recording {
                    "расшифровка %s: готова"
                } else {
                    "озвучка %s: готова"
                };
                py.import(section)?
                    .getattr("log")?
                    .call_method1("info", (message, prefix(&job.bind(py).getattr("id")?)?))
                    .map(|_| ())
            })
        }
        .await;
        let result = Python::attach(|py| -> PyResult<()> {
            let none = py.None();
            let error = result
                .as_ref()
                .err()
                .map(|e| e.value(py).as_any())
                .unwrap_or_else(|| none.bind(py));
            if execution
                .try_borrow_mut(py)?
                .__exit__(none.bind(py), error, none.bind(py))?
            {
                Ok(())
            } else {
                result
            }
        });
        let cleanup = if let Some(files) = files {
            files.cleanup(&io, &job, &execution).await
        } else {
            io.wait(|py| {
                let files = job.bind(py).getattr("files")?.extract::<Vec<Value>>()?;
                py.import("audio")?
                    .call_method1("remove_temp", PyTuple::new(py, files)?)
            })
            .await
            .map(drop)
        };
        // Даже повторная отмена при уборке должна освободить JOBS и записать итог.
        let dropped = Python::attach(|py| {
            let outcome = execution.try_borrow(py)?.outcome.bind(py).extract()?;
            audio_complete_job(job.bind(py), outcome, recording).map(Bound::unbind)
        })?;
        if !recording {
            io.wait(|py| {
                py.import("speeches")?
                    .call_method1("_drop", (job.getattr(py, "user_id")?, dropped))
            })
            .await?;
        }
        if let Err(e) = cleanup {
            if !Python::attach(|py| -> PyResult<_> {
                Ok(e.is_instance(py, &py.import("asyncio")?.getattr("CancelledError")?))
            })? {
                return Err(e);
            }
        }
        result?;
        Ok(Python::attach(|py| py.None()))
    })
}

#[pyfunction]
fn transcript_rebuild_index() -> Task {
    Task::new(move |io| async move {
        let mut index = TranscriptIndex::default();
        loop {
            let item = async {
                let path = Python::attach(|py| {
                    index
                        .next_file(&py.import("state")?.getattr("DB")?)
                        .map(|path| path.map(Bound::unbind))
                })?;
                let Some(path) = path else { return Ok(None) };
                io.wait(|py| {
                    let read = py
                        .import("transcripts")?
                        .getattr("core")?
                        .getattr("TranscriptIndex")?
                        .getattr("read")?;
                    py.import("asyncio")?
                        .call_method1("to_thread", (read, path))
                })
                .await
                .map(Some)
            }
            .await;
            let data = match item {
                Ok(Some(data)) => data,
                Ok(None) => break,
                Err(e) if missing_recording(&e)? => continue,
                Err(e) if Python::attach(|py| e.is_instance_of::<PyOSError>(py)) => {
                    Python::attach(|py| {
                        let warning = "расшифровки: текст для поиска — хранилище недоступно, дальше при следующем старте";
                        py.import("transcripts")?
                            .getattr("log")?
                            .call_method1("warning", (warning,))
                            .map(drop)
                    })?;
                    break;
                }
                Err(e) => return Err(e),
            };
            Python::attach(|py| index.save(&py.import("state")?.getattr("DB")?, data.bind(py)))?;
        }
        Python::attach(|py| {
            if index.filled > 0 {
                py.import("transcripts")?
                    .getattr("log")?
                    .call_method1("info", ("расшифровки: текст для поиска — %d", index.filled))?;
            }
            index.filled.into_py_any(py)
        })
    })
}

fn missing_recording(e: &PyErr) -> PyResult<bool> {
    Python::attach(|py| {
        Ok(e.is_instance_of::<PyFileNotFoundError>(py)
            || e.is_instance_of::<PyValueError>(py)
            || e.is_instance(py, &py.import("transcripts")?.getattr("HTTPException")?))
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(audio_run_item, m)?)?;
    m.add_function(wrap_pyfunction!(recording_tool_session, m)?)?;
    m.add_function(wrap_pyfunction!(recording_from_tool, m)?)?;
    m.add_function(wrap_pyfunction!(recording_recognize, m)?)?;
    m.add_function(wrap_pyfunction!(speech_open_session, m)?)?;
    m.add_function(wrap_pyfunction!(transcript_rebuild_index, m)?)
}
