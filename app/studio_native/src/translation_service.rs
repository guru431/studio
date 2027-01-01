//! Запросы к модели перевода, изменения настроек и удаление перевода с его сканом.
use crate::{
    document_exports::translation_render,
    media_index::media_disposition,
    sqlite::{Obj, write},
    translation_history::{
        translation_discard, translation_preferences_write, translation_store_source,
    },
    translation_intake::{fail, translation_download, translation_layout_mime},
    translation_io::translation_request,
    translation_jobs::translation_pairs,
    translation_pieces::translation_detected,
    translation_updates::{translation_export_pairs, translation_export_parts},
};
use pyo3::class::{PyTraverseError, PyVisit};
use pyo3::exceptions::{PyException, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyFrozenSet, PyList};

/// Восстановление исходного макета требует оригинала. Двуязычный Word использует
/// только готовые пары до первого незаконченного фрагмента.
#[pyclass(module = "studio_native._core")]
pub(super) struct TranslationExport {
    id: String,
    format: String,
    lang: String,
    name: String,
    text: String,
    stem: String,
    suffix: String,
    markdown: bool,
    rtl: [bool; 2],
    #[pyo3(get)]
    pub(super) source: Option<String>,
}

#[pymethods]
impl TranslationExport {
    #[new]
    pub(super) fn new(row: &Obj<'_>, format: String, lang: String) -> PyResult<Self> {
        let app = row.py().import("translate")?;
        let caption = app
            .getattr("exports")?
            .call_method1("word", (app.getattr("TEXT_STEM")?, &lang))?;
        let (text, stem, suffix, name, markdown, rtl) = translation_download(
            row,
            &format,
            &app.getattr("TERMINAL")?,
            &app.getattr("joined")?,
            caption.extract()?,
            &app.getattr("translate_text")?,
            &app.getattr("HTTPException")?,
        )?;
        let source = if matches!(format.as_str(), "layout" | "bilingual_srt") {
            Some(row.get_item("source_media_id")?.extract()?)
        } else {
            None
        };
        Ok(Self {
            id: row.get_item("id")?.extract()?,
            format,
            lang,
            name,
            text: text.extract()?,
            stem,
            suffix,
            markdown,
            rtl: [rtl.0, rtl.1],
            source,
        })
    }

    pub(super) fn pairs<'py>(&self, db: &Obj<'py>) -> PyResult<Option<Obj<'py>>> {
        let py = db.py();
        let id = self.id.as_str().into_pyobject(py)?;
        if self.source.is_some() {
            return translation_export_pairs(db, &id).map(Some);
        }
        if self.format == "bilingual" {
            let rows = translation_export_parts(db, &id)?;
            return Ok(Some(PyList::new(py, translation_pairs(&rows)?)?.into_any()));
        }
        Ok(None)
    }

    fn render<'py>(
        &self,
        data: &Obj<'py>,
        pairs: &Obj<'py>,
    ) -> PyResult<(Obj<'py>, String, Bound<'py, PyDict>)> {
        let py = data.py();
        let app = py.import("translate")?;
        let (body, mime) = if self.source.is_some() {
            let opts = obj!(py, "bilingual"=>self.format == "bilingual_srt");
            let result = app.getattr("document_layout")?.call_method(
                "layout",
                (&self.suffix, data, pairs),
                Some(&opts),
            );
            let bytes = match result {
                Err(e) if e.is_instance_of::<PyException>(py) => {
                    return fail(
                        &app.getattr("HTTPException")?,
                        422,
                        "layout",
                        "не удалось восстановить макет",
                    );
                }
                other => other?,
            };
            (
                bytes,
                translation_layout_mime(&self.suffix, &app.getattr("chat")?.getattr("DOC_MIME")?)?,
            )
        } else {
            let (bytes, kind) = translation_render(
                &self.format,
                &self.text,
                &self.stem,
                self.markdown,
                self.rtl,
                pairs,
                &self.lang,
            )?;
            let types = app.getattr("exports")?.getattr("TYPES")?;
            (bytes.into_any(), types.get_item(kind)?.extract()?)
        };
        let headers = obj!(py, "Content-Disposition"=>media_disposition(&self.name), "Cache-Control"=>"no-store");
        Ok((body, mime, headers))
    }
}

