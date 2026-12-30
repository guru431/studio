//! Последовательность запросов одного перевода. Между ответами модели нет открытого курсора.
use crate::{
    document_batches::{translation_numbered, translation_numbered_result},
    document_jobs::translation_work,
    sqlite::Obj,
    translation::translation_batches,
    translation_history::{
        translation_prior_text, translation_record_part, translation_record_subtitles,
    },
    translation_intake::translation_has_layout,
    translation_io::subtitle_plan,
    translation_updates::{translation_job_detail, translation_waiting_parts},
};
use pyo3::exceptions::PyIndexError;
use pyo3::prelude::*;
use pyo3::types::{PyList, PyString};
use std::collections::VecDeque;

#[pyclass(module = "studio_native._core")]
pub(super) struct TranslationRun {
    queue: VecDeque<Py<PyList>>,
    parts: usize,
    context: Option<(usize, usize)>,
    subtitles: Option<(Py<PyAny>, Vec<usize>)>,
    #[pyo3(get)]
    pub(super) plain: bool,
}

impl TranslationRun {
    fn current<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyList>> {
        self.queue
            .front()
            .map(|b| b.bind(py).clone())
            .ok_or_else(|| PyIndexError::new_err("translation complete"))
    }
}

#[pymethods]
impl TranslationRun {
    #[new]
    pub(super) fn new(
        db: &Obj<'_>,
        job: &Obj<'_>,
        row: &Obj<'_>,
        settings: &Obj<'_>,
    ) -> PyResult<Self> {
        let py = db.py();
        let id = job.getattr("id")?;
        let rows = translation_waiting_parts(db, &id)?;
        let waiting = rows.cast::<PyList>()?;
        let photo = row.get_item("kind")?.eq("photo")?;
        let layout = !photo && translation_has_layout(db, &id)?;
        let mode = translation_work(
            row,
            layout,
            job.getattr("mcp_source")?.is_truthy()?,
            waiting,
        )?;
        let mut run = Self {
            queue: VecDeque::new(),
            parts: row.get_item("parts")?.extract()?,
            context: None,
            subtitles: None,
            plain: mode == "parts",
        };
        if run.plain {
            if !photo {
                run.context = Some((
                    settings.getattr("CONTEXT_CHARS")?.extract()?,
                    settings.getattr("CONTEXT_SENTENCES")?.extract()?,
                ));
            }
            for row in waiting.iter() {
                run.queue.push_back(PyList::new(py, [row])?.unbind());
            }
        } else {
            // Один перевод на повторяющуюся реплику. Длительности применяются к каждому вхождению.
            let input = if mode == "subtitles" {
                job.setattr("subtitle", true)?;
                let (unique, firsts) = subtitle_plan(waiting)?;
                run.subtitles = Some((rows.clone().unbind(), firsts));
                PyList::new(py, unique)?
            } else {
                waiting.clone()
            };
            for batch in
                translation_batches(&input, settings.getattr("CHUNK_CHARS")?.extract()?)?.iter()
            {
                run.queue.push_back(batch.cast_into::<PyList>()?.unbind());
            }
        }
        Ok(run)
    }

    pub(super) fn __bool__(&self) -> bool {
        !self.queue.is_empty()
    }

