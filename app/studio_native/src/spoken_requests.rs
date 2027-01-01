//! Голосовой ввод, озвучка одной фразы, проба и черновики образцов.
//! У пробы получение образца предшествует бюджету синтеза. У разговора
//! и чтение образца, и синтез выполняются в рамках одного срока.
use super::{prefix, processing_uploads::discard};
use crate::{
    async_task::{Io, Task, Value},
    audio_lifecycle::speech_preview_failure,
    audio_wire::{audio_input_error, dictation_error},
    dubbing_requests::{dictation_input, dictation_source},
    narration_operations::{speech_begin_read, speech_begin_saying, voice_probe_request},
    voice_changes::voice_purge,
    voice_samples::voice_asr_error,
};
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::PyTimeoutError;
use pyo3::prelude::*;
use pyo3::types::PyDict;

async fn limited(io: &Io, module: &str, limit: &str, operation: Task) -> PyResult<Value> {
    io.wait(|py| {
        let app = py.import(module)?;
        let run = py
            .import("studio_native")?
            .call_method1("execute", (Py::new(py, operation)?,))?;
        app.getattr("asyncio")?
            .call_method1("wait_for", (run, app.getattr(limit)?))
    })
    .await
}

async fn recording_form(io: &Io, request: &Value, maximum: u64, slack: u64) -> PyResult<Value> {
    let raw = io
        .wait(|py| {
            py.import("forms")?
                .call_method1("read_body", (request, maximum + slack))
        })
        .await?;
    io.wait(|py| {
        let mime = request
            .bind(py)
            .getattr("headers")?
            .call_method1("get", ("content-type", ""))?;
        py.import("asyncio")?.call_method(
            "to_thread",
            (py.import("forms")?.getattr("audio_form")?, raw, mime),
            Some(&obj!(py,"max_bytes"=>maximum)),
        )
    })
    .await
}

#[pyfunction]
fn speech_receive_form(request: Value, maximum: u64, slack: u64) -> Task {
    Task::new(move |io| async move { receive(&io, &request, maximum, slack).await })
}

async fn receive(io: &Io, request: &Value, maximum: u64, slack: u64) -> PyResult<Value> {
    let form = recording_form(io, request, maximum, slack).await;
    Python::attach(|py| match form {
        Err(e) if e.is_instance(py, &py.import("image_upload")?.getattr("UploadError")?) => {
            Err(PyErr::from_value(py.import("fastapi")?.call_method1(
                "HTTPException",
                audio_input_error(e.value(py))?,
            )?))
        }
        result => result,
    })
}

#[pyfunction]
fn voice_form_upload(request: Value) -> Task {
    Task::new(move |io| async move {
        let maximum = Python::attach(|py| py.import("voices")?.getattr("AUDIO_MAX")?.extract())?;
        let form = receive(&io, &request, maximum, 64 << 10).await?;
        Python::attach(|py| {
            let form = form.bind(py);
            (form.get_item(0)?, form.get_item(1)?, form.get_item(2)?).into_py_any(py)
        })
    })
}

#[pyfunction]
fn speech_dictation_form(request: Value) -> Task {
    Task::new(move |io| async move {
        let (limit, slack) = Python::attach(|py| -> PyResult<_> {
            let app = py.import("dictation")?;
            Ok((
                app.getattr("MAX_AUDIO")?.extract()?,
                app.getattr("FORM_SLACK")?.extract()?,
            ))
        })?;
        let form = receive(&io, &request, limit, slack).await?;
        io.wait(|py| {
            let user = request
                .bind(py)
                .getattr("state")?
                .getattr("user")?
                .getattr("id")?
                .extract()?;
            let task = Py::new(py, dictation_submit(user, form))?;
            py.import("studio_native")?.call_method1("execute", (task,))
        })
        .await
    })
}

#[pyfunction]
fn dictation_submit(uid: i64, form: Value) -> Task {
    Task::new(move |io| async move {
        let text = io
            .wait(|py| {
                let app = py.import("dictation")?;
                let form = form.bind(py);
                let (language, dialog, chat) = dictation_input(
                    form.get_item(0)?.cast()?,
                    &py.import("speech")?.getattr("LANGUAGES")?,
                    &app.getattr("HTTPException")?,
                )?;
                let options = obj!(py,"dialog"=>dialog,"chat_id"=>chat);
                app.call_method(
                    "recognize",
                    (
                        uid,
                        form.get_item(1)?,
                        form.get_item(2)?,
                        form.get_item(3)?,
                        language,
                    ),
                    Some(&options),
                )
            })
            .await?;
        Python::attach(|py| Ok(obj!(py,"text"=>text).into_any().unbind()))
    })
}

