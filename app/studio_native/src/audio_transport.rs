//! Упаковка запросов и ответов ASR и TTS, режимы обработки звука и дубляжа.
use crate::audio_jobs::dub_line;
use crate::media_gateway::{asr_plan, tts_plan};
use crate::speech::{labeled_segments, speech_segments, srt_segments};
use crate::text::trim;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList, PyString};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Asr<'py> = (
    &'static str,
    String,
    Value<'py>,
    Dict<'py>,
    Option<Dict<'py>>,
);
type Tts<'py> = (String, Value<'py>, Dict<'py>, &'static str);
type DubUpload<'py> = (Value<'py>, Value<'py>, f64);

fn append_query(url: &mut String, field: &Value<'_>) -> PyResult<()> {
    const HEX: &[u8] = b"0123456789ABCDEF";
    let text;
    let bytes = if let Ok(bytes) = field.cast::<PyBytes>() {
        bytes.as_bytes()
    } else {
        text = field.str()?;
        text.extract::<&str>()?.as_bytes()
    };
    for &byte in bytes {
        match byte {
            b' ' => url.push('+'),
            b'-' | b'_' | b'.' | b'~' | b'0'..=b'9' | b'A'..=b'Z' | b'a'..=b'z' => {
                url.push(byte as char)
            }
            _ => {
                url.push('%');
                url.push(HEX[(byte >> 4) as usize] as char);
                url.push(HEX[(byte & 15) as usize] as char);
            }
        }
    }
    Ok(())
}

#[allow(clippy::too_many_arguments)]
#[pyfunction]
pub(super) fn asr_request<'py>(
    conn: &Value<'py>,
    model: &str,
    option: &Value<'py>,
    language: Option<&str>,
    dictation: bool,
    query: &Dict<'py>,
    audio: &Value<'py>,
    timeouts: (Value<'py>, Value<'py>, Value<'py>),
) -> PyResult<Asr<'py>> {
    let py = conn.py();
    let (path, fields, retry) = asr_plan(
        conn.getattr("kind")?.extract()?,
        conn.getattr("s06")?.extract()?,
        model,
        option,
        language,
        dictation,
        query,
    )?;
    let mut url = format!("{}{path}", conn.getattr("base_url")?);
    let (normal, lite, external) = timeouts;
    if path == "/speech/asr" {
        for (i, (key, value)) in fields.iter().enumerate() {
            url.push(if i == 0 { '?' } else { '&' });
            append_query(&mut url, &key)?;
            url.push('=');
            append_query(&mut url, &value)?;
        }
        let files = obj!(py,"audio_file"=>audio);
        return Ok((path, url, normal, obj!(py,"files"=>files), None));
    }
    let timeout = match path {
        "/speech/lite/transcriptions" => lite,
        "/audio/transcriptions" => external,
        _ => normal,
    };
    let files = obj!(py,"file"=>audio);
    let request = obj!(py,"data"=>fields,"files"=>&files);
    let fallback = if let Some(retry) = retry {
        Some(obj!(py,"data"=>retry,"files"=>files))
    } else {
        None
    };
    Ok((path, url, timeout, request, fallback))
}

#[pyfunction]
pub(super) fn asr_result<'py>(
    body: &Dict<'py>,
    path: &str,
    dictation: bool,
    segment: &Value<'py>,
) -> PyResult<Value<'py>> {
    let py = body.py();
    let parsed = if dictation || path == "/speech/lite/transcriptions" {
        let text = body.get_item("text")?;
        let text = text
            .as_ref()
            .and_then(|v| v.extract::<&str>().ok())
            .map(trim)
            .unwrap_or_default();
        if dictation {
            return Ok(PyString::new(py, text).into_any());
        }
        speech_segments(&obj!(py,"text"=>text))?
    } else {
        speech_segments(body)?
    };
    let rows = PyList::empty(py);
    for row in parsed {
        rows.append(segment.call1(row)?)?;
    }
    Ok(rows.into_any())
}

#[pyfunction]
fn asr_text_segments<'py>(text: &str, srt: bool, segment: &Value<'py>) -> PyResult<List<'py>> {
    let py = segment.py();
    let parsed = py.detach(|| {
        if srt {
            srt_segments(text)
        } else {
            labeled_segments(text)
        }
    });
    let rows = PyList::empty(py);
    for row in parsed {
        rows.append(segment.call1(row)?)?;
    }
    Ok(rows)
}

#[pyfunction]
pub(super) fn tts_request<'py>(
    conn: &Value<'py>,
    model: &str,
    option: &Dict<'py>,
    text: &Value<'py>,
    voice: &Value<'py>,
    language: &str,
    timeouts: (Value<'py>, Value<'py>),
) -> PyResult<Tts<'py>> {
    let py = conn.py();
    let sample = conn.getattr("kind")?.eq("srvllm")?;
    let (route, fields, mime) = tts_plan(sample, model, option, text, voice, language)?;
    let url = format!("{}{route}", conn.getattr("base_url")?);
    if sample {
        let files = obj!(py,"ref_audio"=>("voice.wav",voice.get_item(0)?,"audio/wav"));
        return Ok((
            url,
            timeouts.0,
            obj!(py,"data"=>fields,"files"=>files),
            mime,
        ));
    }
    Ok((url, timeouts.1, obj!(py,"json"=>fields), mime))
}

