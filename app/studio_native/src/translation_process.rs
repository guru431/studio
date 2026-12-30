//! Асинхронный цикл перевода. Разрешение контекста Cleaner задаётся на запись.
//! При обрезке отдельного фрагмента допускается одно разбиение.
use crate::{
    async_task::{Io, Task, Value},
    document_execution::translation_waiting_scan,
    document_queues::{
        translation_read_photo, translation_read_scan, translation_resolve_language,
    },
    sqlite::Obj,
    translation_io::translation_checked,
    translation_pieces::{TranslationPieces, translation_direction},
    translation_run::TranslationRun,
    translation_updates::{translation_job_record, translation_set_origin},
};
use pyo3::IntoPyObjectExt;
use pyo3::prelude::*;
use pyo3::types::PyDict;

struct Translator {
    io: Io,
    job: Value,
}

fn db<'py>(py: Python<'py>) -> PyResult<Obj<'py>> {
    py.import("state")?.getattr("DB")
}

fn matches(error: &PyErr, kind: &str) -> PyResult<bool> {
    Python::attach(|py| Ok(error.is_instance(py, &py.import("translate_text")?.getattr(kind)?)))
}

fn connection_error(error: PyErr) -> PyErr {
    let checked = Python::attach(|py| -> PyResult<_> {
        if error.is_instance(py, &py.import("translate")?.getattr("HTTPException")?) {
            let message = error.value(py).getattr("detail")?.get_item("message")?;
            return Ok(Some(PyErr::from_value(
                py.import("translate_text")?
                    .call_method1("TranslateError", (message,))?,
            )));
        }
        Ok(None)
    });
    match checked {
        Ok(Some(e)) | Err(e) => e,
        Ok(None) => error,
    }
}

impl Translator {
    async fn remote(&self) -> PyResult<Option<Value>> {
        let routed = Python::attach(|py| {
            self.job
                .bind(py)
                .getattr("conn")?
                .getattr("routed")?
                .is_truthy()
        })?;
        if !routed {
            return Ok(None);
        }
        let context = self
            .io
            .wait(|py| {
                let job = self.job.bind(py);
                py.import("cleaner_route")?.call_method1(
                    "context",
                    (job.getattr("conn")?, "translate", job.getattr("id")?),
                )
            })
            .await
            .map_err(connection_error)?;
        Python::attach(|py| self.job.call_method0(py, "check"))?;
        Ok(Some(context))
    }

    async fn languages(&self, row: &Value) -> PyResult<(String, String)> {
        let (auto, mut origin, sample) = Python::attach(|py| -> PyResult<_> {
            let auto: String = py.import("translate_text")?.getattr("AUTO")?.extract()?;
            let connected = !self.job.bind(py).getattr("conn")?.is_none();
            let (origin, sample) = translation_direction(row.bind(py), &auto, connected)?;
            Ok((auto, origin, sample))
        })?;
        if let Some(sample) = sample {
            let remote = self.remote().await?;
            // Прежний Cleaner не получает отдельного запроса определения языка.
            let cleaner = Python::attach(|py| {
                self.job
                    .bind(py)
                    .getattr("conn")?
                    .getattr("cleaner")?
                    .is_truthy()
            })?;
            let detected = if cleaner {
                Python::attach(|py| py.None())
            } else {
                self.io
                    .wait(|py| {
                        let job = self.job.bind(py);
                        let query = py.import("translate_text")?.call_method1(
                            "detect",
                            (job.getattr("conn")?, job.getattr("model")?, sample, remote),
                        )?;
                        py.import("translate")?
                            .call_method1("_abortable", (job, query))
                    })
                    .await?
            };
            Python::attach(|py| {
                translation_set_origin(
                    &db(py)?,
                    detected.bind(py),
                    &self.job.bind(py).getattr("id")?,
                )?;
                if detected.is_truthy(py)? {
                    origin = detected.extract(py)?;
                }
                Ok::<_, PyErr>(())
            })?;
        }
        Python::attach(|py| {
            translation_resolve_language(&db(py)?, self.job.bind(py), row.bind(py), &origin, &auto)
        })
    }