#[pyfunction]
fn dictation_run(
    uid: i64,
    audio: (Value, Value, Value),
    language: Value,
    dialog: Value,
    chat: Value,
) -> Task {
    Task::new(move |io| async move {
        let (data, mime, name) = audio;
        let (conn, model) = Python::attach(|py| {
            let app = py.import("dictation")?;
            dictation_source(
                uid,
                dialog.bind(py),
                chat.bind(py),
                &app.getattr("sections")?.getattr("resolve")?,
                &app.getattr("cleaner_route")?
                    .getattr("refuse_dialog_speech")?,
            )
            .map(|(conn, model)| (conn.unbind(), model.unbind()))
        })?;
        let answer = io
            .wait(|py| {
                let app = py.import("dictation")?;
                let operation =
                    app.call_method1("_recognize", (conn, model, data, mime, name, language))?;
                app.getattr("asyncio")?
                    .call_method1("wait_for", (operation, app.getattr("BUDGET_SEC")?))
            })
            .await;
        Python::attach(|py| {
            let app = py.import("dictation")?;
            let log = app.getattr("log")?;
            let e = match answer {
                Ok(text) => {
                    log.call_method1("info", ("пользователь %d: голосовой ввод", uid))?;
                    return Ok(text);
                }
                Err(e) => e,
            };
            let budget = app.getattr("BUDGET_SEC")?;
            let speech = py.import("speech")?;
            let kind = if e.is_instance_of::<PyTimeoutError>(py) {
                log.call_method1(
                    "info",
                    (
                        "пользователь %d: голосовой ввод — дольше %d с",
                        uid,
                        &budget,
                    ),
                )?;
                "timeout"
            } else if e.is_instance(py, &app.getattr("CardBusy")?) {
                log.call_method1(
                    "info",
                    (
                        "пользователь %d: голосовой ввод — карта занята дольше %d с",
                        uid,
                        &budget,
                    ),
                )?;
                "card"
            } else if e.is_instance(py, &speech.getattr("Busy")?) {
                log.call_method1(
                    "info",
                    ("пользователь %d: голосовой ввод — модель занята", uid),
                )?;
                "busy"
            } else if e.is_instance(py, &speech.getattr("SpeechError")?) {
                log.call_method1(
                    "info",
                    ("пользователь %d: голосовой ввод — отказ службы", uid),
                )?;
                let detail = obj!(py,"code"=>"speech","message"=>e.value(py).str()?);
                return Err(PyErr::from_value(
                    app.call_method1("HTTPException", (502, detail))?,
                ));
            } else {
                return Err(e);
            };
            Err(PyErr::from_value(app.call_method1(
                "HTTPException",
                dictation_error(kind, &budget)?,
            )?))
        })
    })
}

#[pyfunction]
fn voice_transcribe_draft(uid: i64, request: Value) -> Task {
    let run = move |io: Io| async move {
        let capture = Task::new(move |io| async move {
            let form = io
                .wait(|py| py.import("voices")?.call_method1("_form", (request,)))
                .await?;
            let sample = io
                .wait(|py| {
                    let form = form.bind(py);
                    py.import("voices")?.call_method1(
                        "_sample",
                        (uid, form.get_item(0)?, form.get_item(1)?, form.get_item(2)?),
                    )
                })
                .await?;
            let text = io
                .wait(|py| {
                    py.import("dictation")?.call_method1(
                        "recognize",
                        (uid, sample.bind(py).get_item(0)?, "audio/wav", "sample.wav"),
                    )
                })
                .await?;
            Python::attach(|py| (text, sample).into_py_any(py))
        });
        let result = limited(&io, "voices", "TRANSCRIBE_BUDGET_SEC", capture).await?;
        let (text, sample): (Value, Value) = Python::attach(|py| result.extract(py))?;
        Python::attach(|py| -> PyResult<()> {
            let app = py.import("voices")?;
            if let Some(message) =
                voice_asr_error(text.bind(py), app.getattr("TEXT_MAX")?.extract()?)?
            {
                return Err(PyErr::from_value(
                    app.call_method1("_bad", ("text", message))?,
                ));
            }
            Ok(())
        })?;
        let upload = io
            .wait(|py| {
                let app = py.import("voices")?;
                let sample = sample.bind(py);
                let draft =
                    app.call_method1("_draft_of", (uid, sample.get_item(0)?, sample.get_item(1)?))?;
                app.getattr("asyncio")?
                    .call_method1("wait_for", (draft, app.getattr("DRAFT_SAVE_SEC")?))
            })
            .await;
        Python::attach(|py| {
            let upload = match upload {
                Err(e)
                    if e.is_instance_of::<PyTimeoutError>(py)
                        || e.is_instance(py, &py.import("media")?.getattr("StorageError")?) =>
                {
                    py.None()
                }
                other => other?,
            };
            Ok(obj!(py,"text"=>text,"upload"=>upload).into_any().unbind())
        })
    };
    crate::processing_api::request(run, |py, error| {
        if error.is_instance_of::<PyTimeoutError>(py) {
            return crate::translation_intake::fail(
                &py.import("voices")?.getattr("HTTPException")?,
                504,
                "timeout",
                "не успел распознать образец — попробуйте ещё раз или введите текст вручную",
            );
        }
        Err(error)
    })
}