/// Порядок показа в форме перевода. Имена в инструкции модели и подписи полей берутся из одной записи.
#[pyfunction]
fn translation_catalog(py: Python<'_>) -> PyResult<(Bound<'_, PyDict>, Bound<'_, PyFrozenSet>)> {
    let languages = PyDict::new(py);
    for (code, local, english) in [
        ("ru", "русский", "Russian"),
        ("en", "английский", "English"),
        ("de", "немецкий", "German"),
        ("fr", "французский", "French"),
        ("es", "испанский", "Spanish"),
        ("it", "итальянский", "Italian"),
        ("pt", "португальский", "Portuguese"),
        ("nl", "нидерландский", "Dutch"),
        ("pl", "польский", "Polish"),
        ("cs", "чешский", "Czech"),
        ("uk", "украинский", "Ukrainian"),
        ("be", "белорусский", "Belarusian"),
        ("kk", "казахский", "Kazakh"),
        ("uz", "узбекский", "Uzbek"),
        ("ky", "киргизский", "Kyrgyz"),
        ("tg", "таджикский", "Tajik"),
        ("az", "азербайджанский", "Azerbaijani"),
        ("hy", "армянский", "Armenian"),
        ("ka", "грузинский", "Georgian"),
        ("tr", "турецкий", "Turkish"),
        ("ar", "арабский", "Arabic"),
        ("he", "иврит", "Hebrew"),
        ("fa", "персидский", "Persian"),
        ("hi", "хинди", "Hindi"),
        ("zh", "китайский", "Chinese"),
        ("ja", "японский", "Japanese"),
        ("ko", "корейский", "Korean"),
        ("vi", "вьетнамский", "Vietnamese"),
        ("th", "тайский", "Thai"),
        ("id", "индонезийский", "Indonesian"),
        ("el", "греческий", "Greek"),
        ("sr", "сербский", "Serbian"),
        ("bg", "болгарский", "Bulgarian"),
        ("fi", "финский", "Finnish"),
        ("sv", "шведский", "Swedish"),
    ] {
        languages.set_item(code, (local, english))?;
    }
    Ok((languages, PyFrozenSet::new(py, ["ar", "he", "fa"])?))
}

/// Для определения языка достаточно небольшого отрывка и восьми токенов ответа.
/// Остальные запросы идут потоком, параметры сэмплирования принимает только локальная модель.
#[pyfunction(signature=(conn, model, text, system, tuning=None))]
pub(super) fn translation_model_body<'py>(
    conn: &Obj<'py>,
    model: &Obj<'py>,
    text: &str,
    system: Option<&str>,
    tuning: Option<(Obj<'py>, usize)>,
) -> PyResult<Bound<'py, PyDict>> {
    let py = conn.py();
    let app = py.import("translate_text")?;
    let api_id = app
        .getattr("model_options")?
        .call_method1("api_id", (conn, "translate", model))?;
    let local = app
        .getattr("sections")?
        .call_method1("is_local", (conn, model, "translate"))?
        .is_truthy()?;
    if let Some(system) = system {
        if let Some((temperature, maximum)) = tuning {
            return translation_request(
                py,
                api_id.extract()?,
                system,
                text,
                &temperature,
                maximum,
                local,
            );
        }
        let body = translation_request(
            py,
            api_id.extract()?,
            system,
            text,
            0.2_f64.into_pyobject(py)?.as_any(),
            app.getattr("MAX_TOKENS")?.extract()?,
            local,
        )?;
        body.set_item("stream", true)?;
        Ok(body)
    } else {
        let end = text
            .char_indices()
            .nth(app.getattr("DETECT_CHARS")?.extract()?)
            .map_or(text.len(), |(i, _)| i);
        translation_request(
            py,
            api_id.extract()?,
            app.getattr("DETECT_PROMPT")?.extract()?,
            &text[..end],
            0_i32.into_pyobject(py)?.as_any(),
            8,
            local,
        )
    }
}

#[pyfunction]
pub(super) fn translation_detect_reply(reply: &Obj<'_>) -> PyResult<Option<String>> {
    if !reply.getattr("status_code")?.eq(200)? {
        return Ok(None);
    }
    let app = reply.py().import("translate_text")?;
    let body = app
        .getattr("upstream")?
        .call_method1("json_body", (reply,))?;
    translation_detected(&body, &app.getattr("LANGS")?)
}