    async fn send(
        &self,
        text: &str,
        origin: &str,
        lang: &str,
        blocks: bool,
        context: &str,
    ) -> PyResult<Value> {
        let cleaner = Python::attach(|py| {
            let job = self.job.bind(py);
            job.getattr("output")?.call_method0("restart")?;
            job.getattr("conn")?.getattr("cleaner")?.is_truthy()
        })?;
        if cleaner {
            // Восстановленный текст прежнего Cleaner запрещено передавать как контекст.
            let answer = self
                .io
                .wait(|py| {
                    let job = self.job.bind(py);
                    let system = py.import("translate_text")?.call_method1(
                        "chunk_prompt",
                        (
                            text,
                            origin,
                            lang,
                            job.getattr("glossary")?,
                            "",
                            job.getattr("tone")?,
                            blocks,
                            job.getattr("subtitle")?,
                            "",
                        ),
                    )?;
                    py.import("cleaner_client")?.call_method1(
                        "translate",
                        (
                            job.getattr("conn")?,
                            job.getattr("id")?,
                            job.getattr("model")?,
                            system,
                            text,
                            job.getattr("on_text")?,
                        ),
                    )
                })
                .await
                .map_err(connection_error)?;
            return Python::attach(|py| {
                translation_checked(py, answer.bind(py).extract()?, text, "")?.into_py_any(py)
            });
        }
        let remote = self.remote().await?;
        self.io.wait(|py| {
            let job = self.job.bind(py);
            let options = obj!(py, "blocks"=>blocks, "context"=>context, "remote"=>remote,
                "subtitle"=>job.getattr("subtitle")?, "glossary"=>job.getattr("glossary")?, "tone"=>job.getattr("tone")?);
            let request = py.import("translate_text")?.call_method("chunk",
                (job.getattr("conn")?, job.getattr("model")?, text, origin, lang, job.getattr("on_delta")?), Some(&options))?;
            py.import("translate")?.call_method1("_abortable", (job, request))
        }).await
    }

    async fn attempt(
        &self,
        text: &str,
        origin: &str,
        lang: &str,
        blocks: bool,
        context: &str,
    ) -> PyResult<Value> {
        Python::attach(|py| {
            self.job
                .bind(py)
                .getattr("output")?
                .call_method1("begin", (blocks,))
                .map(|_| ())
        })?;
        let mut waited = None;
        loop {
            match self.send(text, origin, lang, blocks, context).await {
                Err(e) if matches(&e, "ContextLost")? => {
                    Python::attach(|py| {
                        let job = self.job.bind(py);
                        py.import("cleaner_route")?
                            .call_method1(
                                "forget",
                                (job.getattr("conn")?, "translate", job.getattr("id")?),
                            )
                            .map(|_| ())
                    })?;
                    return Err(e);
                }
                Err(e) if matches(&e, "Busy")? => {
                    waited = Some(
                        self.io
                            .wait(|py| {
                                py.import("translate")?
                                    .call_method1("_busy", (&self.job, waited))
                            })
                            .await?,
                    );
                }
                result => return result,
            }
        }
    }

    async fn chunk(
        &self,
        text: &str,
        origin: &str,
        lang: &str,
        context: String,
    ) -> PyResult<Value> {
        if Python::attach(|py| self.job.bind(py).getattr("mcp_source")?.is_truthy())? {
            return self
                .io
                .wait(|py| {
                    let app = py.import("translate")?;
                    let request =
                        app.call_method1("_mcp_chunk", (&self.job, text, origin, lang, &context))?;
                    app.call_method1("_abortable", (&self.job, request))
                })
                .await;
        }
        match self.attempt(text, origin, lang, false, &context).await {
            Err(e) if matches(&e, "Cut")? => (),
            result => return result,
        }
        let mut pieces = Python::attach(|py| {
            let settings = py.import("translate_text")?;
            self.job
                .bind(py)
                .getattr("output")?
                .call_method1("set", ("",))?;
            TranslationPieces::cut(
                py,
                text,
                context,
                settings.getattr("CONTEXT_CHARS")?.extract()?,
                settings.getattr("CONTEXT_SENTENCES")?.extract()?,
            )
        })?;
        while let Some((half, previous)) = pieces.current() {
            let answer = self
                .attempt(half, origin, lang, false, previous.unwrap_or_default())
                .await?;
            Python::attach(|py| {
                pieces.append(py, answer.bind(py).extract()?)?;
                self.job
                    .bind(py)
                    .getattr("output")?
                    .call_method1("set", (&pieces.text,))
                    .map(|_| ())
            })?;
        }
        Python::attach(|py| self.job.getattr(py, "live"))
    }

