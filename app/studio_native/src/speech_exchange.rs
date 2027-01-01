//! Вызовы ASR и TTS. Допустим один повтор несовместимого формата ASR.
//! Повторы диктовки заново освобождают карту и укладываются в один бюджет.
use super::network_error;
use crate::{
    async_task::{Task, Value},
    audio_transport::{asr_request, asr_result, tts_request},
    dubbing_requests::{
        dictation_deadline, speech_limit_lookup, speech_limit_result, speech_sound,
    },
    speech_records::speech_release_models,
};
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyString};

#[pyfunction]
fn dictation_recognize(
    conn: Value,
    model: Value,
    audio: (Value, Value, Value),
    language: Value,
) -> Task {
    Task::new(move |io| async move {
        let (data, mime, name) = audio;
        let deadline = Python::attach(|py| {
            dictation_deadline(
                conn.bind(py),
                model.bind(py),
                &py.import("model_options")?.getattr("get")?,
                &py.import("clock")?.getattr("NOW")?,
                py.import("dictation")?.getattr("BUDGET_SEC")?.extract()?,
            )
        })?;
        loop {
            if deadline.is_some() {
                io.wait(|py| py.import("speech")?.call_method1("free_card", (&conn,)))
                    .await?;
            }
            let result = io
                .wait(|py| {
                    py.import("speech")?
                        .call_method1("dictate", (&conn, &model, &data, &mime, &name, &language))
                })
                .await;
            let (Some(until), Err(e)) = (deadline, &result) else {
                return result;
            };
            let busy = Python::attach(|py| -> PyResult<_> {
                Ok(e.is_instance(py, &py.import("speech")?.getattr("Busy")?))
            })?;
            if !busy {
                return result;
            }
            io.wait(|py| {
                let app = py.import("dictation")?;
                let clock = py.import("clock")?;
                let pause = app.getattr("RETRY_SEC")?;
                if clock.call_method0("NOW")?.add(&pause)?.ge(until)? {
                    return Err(PyErr::from_value(app.call_method0("CardBusy")?));
                }
                clock.call_method1("SLEEP", (pause,))
            })
            .await?;
        }
    })
}

#[pyfunction]
fn speech_get_limits(conn: Value, model: Value) -> Task {
    Task::new(move |io| async move {
        let (key, cached, fallback) = Python::attach(|py| {
            let app = py.import("speech")?;
            speech_limit_lookup(
                conn.bind(py),
                model.bind(py),
                &py.import("model_options")?.getattr("get")?,
                app.getattr("LIMITS")?.cast()?,
                (
                    py.import("clock")?.getattr("NOW")?,
                    app.getattr("LIMITS_TTL_SEC")?.extract()?,
                ),
                &app.getattr("Limits")?,
                &py.import("transcripts")?.getattr("DURATION_MAX")?,
            )
            .map(|(key, cached, fallback)| {
                (
                    key.map_or_else(|| py.None(), Bound::unbind),
                    cached.map(Bound::unbind),
                    fallback.unbind(),
                )
            })
        })?;
        if let Some(value) = cached {
            return Ok(value);
        }
        let response = io
            .wait(|py| {
                let url = format!("{}/speech/limits", conn.bind(py).getattr("base_url")?);
                py.import("upstream")?.call_method(
                    "request",
                    (&conn, "GET", url),
                    Some(&obj!(py,"timeout"=>py.import("speech")?.getattr("LIMITS_TIMEOUT_SEC")?)),
                )
            })
            .await;
        Python::attach(|py| {
            let reply = match response {
                Err(e) if network_error(py, &e)? => return Ok(fallback),
                reply => reply?,
            };
            let app = py.import("speech")?;
            speech_limit_result(
                app.getattr("LIMITS")?.cast()?,
                key.bind(py),
                reply.bind(py),
                &py.import("upstream")?.getattr("json_body")?,
                app.getattr("LIMITS_MIN_SEC")?.extract()?,
                (app.getattr("Limits")?, fallback.into_bound(py)),
                &py.import("clock")?.getattr("NOW")?,
            )
            .map(Bound::unbind)
        })
    })
}

fn request_error(py: Python<'_>, e: PyErr) -> PyErr {
    if !e.is_instance_of::<PyValueError>(py) {
        return e;
    }
    match py
        .import("speech")
        .and_then(|app| app.call_method1("SpeechError", (e.value(py).str()?,)))
    {
        Ok(error) => PyErr::from_value(error),
        Err(error) => error,
    }
}

