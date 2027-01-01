//! Политика действий галереи, ответы шлюза и передача результата на расшифровку.
use crate::{
    audio_pipeline::speech_sample_fields,
    file_api::face_output,
    gallery_state::photo_accept_text,
    gallery_updates::photo_move_to_trash,
    photo_delivery::{photo_text_request, photo_transport},
    speech_records::transcript_stem,
    sqlite::Obj as V,
};
use pyo3::exceptions::{PyFileNotFoundError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::PyDict;
type D<'py> = Bound<'py, PyDict>;
type Triple<'py> = (V<'py>, V<'py>, V<'py>);
type Quad<'py> = (V<'py>, V<'py>, V<'py>, V<'py>);
type Recording<'py> = (V<'py>, V<'py>, V<'py>, V<'py>, V<'py>, V<'py>);

#[pyfunction]
pub(super) fn photo_cancel_series<'py>(
    uid: i64,
    ident: &V<'py>,
    jobs: &V<'py>,
    prune: &V<'py>,
    row: &V<'py>,
    cancel: &V<'py>,
) -> PyResult<D<'py>> {
    prune.call0()?;
    let py = jobs.py();
    let job = jobs.call_method1("get", (ident,))?;
    if job.is_none() || !job.getattr("user_id")?.eq(uid)? {
        return Ok(obj!(py,"state"=>row.call1((uid,ident))?.get_item("state")?));
    }
    let series = job.getattr("series")?;
    if series.is_truthy()? {
        for item in series.try_iter()? {
            cancel.call1((item?,))?;
        }
    } else {
        cancel.call1((&job,))?;
    }
    Ok(obj!(py,"state"=>job.getattr("state")?))
}

#[pyfunction]
pub(super) fn photo_delete_record<'py>(
    db: &V<'py>,
    uid: i64,
    ident: &V<'py>,
    jobs: &V<'py>,
    terminal: &V<'py>,
    actions: Quad<'py>,
    error: &V<'py>,
) -> PyResult<bool> {
    let py = db.py();
    let (remote, output, get, now) = actions;
    let item = remote.call1((uid, ident))?;
    if !item.is_none() {
        let trash = py.import("mcp_sections")?.getattr("trash_gallery")?;
        let source = output.call1((&item,))?.get_item("source_media_id")?;
        trash.call((item, "photo"), Some(&obj!(py,"source_id"=>source)))?;
        return Ok(false);
    }
    if !terminal.contains(get.call1((uid, ident))?.get_item("state")?)? {
        return Err(PyErr::from_value(error.call1((
            409,
            obj!(py,"code"=>"running","message"=>"сначала отмените"),
        ))?));
    }
    photo_move_to_trash(db, &now.call0()?, ident)?;
    jobs.call_method1("pop", (ident, py.None()))?;
    Ok(true)
}

fn check_cancel(job: &V<'_>, error: &V<'_>) -> PyResult<()> {
    if job.getattr("state")?.eq("cancelling")? {
        return Err(PyErr::from_value(error.call1(("cancelled", "отменено"))?));
    }
    Ok(())
}

#[pyfunction]
pub(super) fn photo_slot_plan<'py>(
    job: &V<'py>,
    payload: &V<'py>,
    default: &V<'py>,
    upscale: &V<'py>,
    error: &V<'py>,
) -> PyResult<(V<'py>, &'static str, D<'py>)> {
    check_cancel(job, error)?;
    let py = job.py();
    let timeout = job.getattr("options")?.call_method1("get", ("timeout",))?;
    let timeout = if timeout.is_truthy()? {
        timeout
    } else {
        default.clone()
    };
    let scale = job.getattr("upscale_scale")?;
    let mode = if scale.is_none() {
        py.None().into_bound(py)
    } else {
        upscale.call1((job.getattr("conn")?, job.getattr("model")?))?
    };
    match photo_transport(payload, &job.getattr("image")?, &scale, &mode) {
        Err(e) if e.is_instance_of::<PyValueError>(py) => Err(PyErr::from_value(
            error.call1(("model", e.value(py).str()?))?,
        )),
        result => {
            let (route, fields) = result?;
            Ok((timeout, route, fields))
        }
    }
}

fn answer<'py>(
    reply: &V<'py>,
    conn: &V<'py>,
    upstream: &V<'py>,
    error: &V<'py>,
) -> PyResult<V<'py>> {
    let status = reply.getattr("status_code")?;
    if !status.eq(200)? {
        let words = upstream.call_method1("gateway_error", (reply, conn))?;
        return Err(PyErr::from_value(
            error.call1((format!("http_{status}"), words))?,
        ));
    }
    upstream.call_method1("json_body", (reply,))
}

#[pyfunction]
pub(super) fn photo_read_result<'py>(
    reply: &V<'py>,
    conn: &V<'py>,
    upstream: &V<'py>,
    png: &V<'py>,
    external: bool,
    error: &V<'py>,
) -> PyResult<V<'py>> {
    let body = answer(reply, conn, upstream, error)?;
    if external {
        png.call((body,), Some(&obj!(reply.py(),"external"=>true)))
    } else {
        png.call1((body,))
    }
}

#[pyfunction]
pub(super) fn photo_begin_text<'py>(
    job: &V<'py>,
    description: &str,
    translation: &str,
    tokens: usize,
    error: &V<'py>,
) -> PyResult<D<'py>> {
    check_cancel(job, error)?;
    let payload = photo_text_request(job, description, translation, tokens)?;
    job.setattr("description_started", true)?;
    Ok(payload)
}