    async fn run(self, mut row: Value) -> PyResult<Value> {
        let (preparation, reading): (Option<Value>, bool) = Python::attach(|py| {
            let app = py.import("translate")?;
            let readers = (
                app.getattr("_await_scan")?,
                app.getattr("_spot")?,
                app.getattr("_await_idle")?,
            );
            self.job
                .bind(py)
                .call_method1(
                    "preparation",
                    (&row, app.getattr("sections")?.getattr("is_local")?, readers),
                )?
                .extract()
        })?;
        if let Some(request) = preparation {
            row = self.io.wait(|py| Ok(request.into_bound(py))).await?;
            if reading && Python::attach(|py| row.is_none(py)) {
                return Python::attach(|py| {
                    py.import("translate")?
                        .getattr("NO_TEXT")
                        .map(Bound::unbind)
                });
            }
        }
        let release = Python::attach(|py| {
            let local = py.import("sections")?.getattr("is_local")?;
            self.job
                .bind(py)
                .call_method1("release_needed", (local,))?
                .is_truthy()
        })?;
        if release {
            self.io
                .wait(|py| {
                    py.import("images")?
                        .call_method1("free_models", (self.job.bind(py).getattr("conn")?,))
                })
                .await?;
        }
        Python::attach(|py| self.job.call_method0(py, "check"))?;
        let (origin, lang) = self.languages(&row).await?;
        let mut run = Python::attach(|py| {
            TranslationRun::new(
                &db(py)?,
                self.job.bind(py),
                row.bind(py),
                py.import("translate_text")?.as_any(),
            )
        })?;
        while run.__bool__() {
            let answer = self
                .io
                .wait(|py| run.dispatch(&db(py)?, self.job.bind(py), &origin, &lang))
                .await;
            Python::attach(|py| {
                let value = match answer {
                    Err(e)
                        if e.is_instance(
                            py,
                            &py.import("translate_text")?.getattr("TranslateError")?,
                        ) =>
                    {
                        e.into_value(py).into_any()
                    }
                    result => result?,
                };
                run.reply(&db(py)?, self.job.bind(py), value.bind(py))
            })?;
        }
        Python::attach(|py| {
            run.finish(&db(py)?, self.job.bind(py), &lang)?;
            if run.plain {
                py.import("translate")?
                    .call_method1("_scan_notice", (row,))
                    .map(Bound::unbind)
            } else {
                Ok(py.None())
            }
        })
    }
}

#[pyfunction]
fn translation_fragment(
    job: Value,
    text: String,
    origin: String,
    lang: String,
    context: String,
    blocks: Option<bool>,
) -> Task {
    Task::new(move |io| async move {
        let request = Translator { io, job };
        match blocks {
            Some(group) => {
                request
                    .attempt(&text, &origin, &lang, group, &context)
                    .await
            }
            None => request.chunk(&text, &origin, &lang, context).await,
        }
    })
}

#[pyfunction]
fn translation_process(job: Value, row: Value) -> Task {
    Task::new(move |io| process_translation(io, job, row))
}

pub(super) async fn process_translation(io: Io, job: Value, row: Value) -> PyResult<Value> {
    Translator { io, job }.run(row).await
}

impl Translator {
    fn stage(&self, name: &str) -> PyResult<()> {
        Python::attach(|py| {
            self.job.bind(py).setattr("stage", name)?;
            py.import("translate")?
                .call_method1("_store", (&self.job,))?;
            Ok(())
        })
    }

    async fn pause(&self) -> PyResult<()> {
        self.io
            .wait(|py| {
                py.import("clock")?
                    .call_method1("SLEEP", (py.import("translate")?.getattr("POLL_SEC")?,))
            })
            .await?;
        Ok(())
    }

    async fn idle(&self) -> PyResult<Value> {
        self.stage("готовлю")?;
        while !Python::attach(|py| {
            py.import("ocr")?
                .call_method1("idle", (self.job.getattr(py, "user_id")?,))?
                .is_truthy()
        })? {
            Python::attach(|py| self.job.call_method0(py, "check"))?;
            self.pause().await?;
        }
        Python::attach(|py| {
            translation_job_record(&db(py)?, &self.job.bind(py).getattr("id")?).map(Bound::unbind)
        })
    }