#[pyfunction]
fn voice_delete_files(uid: i64, id: Value, sample: bool) -> Task {
    Task::new(move |io| async move {
        let files = Python::attach(|py| {
            let db = py.import("state")?.getattr("DB")?;
            voice_purge(&db, uid.into_pyobject(py)?.as_any(), id.bind(py), sample)
                .map(|files| files.map(|set| set.iter().map(Bound::unbind).collect::<Vec<_>>()))
        })?;
        if let Some(files) = files {
            for mid in files {
                if !Python::attach(|py| {
                    py.import("media")?
                        .call_method1("referenced", (uid, &mid))?
                        .is_truthy()
                })? {
                    discard(&io, uid, &mid).await?;
                }
            }
            Python::attach(|py| {
                let message = if sample {
                    "пользователь %d: образец голоса %s удалён"
                } else {
                    "пользователь %d: голос %s удалён"
                };
                py.import("voices")?
                    .getattr("log")?
                    .call_method1("info", (message, uid, prefix(id.bind(py))?))
                    .map(drop)
            })?;
        }
        Ok(Python::attach(|py| py.None()))
    })
}

async fn speech_text(
    io: &Io,
    uid: i64,
    body: &Value,
    request: &Value,
    read: bool,
) -> PyResult<Value> {
    let plain = io
        .wait(|py| {
            if read {
                py.import("operations")?.call_method1("check", (uid,))?;
            }
            py.import("asyncio")?.call_method1(
                "to_thread",
                (
                    py.import("exports")?.getattr("md_plain")?,
                    body.getattr(py, "text")?,
                ),
            )
        })
        .await?;
    Python::attach(|py| {
        let app = py.import("speeches")?;
        let limit = app.getattr(if read { "LONG_MAX" } else { "SAY_MAX" })?;
        let text = app.call_method1("_text_of", (plain, limit))?;
        app.getattr("auth")?.call_method1("recheck", (request,))?;
        if read {
            py.import("operations")?.call_method1("check", (uid,))?;
        }
        Ok(text.unbind())
    })
}

#[pyfunction]
fn speech_read_request(uid: i64, request: Value, body: Value) -> Task {
    Task::new(move |io| async move {
        let text = speech_text(&io, uid, &body, &request, true).await?;
        Python::attach(|py| {
            let app = py.import("speeches")?;
            let origin = body.bind(py).getattr("origin")?;
            let restriction = app.call_method1("read_restriction", (uid, &origin))?;
            let id = speech_begin_read(
                uid,
                text.bind(py),
                &restriction,
                (
                    app.getattr("_default_source")?,
                    app.getattr("cleaner_route")?.getattr("is_external")?,
                    app.getattr("_read_voice")?,
                ),
                (app.getattr("_room")?, app.getattr("_enqueue")?),
                &app.getattr("HTTPException")?,
            )?;
            app.getattr("log")?.call_method1(
                "info",
                (
                    "озвучка %s: «Прочитать» из %s",
                    prefix(&id)?,
                    origin.getattr("kind")?,
                ),
            )?;
            Ok(obj!(py,"chat_id"=>id).into_any().unbind())
        })
    })
}

struct Preview {
    uid: i64,
    conn: Value,
    model: Value,
    text: Value,
    voice: Value,
    probe: bool,
}

impl Preview {
    async fn sound(self, io: Io) -> PyResult<Value> {
        let local = Python::attach(|py| self.conn.bind(py).getattr("kind")?.eq("srvllm"))?;
        if !self.probe && !local {
            return io
                .wait(|py| {
                    py.import("speech")?
                        .call_method1("say", (self.conn, self.model, self.text, self.voice))
                })
                .await;
        }
        let reference = if self.probe {
            self.voice
        } else {
            io.wait(|py| {
                py.import("voices")?
                    .call_method1("reference", (self.uid, self.voice))
            })
            .await?
        };
        if Python::attach(|py| {
            py.import("model_options")?
                .call_method1("get", (&self.conn, "speech", &self.model))?
                .call_method1("get", ("release_photo",))?
                .is_truthy()
        })? {
            io.wait(|py| {
                py.import("speech")?
                    .call_method1("free_card", (&self.conn,))
            })
            .await?;
        }
        io.wait(|py| {
            let speech = py.import("speech")?;
            if self.probe {
                speech.call_method1("say", (self.conn, self.model, self.text, reference))
            } else {
                let language = py
                    .import("speeches")?
                    .call_method1("_read_language", (&self.conn, &self.text))?;
                speech.call_method1(
                    "say",
                    (self.conn, self.model, self.text, reference, language),
                )
            }
        })
        .await
    }