#[pyfunction]
fn speech_recognize(
    conn: Value,
    model: String,
    data: Value,
    language: Option<String>,
    dictation: bool,
) -> Task {
    Task::new(move |io| async move {
        let (path, url, timeout, fields, retry) = Python::attach(|py| {
            let app = py.import("speech")?;
            let section = if dictation { "dictation" } else { "transcribe" };
            let option = py
                .import("model_options")?
                .call_method1("get", (&conn, section, &model))?;
            let (path, url, timeout, fields, retry) = asr_request(
                conn.bind(py),
                &model,
                &option,
                language.as_deref(),
                dictation,
                app.getattr("ASR_QUERY")?.cast()?,
                data.bind(py),
                (
                    app.getattr("ASR_TIMEOUT_SEC")?,
                    app.getattr("LITE_TIMEOUT_SEC")?,
                    app.getattr("EXTERNAL_TIMEOUT_SEC")?,
                ),
            )
            .map_err(|e| request_error(py, e))?;
            Ok::<_, PyErr>((
                path,
                url,
                timeout.unbind(),
                fields.unbind(),
                retry.map(Bound::unbind),
            ))
        })?;
        let result = io
            .wait(|py| {
                py.import("speech")?.call_method(
                    "_post",
                    (&conn, &url, &timeout),
                    Some(fields.bind(py)),
                )
            })
            .await;
        let reply = match (result, retry) {
            (Err(e), Some(other))
                if Python::attach(|py| -> PyResult<_> {
                    Ok(e.is_instance(py, &py.import("speech")?.getattr("BadRequest")?))
                })? =>
            {
                io.wait(|py| {
                    py.import("speech")?.call_method(
                        "_post",
                        (conn, url, timeout),
                        Some(other.bind(py)),
                    )
                })
                .await?
            }
            (result, _) => result?,
        };
        Python::attach(|py| {
            let body = py.import("upstream")?.call_method1("json_body", (reply,))?;
            asr_result(
                body.cast()?,
                path,
                dictation,
                &py.import("speech")?.getattr("Segment")?,
            )
            .map(Bound::unbind)
        })
    })
}

#[pyfunction]
fn speech_say(conn: Value, model: String, text: Value, voice: Value, language: Value) -> Task {
    Task::new(move |io| async move {
        let (url, timeout, fields, mime) = Python::attach(|py| -> PyResult<_> {
            let app = py.import("speech")?;
            let option = py
                .import("model_options")?
                .call_method1("get", (&conn, "speech", &model))?;
            let language = app
                .getattr("TTS_LANGUAGES")?
                .call_method1("get", (language, app.getattr("TTS_LANGUAGE")?))?;
            let (url, timeout, fields, mime) = tts_request(
                conn.bind(py),
                &model,
                option.cast()?,
                text.bind(py),
                voice.bind(py),
                language.extract()?,
                (
                    app.getattr("TTS_TIMEOUT_SEC")?,
                    app.getattr("EXTERNAL_TIMEOUT_SEC")?,
                ),
            )
            .map_err(|e| request_error(py, e))?;
            Ok((url, timeout.unbind(), fields.unbind(), mime))
        })?;
        let reply = io
            .wait(|py| {
                py.import("speech")?.call_method(
                    "_post",
                    (conn, url, timeout),
                    Some(fields.bind(py)),
                )
            })
            .await?;
        Python::attach(|py| {
            speech_sound(
                reply.bind(py),
                PyString::new(py, mime).as_any(),
                &py.import("speech")?.getattr("SpeechError")?,
            )?
            .into_py_any(py)
        })
    })
}

#[pyfunction]
fn speech_free_card(conn: Value) -> Task {
    Task::new(move |io| async move {
        if Python::attach(|py| conn.bind(py).getattr("kind")?.eq("srvllm"))? {
            let released = io
                .wait(|py| py.import("images")?.call_method1("free_models", (&conn,)))
                .await?;
            if Python::attach(|py| released.is_truthy(py))? {
                let models = Python::attach(|py| {
                    let options = py
                        .import("model_options")?
                        .call_method1("for_section", (&conn, "photo"))?;
                    speech_release_models(options.cast()?)
                        .map(|models| models.into_iter().map(Bound::unbind).collect::<Vec<_>>())
                })?;
                for model in models {
                    if let Err(e) = io
                        .wait(|py| {
                            py.import("images")?
                                .call_method1("release_description", (&conn, model))
                        })
                        .await
                    {
                        if !Python::attach(|py| network_error(py, &e))? {
                            return Err(e);
                        }
                    }
                }
            }
        }
        Ok(Python::attach(|py| py.None()))
    })
}

#[pyfunction]
fn speech_transcribe_input(
    conn: Value,
    model: Value,
    audio: Value,
    mime: Value,
    language: Value,
) -> Task {
    Task::new(move |io| async move {
        let data = io
            .wait(|py| {
                py.import("speech")?
                    .call_method1("read_recording", (audio,))
            })
            .await?;
        io.wait(|py| {
            let options = obj!(py, "dictation"=>false);
            py.import("speech")?.call_method(
                "_recognize",
                (conn, model, data, mime, "audio.mp3", language),
                Some(&options),
            )
        })
        .await
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(speech_transcribe_input, m)?)?;
    m.add_function(wrap_pyfunction!(dictation_recognize, m)?)?;
    m.add_function(wrap_pyfunction!(speech_get_limits, m)?)?;
    m.add_function(wrap_pyfunction!(speech_recognize, m)?)?;
    m.add_function(wrap_pyfunction!(speech_say, m)?)?;
    m.add_function(wrap_pyfunction!(speech_free_card, m)?)
}