#[pyfunction]
fn audio_environment<'py>(environ: &Value<'py>, windows: bool) -> PyResult<Dict<'py>> {
    let path = environ.call_method1("get", ("PATH", "/usr/local/bin:/usr/bin:/bin"))?;
    let out = obj!(environ.py(),"PATH"=>path,"LANG"=>"C.UTF-8","HOME"=>"/nonexistent");
    if windows {
        out.set_item(
            "SYSTEMROOT",
            environ.call_method1("get", ("SYSTEMROOT", r"C:\Windows"))?,
        )?;
    }
    Ok(out)
}

#[pyfunction]
fn audio_sources(
    count: usize,
    sizes: &Value<'_>,
    parts_max: usize,
    size_max: u64,
) -> PyResult<bool> {
    if count == 0 || count > parts_max {
        return Ok(false);
    }
    let mut total = 0u128;
    for size in sizes.try_iter()? {
        total += u128::from(size?.extract::<u64>()?);
    }
    Ok(total <= u128::from(size_max))
}

#[pyfunction]
fn audio_compatible(formats: &Value<'_>) -> PyResult<bool> {
    let mut first: Option<Value> = None;
    let mut compatible = true;
    for item in formats.try_iter()? {
        let item = item?;
        if let Some(first) = first.as_ref() {
            compatible &= first.eq(&item)?;
        } else {
            compatible = !item.is_none();
            first = Some(item);
        }
    }
    Ok(first.is_some() && compatible)
}

#[pyfunction]
pub(super) fn dub_translation(
    text: &str,
    duration: u64,
    limit: usize,
    render: &Value<'_>,
) -> PyResult<(String, Option<String>, Option<String>)> {
    let (text, maximum) = dub_line(text, duration, limit);
    if let Some(maximum) = maximum {
        let shortening = render.call1(("dub_shorten_system",))?;
        let len = text.chars().count();
        let kwargs = obj!(render.py(),"length"=>len,"max_chars"=>maximum,"text"=>&text);
        let task = render.call(("dub_shorten_task",), Some(&kwargs))?;
        if len > maximum && (shortening.is_truthy()? || task.is_truthy()?) {
            let task = if task.is_truthy()? {
                task.extract()?
            } else {
                format!("Сократи до {maximum} знаков без потери смысла.\n{text}")
            };
            let system = if shortening.is_truthy()? {
                shortening.extract()?
            } else {
                "Верни только сокращённую реплику.".to_owned()
            };
            return Ok((text, Some(task), Some(system)));
        }
    }
    Ok((text, None, None))
}

#[pyfunction]
pub(super) fn dub_upload<'py>(headers: &Value<'py>, mcp: bool) -> PyResult<Option<DubUpload<'py>>> {
    let py = headers.py();
    let mode = headers.call_method1("get", ("x-studio-dub",))?;
    if !mode.is_truthy()? {
        return Ok(None);
    }
    if mcp
        || !headers
            .call_method1("get", ("x-studio-confirmed",))?
            .eq("1")?
    {
        return Err(PyValueError::new_err(()));
    }
    let raw = headers.call_method1("get", ("x-studio-volume", "0.3"))?;
    let volume = py
        .get_type::<pyo3::types::PyFloat>()
        .call1((raw,))
        .map_err(|e| {
            if e.is_instance_of::<PyValueError>(py) {
                PyValueError::new_err(())
            } else {
                e
            }
        })?;
    Ok(Some((
        mode,
        headers.call_method1("get", ("x-studio-mix", "mix"))?,
        volume.extract()?,
    )))
}

#[pyfunction]
pub(super) fn dub_parameters<'py>(
    duration: f64,
    options: &Value<'py>,
    vot: bool,
    timings: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let millis = (duration * 1000.).round_ties_even() as i64;
    let cues = if vot {
        PyList::new(options.py(), [vec![0, millis, 1]])?.into_any()
    } else {
        timings.clone()
    };
    Ok(
        obj!(options.py(),"cues"=>cues,"duration"=>millis,"mix"=>options.get_item("mix")?,"volume"=>options.get_item("volume")?),
    )
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(asr_request, m)?)?;
    m.add_function(wrap_pyfunction!(asr_result, m)?)?;
    m.add_function(wrap_pyfunction!(asr_text_segments, m)?)?;
    m.add_function(wrap_pyfunction!(tts_request, m)?)?;
    m.add_function(wrap_pyfunction!(audio_environment, m)?)?;
    m.add_function(wrap_pyfunction!(audio_sources, m)?)?;
    m.add_function(wrap_pyfunction!(audio_compatible, m)?)?;
    m.add_function(wrap_pyfunction!(dub_translation, m)?)?;
    m.add_function(wrap_pyfunction!(dub_upload, m)?)?;
    m.add_function(wrap_pyfunction!(dub_parameters, m)?)?;
    Ok(())
}