    async fn run(mut self, io: &Io) -> PyResult<Value> {
        let uid = self.uid;
        let probe = self.probe;
        let (module, budget, pending) = if probe {
            ("voices", "PROBE_BUDGET_SEC", "PROBING")
        } else {
            ("speeches", "SAY_BUDGET_SEC", "SAYING")
        };
        let result = async {
            if probe {
                self.voice = io
                    .wait(|py| {
                        py.import("voices")?
                            .call_method1("reference", (uid, &self.voice))
                    })
                    .await?;
            }
            limited(io, module, budget, Task::new(move |io| self.sound(io))).await
        }
        .await;
        Python::attach(|py| {
            py.import(module)?
                .getattr(pending)?
                .call_method1("discard", (uid,))?;
            match result {
                Err(e)
                    if e.is_instance_of::<PyTimeoutError>(py)
                        || e.is_instance(py, &py.import("speech")?.getattr("Busy")?)
                        || e.is_instance(py, &py.import("speech")?.getattr("SpeechError")?) =>
                {
                    speech_preview_failure(uid, e.value(py), probe)?;
                    Err(e)
                }
                result => result,
            }
        })
    }
}

#[pyfunction]
fn speech_preview_request(uid: i64, request: Value, body: Value) -> Task {
    Task::new(move |io| async move {
        let text = speech_text(&io, uid, &body, &request, false).await?;
        let preview = Python::attach(|py| -> PyResult<_> {
            let app = py.import("speeches")?;
            let (conn, model, voice) = speech_begin_saying(
                uid,
                body.bind(py),
                &app.getattr("SAYING")?,
                (
                    app.getattr("_default_source")?,
                    app.getattr("_unprotected_dialog")?,
                    app.getattr("_read_voice")?,
                ),
                &app.getattr("protected_policy")?,
                &app.getattr("cleaner_route")?,
                &app.getattr("HTTPException")?,
            )?;
            Ok(Preview {
                uid,
                conn: conn.unbind(),
                model: model.unbind(),
                text,
                voice: voice.unbind(),
                probe: false,
            })
        })?;
        preview.run(&io).await
    })
}

#[pyfunction]
fn voice_preview_request(uid: i64, id: Value, body: Value) -> Task {
    Task::new(move |io| async move {
        let preview = Python::attach(|py| -> PyResult<_> {
            let app = py.import("voices")?;
            let pending = app.getattr("PROBING")?;
            let (conn, model, text) = voice_probe_request(
                uid,
                body.bind(py),
                app.getattr("PROBE_MAX")?.extract()?,
                &app.getattr("_probe_model")?,
                &pending,
                &app.getattr("_bad")?,
                &app.getattr("HTTPException")?,
            )?;
            pending.call_method1("add", (uid,))?;
            Ok(Preview {
                uid,
                conn: conn.unbind(),
                model: model.unbind(),
                text: text.into_py_any(py)?,
                voice: id.clone_ref(py),
                probe: true,
            })
        })?;
        let reply = preview.run(&io).await?;
        Python::attach(|py| {
            py.import("voices")?.getattr("log")?.call_method1(
                "info",
                (
                    "пользователь %d: проба голоса %s",
                    uid,
                    prefix(id.bind(py))?,
                ),
            )?;
            Ok(reply)
        })
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(speech_dictation_form, m)?)?;
    m.add_function(wrap_pyfunction!(voice_form_upload, m)?)?;
    m.add_function(wrap_pyfunction!(speech_receive_form, m)?)?;
    m.add_function(wrap_pyfunction!(dictation_submit, m)?)?;
    m.add_function(wrap_pyfunction!(dictation_run, m)?)?;
    m.add_function(wrap_pyfunction!(voice_transcribe_draft, m)?)?;
    m.add_function(wrap_pyfunction!(voice_delete_files, m)?)?;
    m.add_function(wrap_pyfunction!(speech_read_request, m)?)?;
    m.add_function(wrap_pyfunction!(speech_preview_request, m)?)?;
    m.add_function(wrap_pyfunction!(voice_preview_request, m)?)
}
