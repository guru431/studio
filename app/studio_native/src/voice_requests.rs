//! Образцы голоса. Одинаковая подготовка WAV перед распознаванием и записью.
//! При замене образца права и состояние записи повторно сверяются внутри транзакции.
use super::{
    prefix,
    processing_uploads::{discard, save},
};
use crate::{
    async_task::{Io, Task, Value},
    audio_execution::voice_add_record,
    narration_operations::voice_previous_sample,
    voice_changes::{voice_input, voice_receive_sample, voice_sample_input},
};
use pyo3::IntoPyObjectExt;
use pyo3::prelude::*;
use pyo3::types::PyDict;

async fn prepare(io: &Io, fields: &Value, data: Value, mime: &Value) -> PyResult<Value> {
    let (start, length, source, destination) = Python::attach(|py| {
        voice_sample_input(fields.bind(py), mime.bind(py))
            .map(|(start, length, src, dst)| (start, length, src.unbind(), dst.unbind()))
    })?;
    let result = async {
        io.wait(|py| {
            py.import("audio")?
                .call_method1("file_io", (source.getattr(py, "write_bytes")?, data))
        })
        .await?;
        let duration = io
            .wait(|py| {
                let app = py.import("voices")?;
                let work = py.import("audio")?.call_method(
                    "to_wav",
                    (&source, &destination),
                    Some(&obj!(py,"max_sec"=>length,"start"=>start)),
                )?;
                app.getattr("asyncio")?
                    .call_method1("wait_for", (work, app.getattr("BUDGET_SEC")?))
            })
            .await?;
        let wave = io
            .wait(|py| {
                let app = py.import("voices")?;
                if duration.bind(py).lt(app.getattr("SAMPLE_MIN")?)? {
                    return Err(PyErr::from_value(
                        app.call_method1("_bad", ("short", "образец — 5–60 секунд речи"))?,
                    ));
                }
                py.import("audio")?
                    .call_method1("file_io", (destination.getattr(py, "read_bytes")?,))
            })
            .await?;
        Python::attach(|py| (wave, duration).into_py_any(py))
    }
    .await;
    io.wait(|py| {
        py.import("audio")?
            .call_method1("remove_temp", (source, destination))
    })
    .await?;
    result
}

#[pyfunction]
fn voice_prepare_wave(fields: Value, data: Value, mime: Value) -> Task {
    Task::new(move |io| async move { prepare(&io, &fields, data, &mime).await })
}

#[pyfunction]
fn voice_prepare_request(uid: i64, fields: Value, data: Value, mime: Value) -> Task {
    crate::processing_api::request(
        move |io| async move { prepare(&io, &fields, data, &mime).await },
        move |py, e| {
            let app = py.import("voices")?;
            if e.is_instance(py, &app.getattr("audio")?.getattr("AudioError")?) {
                return Err(PyErr::from_value(
                    app.call_method1("_bad", ("audio", e.value(py).str()?))?,
                ));
            }
            if e.is_instance_of::<pyo3::exceptions::PyTimeoutError>(py) {
                app.getattr("log")?.call_method1(
                    "info",
                    (
                        "пользователь %d: образец голоса — дольше %d с",
                        uid,
                        app.getattr("BUDGET_SEC")?,
                    ),
                )?;
                return crate::translation_intake::fail(
                    &app.getattr("HTTPException")?,
                    504,
                    "timeout",
                    "образец обрабатывается слишком долго — попробуйте ещё раз",
                );
            }
            Err(e)
        },
    )
}

#[pyfunction]
fn voice_save_upload(uid: i64, request: Value, voice: Option<Value>, sample: Value) -> Task {
    Task::new(move |io| async move {
        let previous = Python::attach(|py| {
            let Some(id) = &voice else {
                return Ok(py.None());
            };
            let app = py.import("voices")?;
            voice_previous_sample(
                uid,
                id.bind(py),
                sample.bind(py),
                (app.getattr("_row")?, app.getattr("_sample_row")?),
                app.getattr("SAMPLES_MAX")?.extract()?,
                &app.getattr("_bad")?,
            )
            .map(Bound::unbind)
        })?;
        let form = io
            .wait(|py| py.import("voices")?.call_method1("_form", (request,)))
            .await?;
        let (fields, data, mime): (Value, Value, Value) = Python::attach(|py| form.extract(py))?;
        let (text, title) = Python::attach(|py| {
            voice_input(fields.bind(py), voice.is_none())
                .map(|(text, title)| (text, title.map(Bound::unbind)))
        })?;
        let prepared = io
            .wait(|py| {
                py.import("voices")?
                    .call_method1("_sample", (uid, fields, data, mime))
            })
            .await?;
        let (wav, duration): (Value, Value) = Python::attach(|py| prepared.extract(py))?;
        let (id, filename) = Python::attach(|py| -> PyResult<_> {
            let app = py.import("voices")?;
            let operations = app.getattr("operations")?;
            if let Some(id) = voice {
                operations.call_method1("check", (uid,))?;
                app.call_method1("_row", (uid, &id))?;
                Ok((id, "voice-sample.wav".to_owned()))
            } else {
                let id = app.getattr("uuid")?.call_method0("uuid4")?.getattr("hex")?;
                operations.call_method1("check", (uid,))?;
                let filename = format!("voice-{}.wav", prefix(&id)?);
                Ok((id.unbind(), filename))
            }
        })?;
        let (mime, filename) = Python::attach(|py| -> PyResult<_> {
            Ok(("audio/wav".into_py_any(py)?, filename.into_py_any(py)?))
        })?;
        let mid = save(&io, uid, wav, mime, filename).await?;
        let new_voice = title.is_some();
        let result = Python::attach(|py| {
            let db = py.import("state")?.getattr("DB")?;
            let app = py.import("voices")?;
            let text = text.into_pyobject(py)?.into_any();
            if let Some(title) = title {
                voice_add_record(
                    &db,
                    uid,
                    id.bind(py),
                    (title.into_bound(py), text),
                    (mid.bind(py).clone(), duration.into_bound(py)),
                    &py.import("clock")?.call_method0("NOW")?,
                    (app.getattr("_row")?, app.getattr("_out")?),
                )
                .map(Bound::unbind)
            } else {
                voice_receive_sample(
                    &db,
                    uid,
                    id.bind(py),
                    (
                        sample.into_bound(py),
                        mid.bind(py).clone(),
                        text,
                        duration.into_bound(py),
                    ),
                    previous.bind(py),
                )
                .map(|reply| reply.into_any().unbind())
            }
        });
        if !new_voice && result.is_err() {
            discard(&io, uid, &mid).await?;
        }
        let result = result?;
        Python::attach(|py| {
            let label = if new_voice {
                "пользователь %d: голос %s добавлен"
            } else {
                "пользователь %d: образец голоса %s сохранён"
            };
            py.import("voices")?
                .getattr("log")?
                .call_method1("info", (label, uid, prefix(id.bind(py))?))?;
            Ok(result)
        })
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(voice_prepare_wave, m)?)?;
    m.add_function(wrap_pyfunction!(voice_prepare_request, m)?)?;
    m.add_function(wrap_pyfunction!(voice_save_upload, m)?)
}
