//! Полный проход по скану. База и состояние задания доступны только на цикле
//! событий. Чтение файлов, растровые операции и сверка текста работают в пуле.
use crate::{
    async_task::{Io, Task, Value},
    document_dispatch::scan_apply_revisions,
    document_execution::{document_resume_stage, document_wait},
    scan_processing::{
        scan_page_plan, scan_page_stage, scan_record_answer, scan_record_lines, scan_retain_page,
    },
    scan_requests::scan_check_target,
    scan_review::ScanReview,
    scan_updates::scan_recognized_pages,
    sqlite::Obj,
};
use pyo3::prelude::*;
use pyo3::types::PyDict;

struct ScanRun {
    io: Io,
    job: Value,
    uid: i64,
    mcp: bool,
}

enum Pass {
    Text,
    Retry,
    Lines,
}
type Answer = (Option<String>, Value, Option<String>);

fn db<'py>(py: Python<'py>) -> PyResult<Obj<'py>> {
    py.import("state")?.getattr("DB")
}

fn matches(error: &PyErr, kind: &str) -> PyResult<bool> {
    Python::attach(|py| Ok(error.is_instance(py, &py.import("ocr")?.getattr(kind)?)))
}

impl ScanRun {
    fn check(&self) -> PyResult<()> {
        Python::attach(|py| self.job.call_method0(py, "check").map(|_| ()))
    }

    async fn read(&self, media: &Value) -> PyResult<Value> {
        self.io
            .wait(|py| py.import("ocr")?.call_method1("_read", (self.uid, media)))
            .await
    }

    async fn page_image(
        &self,
        page: &Value,
        source: Option<&Value>,
        stem: &str,
        n: i64,
    ) -> PyResult<Value> {
        let saved = Python::attach(|py| page.bind(py).get_item("media_id").map(Bound::unbind))?;
        let Some(source) = source else {
            let photo = self.read(&saved).await?;
            return self
                .io
                .wait(|py| {
                    let render = py
                        .import("ocr")?
                        .getattr("core")?
                        .getattr("scan_render_input")?;
                    py.import("asyncio")?
                        .call_method1("to_thread", (render, photo, py.None()))
                })
                .await;
        };
        if Python::attach(|py| saved.is_truthy(py))? {
            match self.read(&saved).await {
                Err(e) if matches(&e, "_Missing")? => (),
                result => return result,
            }
        }
        let png = self
            .io
            .wait(|py| {
                let render = py
                    .import("ocr")?
                    .getattr("core")?
                    .getattr("scan_render_input")?;
                py.import("asyncio")?
                    .call_method1("to_thread", (render, source, n - 1))
            })
            .await?;
        if !Python::attach(|py| png.is_none(py)) {
            let media = self
                .io
                .wait(|py| {
                    py.import("media")?.call_method1(
                        "save_async",
                        (self.uid, &png, "image/png", format!("{stem}-{n}.png")),
                    )
                })
                .await?;
            let stale = Python::attach(|py| {
                scan_retain_page(
                    &db(py)?,
                    self.job.bind(py),
                    page.bind(py),
                    media.bind(py),
                    &py.import("media")?.getattr("referenced")?,
                )
                .map(|v| v.map(Bound::unbind))
            })?;
            if let Some(old) = stale {
                self.io
                    .wait(|py| {
                        py.import("media")?
                            .call_method1("delete_async", (self.uid, old))
                    })
                    .await?;
            }
        }
        Ok(png)
    }

    async fn begin_page(&self, stage: &str, lines: bool) -> PyResult<()> {
        if lines || !self.mcp {
            if Python::attach(|py| self.job.call_method0(py, "first_request")?.is_truthy(py))? {
                self.io
                    .wait(|py| {
                        py.import("speech")?
                            .call_method1("free_card", (self.job.bind(py).getattr("conn")?,))
                    })
                    .await?;
            }
            // lease повторно проверяет отмену после освобождения карты.
            Python::attach(|py| {
                self.job
                    .call_method1(py, "lease", (py.import("ocr")?.getattr("LEASED")?,))
            })?;
        }
        Python::attach(|py| {
            scan_page_stage(
                &db(py)?,
                self.job.bind(py),
                stage.into_pyobject(py)?.as_any(),
            )
        })
    }

