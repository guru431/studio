//! Формы распознавания и генерации видео. Отбор по учётке и запросы выполняет сервер.
use crate::schema::{at, is, string};
use crate::text::trim;
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyInt, PyList, PyString};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type Plan<'py> = (&'static str, Dict<'py>, Option<Dict<'py>>);

fn api_id(model: &str, option: &Value<'_>) -> String {
    at(option, &["api_id"])
        .and_then(string)
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| model.to_owned())
}

#[pyfunction]
pub fn diarizes(kind: &str, s06: bool, model: &str, option: &Value<'_>) -> bool {
    s06 || if kind == "srvllm" {
        !is(option, &["format"], "asr_lite")
    } else {
        api_id(model, option).contains("-diarize")
    }
}

#[pyfunction]
pub fn asr_plan<'py>(
    kind: &str,
    s06: bool,
    model: &str,
    option: &Value<'py>,
    language: Option<&str>,
    dictation: bool,
    query: &Dict<'py>,
) -> PyResult<Plan<'py>> {
    let py = option.py();
    let id = api_id(model, option);
    let add_language = |fields: &Dict<'_>| -> PyResult<()> {
        if let Some(lang) = language.filter(|s| !s.is_empty()) {
            fields.set_item("language", lang)?;
        }
        Ok(())
    };
    if s06 {
        let fields = obj!(py, "model" => id);
        add_language(&fields)?;
        fields.set_item("diarize", if dictation { "false" } else { "true" })?;
        return Ok(("/speech/transcriptions", fields, None));
    }
    if kind == "srvllm" {
        if is(option, &["format"], "asr_lite") {
            if !matches!(language, None | Some("ru"))
                && at(option, &["capabilities"])
                    .map(|v| v.contains("dictation_ru"))
                    .transpose()?
                    .unwrap_or(false)
            {
                return Err(PyValueError::new_err(
                    "Модель распознаёт только русский язык",
                ));
            }
            return Ok((
                "/speech/lite/transcriptions",
                obj!(py, "model" => id, "response_format" => "json"),
                None,
            ));
        }
        if dictation {
            let fields = obj!(py, "model" => id);
            add_language(&fields)?;
            fields.set_item("response_format", "json")?;
            return Ok(("/speech/transcriptions", fields, None));
        }
        let fields = PyDict::new(py);
        add_language(&fields)?;
        fields.update(query.as_mapping())?;
        fields.set_item("model", id)?;
        return Ok(("/speech/asr", fields, None));
    }
    let plain = obj!(py, "model" => &id, "response_format" => "json");
    add_language(&plain)?;
    if dictation {
        return Ok(("/audio/transcriptions", plain, None));
    }
    let fields = obj!(py, "model" => &id);
    if id.contains("-diarize") {
        fields.set_item("response_format", "diarized_json")?;
        fields.set_item("chunking_strategy", "auto")?;
    } else {
        fields.set_item("response_format", "verbose_json")?;
    }
    add_language(&fields)?;
    Ok(("/audio/transcriptions", fields, Some(plain)))
}

#[pyfunction]
pub fn tts_plan<'py>(
    sample: bool,
    model: &str,
    option: &Dict<'py>,
    text: &Value<'py>,
    voice: &Value<'py>,
    language: &str,
) -> PyResult<(String, Dict<'py>, &'static str)> {
    let py = option.py();
    if sample {
        let route = at(option, &["route"])
            .and_then(string)
            .ok_or_else(|| PyValueError::new_err("для модели озвучки не задан путь API"))?;
        let fields =
            obj!(py, "text" => text, "language" => language, "ref_text" => voice.get_item(1)?);
        return Ok((route, fields, "audio/wav"));
    }
    let (format, mime) = if is(option, &["format"], "named_wav") {
        ("wav", "audio/wav")
    } else {
        ("mp3", "audio/mpeg")
    };
    let fields = obj!(py, "model" => api_id(model, option), "input" => text,
                      "voice" => voice, "response_format" => format);
    Ok(("/audio/speech".to_owned(), fields, mime))
}

