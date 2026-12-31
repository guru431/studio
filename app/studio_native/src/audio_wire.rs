//! Пакеты аудиоворкера, параметры диктовки и внутренних инструментов.
use crate::agent_json::{json_bytes, json_decode};
use crate::audio_pipeline::audio_job_files;
use crate::binary::{base64_data, base64_text};
use crate::wire::{mp3_header, mp3_offset};
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyBytes};
use pyo3::types::{PyDict, PyList};

type Value<'py> = Bound<'py, PyAny>;
type List<'py> = Bound<'py, PyList>;
type Dict<'py> = Bound<'py, PyDict>;

#[pyfunction]
fn audio_operations<'py>(exports: &Value<'py>) -> PyResult<Dict<'py>> {
    let py = exports.py();
    let types = obj!(py, "probe"=>py.None(),"compress"=>"mp3","cut"=>"mp3","wav"=>"wav","join"=>"mp3","concat"=>"mp3");
    for extension in exports.try_iter()? {
        let extension = extension?;
        types.set_item(format!("speech-{extension}"), extension)?;
    }
    types.set_item("last_frame", "png")?;
    types.set_item("concat_video", "mp4")?;
    types.set_item("dub", "mp4")?;
    types.set_item("video_check", py.None())?;
    types.set_item("original_voice", "mp3")?;
    types.set_item("vot_voice", "wav")?;
    Ok(types)
}

#[pyfunction]
pub(super) fn audio_packet<'py>(
    name: &Value<'py>,
    operation: &Value<'py>,
    count: usize,
    options: &Value<'py>,
) -> PyResult<Bound<'py, PyBytes>> {
    let py = name.py();
    let body = (name, operation, count, options).into_bound_py_any(py)?;
    let raw = json_bytes(&body, true, false, None, true)?;
    let bytes = raw.as_bytes();
    PyBytes::new_with(py, bytes.len() + 1, |out| {
        out[..bytes.len()].copy_from_slice(bytes);
        out[bytes.len()] = b'\n';
        Ok(())
    })
}

#[pyfunction]
pub(super) fn audio_job_plan<'py>(
    root: &Value<'py>,
    message: &Value<'py>,
    types: &Dict<'py>,
    maximum: usize,
) -> PyResult<Value<'py>> {
    let py = root.py();
    let request = json_decode(message)?;
    let fields = request.try_iter()?.collect::<PyResult<Vec<_>>>()?;
    let [name, operation, count, options] = fields.as_slice() else {
        return Err(PyValueError::new_err("audio packet"));
    };
    let (names, output) = audio_job_files(name, operation, count, options, types, maximum)?;
    let folder = root.call_method1("joinpath", (name,))?;
    let inputs = PyList::empty(py);
    for part in names {
        inputs.append(folder.call_method1("joinpath", (part,))?)?;
    }
    let destination = output
        .map(|name| folder.call_method1("joinpath", (name,)))
        .transpose()?;
    (folder, operation, inputs, destination, options).into_bound_py_any(py)
}

#[pyfunction]
fn audio_sandbox<'py>(
    executable: &Value<'py>,
    sandbox: &Value<'py>,
    folder: &Value<'py>,
    binary: &Value<'py>,
    argv: &List<'py>,
) -> PyResult<List<'py>> {
    let args = PyList::empty(executable.py());
    args.append(executable)?;
    args.append(sandbox.str()?)?;
    args.append(folder.str()?)?;
    args.append("--audio")?;
    args.append(binary)?;
    args.call_method1("extend", (argv.get_slice(1, argv.len()),))?;
    Ok(args)
}

#[pyfunction]
fn audio_mp3_format(stream: &Value<'_>) -> PyResult<Option<(u8, u8, u8, bool)>> {
    let tag = stream.call_method1("read", (10,))?;
    stream.call_method1("seek", (mp3_offset(tag.extract()?),))?;
    Ok(mp3_header(stream.call_method1("read", (4096,))?.extract()?))
}

#[pyfunction]
pub(super) fn sample_service<'py>(
    kind: &str,
    env: &Value<'py>,
) -> PyResult<(Value<'py>, Dict<'py>)> {
    let prefix = if kind == "speech" {
        "STUDIO_SAMPLE_TTS"
    } else {
        "STUDIO_REACTOR"
    };
    let base = env
        .call_method1("get", (format!("{prefix}_URL"), ""))?
        .call_method1("rstrip", ("/",))?;
    let token = env
        .call_method1("get", (format!("{prefix}_TOKEN"), ""))?
        .call_method0("strip")?;
    if base.is_truthy()?
        && (!base
            .call_method1("startswith", ("https://",))?
            .is_truthy()?
            || base.contains("?")?
            || base.contains("#")?)
    {
        return Err(PyValueError::new_err(()));
    }
    let auth = if token.is_truthy()? {
        Some(format!("Bearer {}", token.extract::<&str>()?))
    } else {
        None
    };
    Ok((
        base,
        obj!(env.py(),"keyless"=>auth.is_none(),"auth"=>auth,"timeout"=>120),
    ))
}

#[pyfunction]
pub(super) fn sample_voice_payload<'py>(
    item: &Dict<'py>,
    sample: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let py = item.py();
    item.set_item("ref_audio", base64_text(sample)?)?;
    Ok(obj!(py,"items"=>PyList::new(py,[item])?,"mode"=>"xvec","score"=>false))
}

#[pyfunction]
pub(super) fn sample_voice_response<'py>(result: &Value<'py>) -> PyResult<Bound<'py, PyBytes>> {
    let items = result.get_item("items")?;
    if items.len()? != 1 {
        return Err(PyValueError::new_err("audio items"));
    }
    base64_data(&items.get_item(0)?.get_item("audio")?)
}