    async fn recognize(&self, png: &Value, pass: Pass) -> PyResult<Value> {
        if self.mcp && !matches!(pass, Pass::Lines) {
            return self
                .io
                .wait(|py| {
                    py.import("ocr")?
                        .call_method1("_mcp_page", (&self.job, png))
                })
                .await;
        }
        let (model, handwriting, prompt) = Python::attach(|py| -> PyResult<_> {
            let app = py.import("ocr")?;
            let job = self.job.bind(py);
            let row = app.call_method1("_row", (self.uid, job.getattr("id")?))?;
            let prompt = match pass {
                Pass::Lines => app.getattr("translate_spot")?.getattr("PROMPT")?,
                Pass::Retry if !job.getattr("conn")?.getattr("s06")?.is_truthy()? => {
                    app.getattr("RETRY_PROMPT")?
                }
                _ => app.getattr("PROMPT")?,
            };
            Ok((
                row.get_item("model")?.unbind(),
                row.get_item("handwriting")?.is_truthy()?,
                prompt.unbind(),
            ))
        })?;
        let mut waited = None;
        loop {
            let answer = self
                .io
                .wait(|py| {
                    let job = self.job.bind(py);
                    scan_check_target(job, None)?;
                    let opts = obj!(py, "model"=>&model,"handwriting"=>handwriting);
                    py.import("ocr")?.call_method(
                        "recognize",
                        (job.getattr("conn")?, png, &prompt),
                        Some(&opts),
                    )
                })
                .await;
            match answer {
                Err(e) if !matches!(pass, Pass::Retry) && matches(&e, "Busy")? => (),
                result => return result,
            }
            let (stage, times) = Python::attach(|py| {
                document_wait(&db(py)?, self.job.bind(py), waited, true)
                    .map(|(s, t)| (s.unbind(), t))
            })?;
            waited = Some(times);
            self.io
                .wait(|py| {
                    py.import("clock")?
                        .call_method1("SLEEP", (py.import("ocr")?.getattr("RETRY_SEC")?,))
                })
                .await?;
            Python::attach(|py| {
                document_resume_stage(&db(py)?, self.job.bind(py), stage.bind(py), true)
            })?;
        }
    }

    async fn retry(&self, png: &Value) -> PyResult<Option<Value>> {
        self.check()?;
        match self.recognize(png, Pass::Retry).await {
            Err(e) if matches(&e, "OcrError")? => Ok(None),
            result => result.map(Some),
        }
    }

    async fn review(
        &self,
        png: &Value,
        review: &Py<ScanReview>,
    ) -> PyResult<(Value, Option<Value>)> {
        let raw = self.recognize(png, Pass::Text).await;
        if self.mcp {
            return Ok((raw?, None));
        }
        let (text, failure) = match raw {
            Ok(raw) => (raw, None),
            Err(e) if matches(&e, "PageFailed")? => Python::attach(|py| -> PyResult<_> {
                let partial = e.value(py).getattr("partial")?.unbind();
                Ok((partial, Some(e.into_value(py))))
            })?,
            Err(e) => return Err(e),
        };
        self.check()?;
        let retry = self
            .io
            .wait(|py| {
                let compact = self.job.bind(py).getattr("conn")?.getattr("s06")?;
                py.import("asyncio")?.call_method1(
                    "to_thread",
                    (
                        review.bind(py).getattr("reconsider")?,
                        png,
                        &text,
                        &failure,
                        compact,
                        py.import("ocr_render")?,
                    ),
                )
            })
            .await?;
        let (glyphs, image): (usize, Option<Value>) = Python::attach(|py| retry.extract(py))?;
        let candidate = match image {
            Some(img) => self.retry(&img).await?,
            None => None,
        };
        Python::attach(|py| {
            review
                .call_method1(py, "choose", (text, failure, candidate, glyphs))?
                .extract(py)
        })
    }

    async fn read_page(&self, png: &Value, review: &Py<ScanReview>) -> PyResult<Answer> {
        let (text, warning) = self.review(png, review).await?;
        let why = match warning {
            Some(message) => message,
            None => {
                self.io
                    .wait(|py| {
                        py.import("asyncio")?.call_method1(
                            "to_thread",
                            (py.import("ocr_quality")?.getattr("text_warning")?, &text),
                        )
                    })
                    .await?
            }
        };
        let start = Python::attach(|py| review.call_method1(py, "heading", (&text,)))?;
        let mut correction = None;
        if Python::attach(|py| start.is_truthy(py))? {
            let crop = self
                .io
                .wait(|py| {
                    py.import("asyncio")?.call_method1(
                        "to_thread",
                        (py.import("ocr_render")?.getattr("heading_png")?, png),
                    )
                })
                .await?;
            self.check()?;
            if !Python::attach(|py| crop.is_none(py)) {
                if let Some(answer) = self.retry(&crop).await? {
                    self.check()?;
                    correction = Python::attach(|py| {
                        py.import("ocr_quality")?
                            .call_method1("correct_heading", (&text, start, answer))?
                            .extract()
                    })?;
                }
            }
        }
        Ok((Python::attach(|py| text.extract(py))?, why, correction))
    }

