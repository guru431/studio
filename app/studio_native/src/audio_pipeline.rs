//! Подготовка аудиозаданий, перенос звука через ограниченные потоки и тайминг реплик.
use crate::audio_jobs::check_audio_job;
use crate::media::{audio_plan, voiceover};
use crate::narration::asr_language;
use crate::subtitles::render_srt;
use crate::text::space;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type Cue = (u64, u64, String);
type Dictation<'py> = (Option<Value<'py>>, Option<u64>, Option<Value<'py>>);
type Command<'py> = (Vec<String>, Option<String>, Option<Value<'py>>);

#[pyfunction]
pub fn dictation_fields<'py>(
    fields: &Dict<'py>,
    languages: &Value<'py>,
) -> PyResult<Dictation<'py>> {
    let lang = fields.call_method1("get", ("language",))?;
    let language = asr_language(&lang, languages)
        .map_err(|_| PyValueError::new_err("язык ввода — Авто, русский или английский"))?;
    let dialog = fields.call_method1("get", ("connection_id",))?;
    let dialog = if dialog.is_truthy()? {
        let d = dialog.extract::<&str>()?;
        if d.len() > 18 || !d.bytes().all(|b| b.is_ascii_digit()) {
            return Err(PyValueError::new_err("подключение диалога — число"));
        }
        d.parse::<u64>().ok()
    } else {
        None
    };
    let chat = fields
        .get_item("chat_id")?
        .filter(|v| v.is_truthy().unwrap_or(false));
    Ok((language, dialog, chat))
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub fn audio_command<'py>(
    binary: &str,
    operation: &str,
    sources: &Value<'py>,
    destination: &Value<'py>,
    timing: (Option<f64>, Option<f64>),
    speed: &Value<'py>,
    options: &Dict<'py>,
    exports: &Dict<'py>,
) -> PyResult<Command<'py>> {
    let mut paths = Vec::new();
    for (i, p) in sources.try_iter()?.enumerate() {
        let path = p?;
        paths.push(if operation == "dub" && i == 1 {
            path.call_method0("as_posix")?.extract::<String>()?
        } else {
            path.str()?.extract()?
        });
    }
    let output = destination.str()?;
    if operation == "dub" {
        return Ok((
            voiceover(binary, paths, output.extract()?, options)?,
            None,
            None,
        ));
    }
    let listing = if matches!(operation, "concat" | "concat_video") {
        Some(destination.call_method1("with_suffix", (".txt",))?)
    } else {
        None
    };
    let manifest = listing
        .as_ref()
        .map(|p| p.str()?.extract::<String>())
        .transpose()?;
    let codec = match operation.strip_prefix("speech-") {
        Some(key) => exports
            .as_any()
            .get_item(key)?
            .get_item(0)?
            .extract::<String>()?,
        None => String::new(),
    };
    let (argv, text) = audio_plan(
        binary,
        operation,
        paths,
        output.extract()?,
        timing,
        (speed.str()?.extract()?, &codec),
        manifest.as_deref(),
    )?;
    Ok((argv, text, listing))
}

#[pyfunction]
pub fn audio_job_files(
    name: &Value<'_>,
    operation: &Value<'_>,
    count: &Value<'_>,
    options: &Value<'_>,
    types: &Dict<'_>,
    maximum: usize,
) -> PyResult<(Vec<String>, Option<String>)> {
    check_audio_job(name, operation, count, options, types, maximum)?;
    let names = (0..count.extract::<usize>()?)
        .map(|i| i.to_string())
        .collect();
    let ext = types.as_any().get_item(operation)?;
    let output = ext.is_truthy()?.then(|| format!("result.{ext}"));
    Ok((names, output))
}

#[pyfunction]
pub fn audio_copy(
    read: &Value<'_>,
    write: &Value<'_>,
    mut remaining: u64,
) -> PyResult<Option<u64>> {
    loop {
        let block = read.call1((remaining.saturating_add(1).min(1 << 20),))?;
        let size = block.len()? as u64;
        if size == 0 {
            return Ok(Some(remaining));
        }
        let Some(left) = remaining.checked_sub(size) else {
            return Ok(None);
        };
        write.call1((block,))?;
        remaining = left;
    }
}

#[pyfunction]
pub fn voice_probe(text: &Value<'_>, limit: usize) -> PyResult<Option<String>> {
    let normalized = text
        .py()
        .import("unicodedata")?
        .call_method1("normalize", ("NFC", text))?;
    let phrase = normalized
        .extract::<&str>()?
        .split(space)
        .filter(|s| !s.is_empty())
        .collect::<Vec<_>>()
        .join(" ");
    Ok((!phrase.is_empty() && phrase.chars().count() <= limit).then_some(phrase))
}

#[pyfunction]
pub fn speech_sample_fields<'py>(
    text: &str,
    opts: &Dict<'py>,
    languages: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let language = opts.call_method1("get", ("voice_language", "auto"))?;
    if !languages.contains(&language)? || !(1..=500).contains(&text.chars().count()) {
        return Err(PyValueError::new_err(
            "Выберите язык и введите до 500 знаков",
        ));
    }
    Ok(obj!(opts.py(),"text"=>text,"language"=>language))
}

#[pyfunction]
pub fn dub_settings(mode: &str, mix: &str, volume: f64) -> bool {
    matches!(mode, "timed" | "samples" | "vot")
        && matches!(mix, "mix" | "replace" | "add")
        && (0.0..=1.0).contains(&volume)
}

#[pyfunction]
pub fn dub_captions<'py>(
    py: Python<'py>,
    mut russian: Vec<Cue>,
    original: Vec<Cue>,
) -> PyResult<(String, Bound<'py, PyList>)> {
    let downloads = PyList::new(
        py,
        [
            ("ru.srt", render_srt(russian.clone()).into_bytes()),
            ("original.srt", render_srt(original).into_bytes()),
        ],
    )?;
    if let Some(first) = russian.first_mut() {
        first.2.insert_str(0, "Синтез речи\n");
    } else {
        return Err(pyo3::exceptions::PyIndexError::new_err(
            "list index out of range",
        ));
    }
    Ok((render_srt(russian), downloads))
}

pub(super) fn dub_sample(start: u64, end: u64, mode: &str) -> Option<f64> {
    let span = end.saturating_sub(start) as f64 / 1000.;
    (mode == "samples" && (4.5..=15.).contains(&span)).then_some(span)
}

#[pyfunction]
pub fn dub_plan<'py>(
    cues: Vec<Cue>,
    original: &Bound<'py, PyList>,
    mode: &str,
) -> PyResult<Bound<'py, PyList>> {
    let plan = PyList::empty(original.py());
    for (i, (start, end, text)) in cues.into_iter().enumerate() {
        let sample = dub_sample(start, end, mode);
        let next = if i + 1 < original.len() {
            Some(original.get_item(i + 1)?.get_item(0)?)
        } else {
            None
        };
        plan.append((start, end, text, sample, next))?;
    }
    Ok(plan)
}