    pub(super) fn dispatch<'py>(
        &self,
        db: &Obj<'py>,
        job: &Obj<'py>,
        origin: &str,
        lang: &str,
    ) -> PyResult<Obj<'py>> {
        job.call_method0("check")?;
        let (grouped, text, context) = self.request(db, job)?;
        let app = db.py().import("translate")?;
        if grouped {
            app.call_method1("_attempt", (job, text, origin, lang, true))
        } else {
            app.call_method1("_chunk", (job, text, origin, lang, context))
        }
    }

    pub(super) fn reply(
        &mut self,
        db: &Obj<'_>,
        job: &Obj<'_>,
        response: &Obj<'_>,
    ) -> PyResult<()> {
        let py = db.py();
        let app = py.import("translate")?;
        let answer = if response.is_instance_of::<PyString>() {
            Some(response.extract::<&str>()?)
        } else {
            // Обрезанную группу можно повторить по одному. Одиночный фрагмент
            // уже прошёл собственный повтор с разбиением и сохраняет ошибку.
            let settings = app.getattr("translate_text")?;
            if self.current(py)?.len() == 1 || !response.is_instance(&settings.getattr("Cut")?)? {
                let message = self.failure(db, job, response)?;
                let err = PyErr::from_value(settings.call_method1("TranslateError", (message,))?);
                err.set_cause(py, Some(PyErr::from_value(response.clone())));
                return Err(err);
            }
            None
        };
        job.call_method0("check")?;
        if let Some((first, last)) = self.accept(db, job, answer)? {
            let code: String = job
                .getattr("id")?
                .extract::<&str>()?
                .chars()
                .take(8)
                .collect();
            app.getattr("log")?.call_method1(
                "info",
                (
                    "перевод %s: номера блоков %d–%d не сошлись — по одному",
                    code,
                    first,
                    last,
                ),
            )?;
        }
        Ok(())
    }

    fn request(&self, db: &Obj<'_>, job: &Obj<'_>) -> PyResult<(bool, String, String)> {
        let py = db.py();
        let batch = self.current(py)?;
        let grouped = batch.len() > 1;
        let (stage, text, context) = if grouped {
            let (_, _, stage, text) = translation_numbered(&batch, self.parts)?;
            (stage, text, String::new())
        } else {
            let row = batch.get_item(0)?;
            let n = row.get_item("n")?.extract::<i64>()?;
            let text = row.get_item("source")?.extract::<String>()?;
            let context = match self.context {
                Some((limit, count)) => translation_prior_text(db, job, n, &text, limit, count)?,
                None => String::new(),
            };
            (format!("перевожу · {n} из {}", self.parts), text, context)
        };
        let stage = PyString::new(py, &stage);
        job.setattr("stage", &stage)?;
        job.getattr("output")?.call_method1("set", ("",))?;
        translation_job_detail(db, &stage, &job.getattr("id")?)?;
        Ok((grouped, text, context))
    }

    fn accept(
        &mut self,
        db: &Obj<'_>,
        job: &Obj<'_>,
        answer: Option<&str>,
    ) -> PyResult<Option<(i64, i64)>> {
        let py = db.py();
        let batch = self.current(py)?;
        let id = job.getattr("id")?;
        let none = py.None().into_bound(py);
        let first = batch.get_item(0)?.get_item("n")?.extract()?;
        if batch.len() == 1 {
            let text = answer.ok_or_else(|| PyIndexError::new_err("missing translation"))?;
            translation_record_part(db, &id, first, &PyString::new(py, text), &none)?;
            job.getattr("output")?.call_method1("set", ("",))?;
        } else if let Some(texts) = answer
            .map(|a| translation_numbered_result(&batch, a))
            .transpose()?
            .flatten()
        {
            for (n, text) in texts {
                translation_record_part(db, &id, n, &PyString::new(py, &text), &none)?;
            }
        } else {
            // Обрыв или потерянные номера. Никакая часть ненадёжного ответа не попадает в базу.
            let last = batch.get_item(batch.len() - 1)?.get_item("n")?.extract()?;
            self.queue.pop_front();
            for row in batch.iter().rev() {
                self.queue.push_front(PyList::new(py, [row])?.unbind());
            }
            return Ok(Some((first, last)));
        }
        self.queue.pop_front();
        Ok(None)
    }

    fn failure(&self, db: &Obj<'_>, job: &Obj<'_>, error: &Obj<'_>) -> PyResult<String> {
        let py = db.py();
        let n = self
            .current(py)?
            .get_item(0)?
            .get_item("n")?
            .extract::<i64>()?;
        let message = error.str()?;
        translation_record_part(
            db,
            &job.getattr("id")?,
            n,
            &py.None().into_bound(py),
            &message,
        )?;
        Ok(format!("кусок {n} из {}: {message}", self.parts))
    }

    pub(super) fn finish(&mut self, db: &Obj<'_>, job: &Obj<'_>, lang: &str) -> PyResult<()> {
        if let Some((rows, firsts)) = self.subtitles.take() {
            translation_record_subtitles(
                db,
                &job.getattr("id")?,
                rows.bind(db.py()),
                firsts,
                lang,
            )?;
        }
        Ok(())
    }
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<TranslationRun>()
}