#[pyfunction]
pub(super) fn sample_face_request<'py>(
    name: &Value<'py>,
    data: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let py = name.py();
    let fields = obj!(py,"overwrite"=>"false");
    let files = obj!(py,"image"=>(name,data,"image/png"));
    Ok(obj!(py,"method"=>"POST","data"=>fields,"files"=>files))
}

#[pyfunction]
pub(super) fn sample_face_saved(saved: &Dict<'_>, name: &Value<'_>) -> PyResult<bool> {
    Ok(saved.call_method1("get", ("name",))?.eq(name)?
        && !saved.call_method1("get", ("subfolder",))?.is_truthy()?)
}

#[pyfunction]
pub(super) fn sample_image_changed(
    out: &Value<'_>,
    target: &Value<'_>,
    difference: &Value<'_>,
) -> PyResult<bool> {
    Ok(out.call_method0("getbbox")?.is_truthy()?
        && out.getattr("size")?.eq(target.getattr("size")?)?
        && difference
            .call1((out, target))?
            .call_method0("getbbox")?
            .is_truthy()?)
}

#[pyfunction]
pub(super) fn sample_target(action: &str, opts: &Dict<'_>) -> PyResult<Option<&'static str>> {
    let confirmed = opts
        .get_item("confirmed")?
        .is_some_and(|v| v.is(PyBool::new(opts.py(), true)));
    Ok(confirmed.then_some(if action == "voice-sample" {
        "speech"
    } else {
        "photo"
    }))
}

#[pyfunction]
pub(super) fn speech_audio_valid(content: &Value<'_>, headers: &Value<'_>) -> PyResult<bool> {
    Ok(content.is_truthy()?
        && !headers
            .call_method1("get", ("content-type", ""))?
            .call_method1("startswith", ("application/json",))?
            .is_truthy()?)
}

#[pyfunction]
pub(super) fn dub_locked(restricted: &Value<'_>, dubbing: bool) -> PyResult<bool> {
    Ok(restricted.contains("transcribe")?
        || (dubbing
            && (restricted.contains("media")?
                || restricted.contains("speech")?
                || restricted.contains("translate")?)))
}

#[pyfunction]
pub(super) fn dub_target_matches(
    conn: &Value<'_>,
    model: &Value<'_>,
    target: &Value<'_>,
) -> PyResult<bool> {
    Ok(conn.getattr("proxied")?.is_truthy()?
        && target.eq((conn.getattr("id")?, model, conn.getattr("base_url")?))?)
}

#[pyfunction]
pub(super) fn asr_release(
    conn: &Value<'_>,
    model: &Value<'_>,
    options: &Value<'_>,
    dictation: bool,
) -> PyResult<bool> {
    if dictation && !conn.getattr("kind")?.eq("srvllm")? {
        return Ok(false);
    }
    let kind = if dictation { "dictation" } else { "transcribe" };
    Ok(!options
        .call1((conn, kind, model))?
        .call_method1("get", ("format",))?
        .eq("asr_lite")?)
}

#[pyfunction]
pub(super) fn audio_input_error<'py>(error: &Value<'py>) -> PyResult<(u16, Dict<'py>)> {
    let status = error.getattr("status")?.extract::<u16>()?;
    let code = if status == 415 { "format" } else { "audio" };
    Ok((
        status,
        obj!(error.py(),"code"=>code,"message"=>error.str()?),
    ))
}

#[pyfunction]
pub(super) fn dictation_error<'py>(kind: &str, budget: &Value<'py>) -> PyResult<(u16, Dict<'py>)> {
    let (status, code, message) = match kind {
        "timeout" => (
            504,
            "timeout",
            format!("не успел распознать за {budget} с — попробуйте ещё раз, запись покороче"),
        ),
        "card" => (
            504,
            "busy",
            format!("карта занята дольше {budget} с — попробуйте ещё раз позже"),
        ),
        _ => (
            503,
            "busy",
            "модель голосового ввода занята — попробуйте ещё раз".to_owned(),
        ),
    };
    Ok((status, obj!(budget.py(),"code"=>code,"message"=>message)))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(audio_operations, m)?)?;
    m.add_function(wrap_pyfunction!(audio_packet, m)?)?;
    m.add_function(wrap_pyfunction!(audio_job_plan, m)?)?;
    m.add_function(wrap_pyfunction!(audio_sandbox, m)?)?;
    m.add_function(wrap_pyfunction!(audio_mp3_format, m)?)?;
    m.add_function(wrap_pyfunction!(sample_service, m)?)?;
    m.add_function(wrap_pyfunction!(sample_voice_payload, m)?)?;
    m.add_function(wrap_pyfunction!(sample_voice_response, m)?)?;
    m.add_function(wrap_pyfunction!(sample_face_request, m)?)?;
    m.add_function(wrap_pyfunction!(sample_face_saved, m)?)?;
    m.add_function(wrap_pyfunction!(sample_image_changed, m)?)?;
    m.add_function(wrap_pyfunction!(sample_target, m)?)?;
    m.add_function(wrap_pyfunction!(speech_audio_valid, m)?)?;
    m.add_function(wrap_pyfunction!(dub_locked, m)?)?;
    m.add_function(wrap_pyfunction!(dub_target_matches, m)?)?;
    m.add_function(wrap_pyfunction!(asr_release, m)?)?;
    m.add_function(wrap_pyfunction!(audio_input_error, m)?)?;
    m.add_function(wrap_pyfunction!(dictation_error, m)?)?;
    Ok(())
}