#[pyfunction]
pub(super) fn photo_finish_text(
    job: &V<'_>,
    reply: &V<'_>,
    upstream: &V<'_>,
    words: &D<'_>,
    error: &V<'_>,
) -> PyResult<()> {
    let body = answer(reply, &job.getattr("conn")?, upstream, error)?;
    if let Some(failure) = photo_accept_text(job, body.cast()?, words)? {
        return Err(PyErr::from_value(error.call1(failure)?));
    }
    Ok(())
}

#[pyfunction]
pub(super) fn sample_voice_fields<'py>(
    files: &V<'py>,
    options: &D<'py>,
    languages: &V<'py>,
    documents: &V<'py>,
) -> PyResult<(V<'py>, D<'py>)> {
    let py = files.py();
    if files.len()? != 2 || files.get_item(0)?.len()? != 2 || files.get_item(1)?.len()? != 2 {
        return Err(PyValueError::new_err("files"));
    }
    let sample = files.get_item(0)?.get_item(1)?;
    let raw = files.get_item(1)?.get_item(1)?;
    let text = documents
        .call_method1("_plain", (raw,))?
        .call_method0("strip")?;
    match speech_sample_fields(text.extract()?, options, languages) {
        Err(e) if e.is_instance_of::<PyValueError>(py) => Err(PyErr::from_value(
            documents.call_method1("DocumentError", (e.value(py).str()?,))?,
        )),
        other => Ok((sample, other?)),
    }
}

#[pyfunction]
pub(super) fn sample_face_plan<'py>(
    new_id: &V<'py>,
    options: &V<'py>,
    graph: &V<'py>,
) -> PyResult<(String, String, String, V<'py>)> {
    let ident = format!("studio-{}", new_id.call0()?.getattr("hex")?);
    let source = format!("{ident}-source.png");
    let target = format!("{ident}-target.png");
    let workflow = graph.call1((&source, &target, options, &ident))?;
    Ok((ident, source, target, workflow))
}

#[pyfunction]
pub(super) fn sample_face_download<'py>(
    response: &V<'py>,
    key: &V<'py>,
    ident: &str,
) -> PyResult<Option<D<'py>>> {
    let info = response.call_method1("get", (key,))?;
    if !info.is_truthy()? {
        return Ok(None);
    }
    Ok(Some(
        obj!(response.py(),"filename"=>face_output(&info,ident)?,"type"=>"output"),
    ))
}

#[pyfunction]
pub(super) fn workbench_recording<'py>(
    request: &V<'py>,
    target: &V<'py>,
    filename: &V<'py>,
    services: Triple<'py>,
    fail: &V<'py>,
    not_audio: &V<'py>,
) -> PyResult<Recording<'py>> {
    let py = target.py();
    let (transcribe, quote, transcripts) = services;
    let mime = transcribe.call1((filename,))?;
    if mime.is_none() {
        fail.call1((415, "format", not_audio))?;
    }
    let length = match target.call_method0("stat") {
        Err(e) if e.is_instance_of::<PyFileNotFoundError>(py) => {
            fail.call1((404, "not_found", "Файл не найден"))?;
            return Err(e);
        }
        result => result?.getattr("st_size")?,
    };
    let name = transcripts.call_method1("_name", (quote.call1((filename,))?,))?;
    let uid = request.getattr("state")?.getattr("user")?.getattr("id")?;
    let (conn, model, _): Triple = transcripts
        .call_method1("_source", (uid, py.None()))?
        .extract()?;
    let headers = request.getattr("headers")?;
    let lang = if headers
        .call_method1("get", ("x-studio-dub",))?
        .is_truthy()?
    {
        transcripts.call_method1(
            "_language",
            (headers.call_method1("get", ("x-studio-language",))?,),
        )?
    } else {
        py.None().into_bound(py)
    };
    Ok((name, mime, conn, model, lang, length))
}

#[pyfunction]
pub(super) fn recording_export<'py>(
    row: &V<'py>,
    result: &V<'py>,
    segments: &V<'py>,
    fmt: &str,
    lang: &V<'py>,
    exports: &V<'py>,
    disposition: &V<'py>,
) -> PyResult<(V<'py>, V<'py>, D<'py>)> {
    let name = row.get_item("name")?;
    let stem = transcript_stem(name.extract()?);
    let body = if fmt == "docx" {
        exports.call_method1("docx", (segments, stem, lang))?
    } else {
        let text = if fmt == "txt" {
            exports.call_method1("txt", (segments, lang))?
        } else {
            exports.call_method1(
                "srt",
                (segments, result.call_method1("get", ("raw",))?, lang),
            )?
        };
        text.call_method1("encode", ("utf-8",))?
    };
    let headers = obj!(row.py(),"Content-Disposition"=>disposition.call1((format!("{stem}.{fmt}"),))?,"Cache-Control"=>"no-store");
    Ok((body, exports.getattr("TYPES")?.get_item(fmt)?, headers))
}
pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(photo_cancel_series, m)?)?;
    m.add_function(wrap_pyfunction!(photo_delete_record, m)?)?;
    m.add_function(wrap_pyfunction!(photo_slot_plan, m)?)?;
    m.add_function(wrap_pyfunction!(photo_read_result, m)?)?;
    m.add_function(wrap_pyfunction!(photo_begin_text, m)?)?;
    m.add_function(wrap_pyfunction!(photo_finish_text, m)?)?;
    m.add_function(wrap_pyfunction!(sample_voice_fields, m)?)?;
    m.add_function(wrap_pyfunction!(sample_face_plan, m)?)?;
    m.add_function(wrap_pyfunction!(sample_face_download, m)?)?;
    m.add_function(wrap_pyfunction!(workbench_recording, m)?)?;
    m.add_function(wrap_pyfunction!(recording_export, m)?)?;
    Ok(())
}