    async fn save_page(
        &self,
        image: Value,
        stage: &str,
        n: i64,
        review: &Py<ScanReview>,
    ) -> PyResult<()> {
        // Не удалось построить растр — ошибка. Однотонный растр — пустая страница.
        let mut failure = None;
        let mut reply = None;
        if Python::attach(|py| image.is_none(py)) {
            failure = Some(Python::attach(|py| {
                py.import("ocr")?.getattr("UNREADABLE").map(Bound::unbind)
            })?);
        } else {
            let png = self
                .io
                .wait(|py| {
                    let raster = py
                        .import("ocr")?
                        .getattr("core")?
                        .getattr("scan_page_raster")?;
                    py.import("asyncio")?
                        .call_method1("to_thread", (raster, image, py.import("ocr_render")?))
                })
                .await?;
            if !Python::attach(|py| png.is_none(py)) {
                self.check()?;
                self.begin_page(stage, false).await?;
                match self.read_page(&png, review).await {
                    Ok(answer) => reply = Some(answer),
                    Err(e) if matches(&e, "PageFailed")? => {
                        failure = Some(Python::attach(|py| {
                            e.value(py).str().map(|s| s.into_any().unbind())
                        })?);
                    }
                    Err(e) => return Err(e),
                }
            }
        }
        // Даже уже полученный ответ отменённого задания не попадает в базу.
        self.check()?;
        Python::attach(|py| {
            let none = py.None();
            let reply = reply.map(|(text, why, corrected)| (text, why.into_bound(py), corrected));
            scan_record_answer(
                &db(py)?,
                self.job.bind(py),
                n,
                review.bind(py).try_borrow_mut()?,
                failure.as_ref().unwrap_or(&none).bind(py),
                reply,
            )
        })
    }

    async fn save_lines(&self, png: Value, stage: &str, page: &Value) -> PyResult<()> {
        let mut content = String::new();
        if !Python::attach(|py| png.is_none(py)) {
            self.begin_page(stage, true).await?;
            match self.recognize(&png, Pass::Lines).await {
                Err(e) if matches(&e, "PageFailed")? => (),
                result => content = Python::attach(|py| result?.extract(py))?,
            }
            self.check()?;
        }
        Python::attach(|py| {
            scan_record_lines(
                &db(py)?,
                self.job.bind(py),
                page.bind(py),
                &content,
                py.import("translate_spot")?.getattr("SCALE")?.extract()?,
            )
        })
    }

    async fn reconcile(&self, review: &Py<ScanReview>) -> PyResult<()> {
        let fresh = Python::attach(|py| review.getattr(py, "fresh"))?;
        if !Python::attach(|py| fresh.is_truthy(py))? {
            return Ok(());
        }
        let query = self
            .io
            .wait(|py| {
                let id = self.job.bind(py).getattr("id")?;
                let pages = scan_recognized_pages(&db(py)?, &id)?;
                let reviser = py
                    .import("ocr")?
                    .getattr("core")?
                    .getattr("scan_revision_rows")?;
                let quality = py.import("ocr_quality")?;
                py.import("asyncio")?.call_method1(
                    "to_thread",
                    (
                        reviser,
                        id,
                        pages,
                        fresh,
                        quality.getattr("INCOMPLETE")?,
                        quality.getattr("CHECK_TEXT")?,
                    ),
                )
            })
            .await?;
        Python::attach(|py| {
            scan_apply_revisions(
                &db(py)?,
                self.job.bind(py),
                &py.import("ocr")?.getattr("_check")?,
                query.bind(py).extract()?,
            )
        })
    }

    async fn run(self, row: Value, lines: bool) -> PyResult<Value> {
        let file =
            Python::attach(|py| row.bind(py).get_item("source_media_id").map(Bound::unbind))?;
        let source = if Python::attach(|py| file.is_truthy(py))? {
            Some(self.read(&file).await?)
        } else {
            None
        };
        let (stem, pages, review) = Python::attach(|py| -> PyResult<_> {
            let (stem, pages, review) = scan_page_plan(&db(py)?, row.bind(py), lines)?;
            let pages = pages
                .into_iter()
                .map(|(page, stage)| (page.unbind(), stage))
                .collect::<Vec<_>>();
            Ok((stem, pages, review.map(|r| Py::new(py, r)).transpose()?))
        })?;
        for (page, stage) in pages {
            self.check()?;
            let n = Python::attach(|py| page.bind(py).get_item("n")?.extract())?;
            let png = self.page_image(&page, source.as_ref(), &stem, n).await?;
            self.check()?;
            match &review {
                Some(review) => self.save_page(png, &stage, n, review).await?,
                None => self.save_lines(png, &stage, &page).await?,
            }
        }
        if let Some(review) = review {
            self.reconcile(&review).await?;
            Python::attach(|py| {
                py.import("ocr")?
                    .call_method1("_text", (self.job.bind(py).getattr("id")?,))
                    .map(Bound::unbind)
            })
        } else {
            Ok(Python::attach(|py| py.None()))
        }
    }
}

pub(super) async fn process_pages(io: Io, job: Value, row: Value, lines: bool) -> PyResult<Value> {
    let (uid, mcp) = Python::attach(|py| -> PyResult<_> {
        let job = job.bind(py);
        Ok((
            job.getattr("user_id")?.extract()?,
            !job.getattr("mcp_source")?.is_none(),
        ))
    })?;
    ScanRun { io, job, uid, mcp }.run(row, lines).await
}

#[pyfunction]
fn scan_run_pages(job: Value, row: Value, lines: bool) -> Task {
    Task::new(move |io| process_pages(io, job, row, lines))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(scan_run_pages, m)?)
}