#[pyfunction]
fn translation_replace_source(
    job: &Obj<'_>,
    source: &Obj<'_>,
    rows: &Bound<'_, PyList>,
) -> PyResult<()> {
    let db = job.py().import("state")?.getattr("DB")?;
    write(&db, false, || {
        translation_store_source(&db, &job.getattr("id")?, source, rows)
    })
}

// Дочернюю задачу отменяет либо сам пользователь, либо родительский раннер.
// Только в первом случае отмена завершает одну запись и сохраняет раннер.
#[pyclass(module = "studio_native._core")]
struct TranslationRequest {
    job: Py<PyAny>,
    task: Py<PyAny>,
}

#[pymethods]
impl TranslationRequest {
    #[new]
    fn new(job: &Obj<'_>, coro: &Obj<'_>) -> PyResult<Self> {
        let py = job.py();
        if job.getattr("cancel")?.is_truthy()? {
            coro.call_method0("close")?;
            return Err(PyErr::from_value(
                py.import("translate")?.call_method0("_Cancelled")?,
            ));
        }
        let task = py
            .import("asyncio")?
            .call_method1("ensure_future", (coro,))?;
        Ok(Self {
            job: job.clone().unbind(),
            task: task.unbind(),
        })
    }

    fn __enter__<'py>(&self, py: Python<'py>) -> PyResult<Obj<'py>> {
        let task = self.task.bind(py);
        self.job.bind(py).setattr("request", task)?;
        Ok(task.clone())
    }

    fn __exit__(&self, _ty: &Obj<'_>, error: &Obj<'_>, _tb: &Obj<'_>) -> PyResult<()> {
        let py = error.py();
        let job = self.job.bind(py);
        job.setattr("request", py.None())?;
        if !error.is_none() && job.getattr("cancel")?.is_truthy()? {
            let asyncio = py.import("asyncio")?;
            if error.is_instance(&asyncio.getattr("CancelledError")?)?
                && self.task.bind(py).call_method0("cancelled")?.is_truthy()?
                && !asyncio
                    .call_method0("current_task")?
                    .call_method0("cancelling")?
                    .is_truthy()?
            {
                return Err(PyErr::from_value(
                    py.import("translate")?.call_method0("_Cancelled")?,
                ));
            }
        }
        Ok(())
    }

    fn __traverse__(&self, visit: PyVisit<'_>) -> Result<(), PyTraverseError> {
        visit.call(&self.job)?;
        visit.call(&self.task)
    }
}

#[pyfunction]
pub(super) fn translation_save_preferences(
    db: &Obj<'_>,
    uid: i64,
    body: &Obj<'_>,
) -> PyResult<usize> {
    let py = db.py();
    match write(db, false, || translation_preferences_write(db, uid, body)) {
        Err(e) if e.is_instance_of::<PyValueError>(py) => fail(
            &py.import("translate")?.getattr("HTTPException")?,
            422,
            "glossary",
            e.value(py).str()?.extract()?,
        ),
        other => other,
    }
}

#[pyfunction]
pub(super) fn translation_trash_record(db: &Obj<'_>, uid: i64, tid: &Obj<'_>) -> PyResult<()> {
    let app = db.py().import("translate")?;
    let row = app.call_method1("_row", (uid, tid))?;
    if !app.getattr("TERMINAL")?.contains(row.get_item("state")?)? {
        return fail(
            &app.getattr("HTTPException")?,
            409,
            "running",
            "сначала остановите",
        );
    }
    write(db, false, || {
        translation_discard(db, &row, &app.getattr("clock")?.call_method0("NOW")?)
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<TranslationExport>()?;
    m.add_class::<TranslationRequest>()?;
    m.add_function(wrap_pyfunction!(translation_catalog, m)?)?;
    m.add_function(wrap_pyfunction!(translation_model_body, m)?)?;
    m.add_function(wrap_pyfunction!(translation_detect_reply, m)?)?;
    m.add_function(wrap_pyfunction!(translation_replace_source, m)?)?;
    m.add_function(wrap_pyfunction!(translation_save_preferences, m)?)?;
    m.add_function(wrap_pyfunction!(translation_trash_record, m)?)?;
    Ok(())
}