    async fn scan(&self, id: &Value) -> PyResult<()> {
        loop {
            if Python::attach(|py| self.job.bind(py).getattr("cancel")?.is_truthy())? {
                // У этого скана единственный потребитель — отменяемая запись.
                self.io
                    .wait(|py| {
                        py.import("translate")?
                            .call_method1("_cancel_scan", (self.job.getattr(py, "user_id")?, id))
                    })
                    .await?;
                return Python::attach(|py| {
                    Err(PyErr::from_value(
                        py.import("translate")?.call_method0("_Cancelled")?,
                    ))
                });
            }
            if !Python::attach(|py| {
                translation_waiting_scan(&db(py)?, self.job.bind(py), id.bind(py))
            })? {
                break;
            }
            self.pause().await?;
        }
        Python::attach(|py| {
            let job = self.job.bind(py);
            let app = py.import("translate")?;
            let text = py.import("translate_text")?;
            let actions = (
                app.getattr("_unread")?,
                app.getattr("_scan_source")?,
                app.getattr("core")?.getattr("translation_replace_source")?,
            );
            let (size, count) = translation_read_scan(
                job,
                id.bind(py),
                actions,
                (
                    text.getattr("TEXT_MAX")?.extract()?,
                    text.getattr("CHUNK_CHARS")?.extract()?,
                ),
                (
                    app.getattr("SCAN_FAILED")?.extract()?,
                    app.getattr("TOO_LONG")?.extract()?,
                ),
                &text.getattr("TranslateError")?,
            )?;
            let label: String = job
                .getattr("id")?
                .extract::<&str>()?
                .chars()
                .take(8)
                .collect();
            app.getattr("log")?.call_method1(
                "info",
                (
                    "перевод %s: скан готов, %d знаков, %d кусков",
                    label,
                    size,
                    count,
                ),
            )?;
            Ok(())
        })
    }

    async fn photo(&self, media: Value) -> PyResult<bool> {
        self.stage("распознаю снимок")?;
        let png = self
            .io
            .wait(|py| {
                py.import("translate")?
                    .call_method1("_read_media", (self.job.getattr(py, "user_id")?, media))
            })
            .await
            .map_err(connection_error)?;
        let started: f64 = Python::attach(|py| {
            self.job.call_method0(py, "check")?;
            py.import("clock")?.call_method0("NOW")?.extract()
        })?;
        let result = self
            .io
            .wait(|py| {
                py.import("translate")?
                    .call_method1("_read_snapshot", (&self.job, png))
            })
            .await;
        Python::attach(|py| {
            let app = py.import("translate")?;
            let ocr = py.import("ocr")?;
            let text = py.import("translate_text")?;
            let spot = app.getattr("translate_spot")?;
            let content = match result {
                Err(e)
                    if e.is_instance(py, &ocr.getattr("PageFailed")?)
                        && e.value(py).str()?.as_any().eq(ocr.getattr("EMPTY")?)? =>
                {
                    String::new()
                }
                Err(e) if e.is_instance(py, &ocr.getattr("OcrError")?) => {
                    let why = format!("{}: {}", app.getattr("PHOTO_FAILED")?, e.value(py).str()?);
                    return Err(PyErr::from_value(
                        text.call_method1("TranslateError", (why,))?,
                    ));
                }
                result => result?.extract::<String>(py)?,
            };
            let elapsed = py.import("clock")?.call_method0("NOW")?.extract::<f64>()? - started;
            let (count, ready) = translation_read_photo(
                self.job.bind(py),
                &content,
                (elapsed, app.getattr("FREED_FRESH_SEC")?.extract()?),
                (
                    spot.getattr("SCALE")?.extract()?,
                    spot.getattr("GAP")?.extract()?,
                    spot.getattr("HEIGHTS")?.extract()?,
                ),
                text.getattr("CHUNK_CHARS")?.extract()?,
                &app.getattr("core")?.getattr("translation_replace_source")?,
                (text.getattr("TranslateError")?, app.getattr("NO_BOXES")?),
            )?;
            let label: String = self
                .job
                .bind(py)
                .getattr("id")?
                .extract::<&str>()?
                .chars()
                .take(8)
                .collect();
            app.getattr("log")?
                .call_method1("info", ("перевод %s: снимок, %d блоков", label, count))?;
            Ok(ready)
        })
    }
}

#[pyfunction]
fn translation_scan_input(job: Value, scan: Option<Value>) -> Task {
    Task::new(move |io| async move {
        let run = Translator { io, job };
        if let Some(id) = scan {
            run.scan(&id).await?;
        }
        run.idle().await
    })
}

#[pyfunction]
fn translation_photo_input(job: Value, media: Value) -> Task {
    Task::new(move |io| async move {
        let run = Translator { io, job };
        if run.photo(media).await? {
            run.idle().await
        } else {
            Ok(Python::attach(|py| py.None()))
        }
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(translation_scan_input, m)?)?;
    m.add_function(wrap_pyfunction!(translation_photo_input, m)?)?;
    m.add_function(wrap_pyfunction!(translation_fragment, m)?)?;
    m.add_function(wrap_pyfunction!(translation_process, m)?)
}