#[pyfunction]
pub fn video_form<'py>(
    model: &Value<'py>,
    seconds: &Value<'py>,
    quality: &Value<'py>,
    smooth: bool,
    seed: &Value<'py>,
    prompt: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let form = obj!(model.py(), "model" => model, "seconds" => seconds.str()?, "quality" => quality,
        "smooth" => if smooth { "true" } else { "false" }, "seed" => seed.str()?);
    if prompt.is_truthy()? {
        form.set_item("prompt", prompt)?;
    }
    Ok(form)
}

#[pyfunction]
pub fn video_identifier(value: &Value<'_>) -> bool {
    value
        .extract::<&str>()
        .ok()
        .and_then(|s| s.strip_prefix("video_"))
        .is_some_and(|s| {
            s.len() == 24
                && s.bytes()
                    .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
        })
}

#[pyfunction]
pub fn video_candidates<'py>(
    data: &Bound<'py, PyList>,
    form: &Dict<'py>,
    earliest: f64,
) -> PyResult<Vec<Dict<'py>>> {
    let py = data.py();
    let mut found = Vec::new();
    let smooth = form.as_any().get_item("smooth")?.eq("true")?;
    let seed = form.as_any().get_item("seed")?;
    let seconds = form.as_any().get_item("seconds")?;
    let quality = form.as_any().get_item("quality")?;
    for item in data {
        let Ok(row) = item.cast_into::<PyDict>() else {
            continue;
        };
        let value = |key| -> PyResult<Value<'py>> {
            Ok(row
                .get_item(key)?
                .unwrap_or_else(|| py.None().into_bound(py)))
        };
        if !video_identifier(&value("id")?)
            || !seed.eq(value("seed")?.str()?)?
            || !seconds.eq(value("seconds")?.str()?)?
            || (row.contains("model")? && !value("model")?.eq(form.get_item("model")?)?)
            || !value("quality")?.eq(&quality)?
            || !value("smooth")?.is(PyBool::new(py, smooth))
        {
            continue;
        }
        let given = value("prompt_source")?.eq("given")?;
        if let Some(prompt) = form.get_item("prompt")? {
            if !given || !value("prompt")?.eq(prompt)? {
                continue;
            }
        } else if given {
            continue;
        }
        let created = value("created_at")?;
        let recent = if created.is_exact_instance_of::<PyInt>() {
            created.ge(earliest)?
        } else {
            0. >= earliest
        };
        if recent {
            found.push(row);
        }
    }
    Ok(found)
}

#[pyfunction]
pub fn video_initial<'py>(
    answer: &Dict<'py>,
    active: &Value<'py>,
    seed: &Value<'py>,
) -> PyResult<Value<'py>> {
    let py = answer.py();
    let mut status = answer
        .get_item("status")?
        .unwrap_or_else(|| py.None().into_bound(py));
    if !active.contains(&status)? {
        status = PyString::new(py, "queued").into_any();
    }
    let integer = |key| -> PyResult<_> {
        Ok(answer
            .get_item(key)?
            .filter(|v| v.is_exact_instance_of::<PyInt>()))
    };
    let text = |key| -> PyResult<_> {
        Ok(answer
            .get_item(key)?
            .filter(|v| v.extract::<&str>().is_ok_and(|s| !trim(s).is_empty())))
    };
    let progress = match integer("progress")? {
        Some(v) if v.gt(100)? => 100,
        Some(v) if v.gt(0)? => v.extract::<i32>()?,
        _ => 0,
    };
    let detail = text("detail")?.unwrap_or_else(|| PyString::new(py, "в очереди").into_any());
    (
        status,
        progress,
        detail,
        text("prompt_source")?,
        integer("seed")?.unwrap_or_else(|| seed.clone()),
    )
        .into_bound_py_any(py)
}
