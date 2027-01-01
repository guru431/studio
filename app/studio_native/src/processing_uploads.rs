//! Приём документов и аудиозаписей. Повторные проверки происходят после записи
//! на диск, непосредственно перед постановкой в очередь.
use super::prefix;
use crate::{
    async_task::{Io, Task, Value},
    audio_lifecycle::{recording_recheck, recording_reserve},
    scan_intake::scan_accept_upload,
    scan_pipeline::scan_uploads,
    scan_requests::{scan_upload_error, scan_upload_pages, scan_upload_source},
    translation_inputs::translation_file_options,
};
use pyo3::IntoPyObjectExt;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

pub(super) fn http(e: &PyErr) -> PyResult<bool> {
    Python::attach(|py| Ok(e.is_instance(py, &py.import("fastapi")?.getattr("HTTPException")?)))
}

pub(super) fn storage(result: PyResult<Value>) -> PyResult<Value> {
    Python::attach(|py| match result {
        Err(e) if e.is_instance(py, &py.import("media")?.getattr("StorageError")?) => {
            let detail = obj!(py,"code"=>"storage","message"=>e.value(py).str()?);
            Err(PyErr::from_value(
                py.import("fastapi")?
                    .call_method1("HTTPException", (503, detail))?,
            ))
        }
        other => other,
    })
}

pub(super) async fn save(
    io: &Io,
    uid: i64,
    data: Value,
    mime: Value,
    name: Value,
) -> PyResult<Value> {
    storage(
        io.wait(|py| {
            py.import("media")?
                .call_method1("save_async", (uid, data, mime, name))
        })
        .await,
    )
}

pub(super) async fn discard(io: &Io, uid: i64, mid: &Value) -> PyResult<()> {
    io.wait(|py| py.import("media")?.call_method1("delete_async", (uid, mid)))
        .await?;
    Ok(())
}

#[pyfunction]
fn scan_submit_files(uid: i64, request: Value) -> Task {
    let run = move |io: Io| async move {
        let engine =
            Python::attach(|py| scan_upload_source(uid, request.bind(py))?.into_py_any(py))?;
        let files = io
            .wait(|py| {
                py.import("documents")?.call_method1(
                    "read_uploads",
                    (&request, py.import("ocr_render")?.getattr("PAGES_MAX")?),
                )
            })
            .await?;
        let inspected = io
            .wait(|py| {
                let (first, last, selection) =
                    scan_upload_pages(&request.bind(py).getattr("headers")?)?;
                py.import("asyncio")?.call_method1(
                    "to_thread",
                    (
                        py.import("ocr")?.getattr("_inspect")?,
                        &files,
                        first,
                        last,
                        selection,
                    ),
                )
            })
            .await?;
        let uploads: Vec<(Value, Value, Value)> = Python::attach(|py| {
            scan_uploads(
                files.bind(py).cast()?,
                inspected.bind(py).get_item(1)?.cast()?,
                py.import("ocr")?.getattr("PHOTO_MIME")?.cast()?,
            )?
            .extract()
        })?;
        let mut saved = Vec::with_capacity(uploads.len());
        let accepted = async {
            for (name, data, mime) in uploads {
                saved.push(save(&io, uid, data, mime, name).await?);
            }
            Python::attach(|py| {
                let app = py.import("ocr")?;
                let (numbers, formats) = inspected.bind(py).extract()?;
                let handwriting = request
                    .bind(py)
                    .getattr("headers")?
                    .call_method1("get", ("x-studio-handwriting",))?
                    .eq("1")?;
                scan_accept_upload(
                    uid,
                    engine.bind(py).extract()?,
                    &files.bind(py).get_item(0)?.get_item(0)?,
                    (numbers, PyList::new(py, &saved)?.into_any(), formats),
                    &py.import("media")?.getattr("alive")?,
                    &app.getattr("create")?,
                    &app.getattr("HTTPException")?,
                    handwriting,
                )
                .map(|(id, count)| (id.unbind(), count))
            })
        }
        .await;
        let (id, count) = match accepted {
            Err(e) if http(&e)? => {
                for mid in saved {
                    discard(&io, uid, &mid).await?;
                }
                return Err(e);
            }
            result => result?,
        };
        Python::attach(|py| {
            let app = py.import("ocr")?;
            app.call_method1("kick", (uid,))?;
            app.getattr("log")?.call_method1(
                "info",
                ("ocr %s: принят, %d стр.", prefix(id.bind(py))?, count),
            )?;
            app.call_method1("_out", (app.call_method1("_row", (uid, id))?,))
                .map(Bound::unbind)
        })
    };
    crate::processing_api::request(run, |py, e| {
        if e.is_instance(py, &py.import("documents")?.getattr("DocumentError")?)
            || e.is_instance(py, &py.import("ocr_render")?.getattr("ScanError")?)
        {
            return Err(PyErr::from_value(scan_upload_error(e.value(py).as_any())?));
        }
        Err(e)
    })
}

#[pyfunction]
fn translation_submit_file(uid: i64, request: Value) -> Task {
    Task::new(move |io| async move {
        let options =
            Python::attach(|py| translation_file_options(uid, request.bind(py))?.into_py_any(py))?;
        let upload = io
            .wait(|py| {
                py.import("documents")?
                    .call_method1("read_upload", (&request,))
            })
            .await;
        let (name, mut data): (Value, Value) = Python::attach(|py| match upload {
            Err(e) if e.is_instance(py, &py.import("documents")?.getattr("DocumentError")?) => {
                let detail = obj!(py,"code"=>"upload","message"=>e.value(py).str()?);
                Err(PyErr::from_value(py.import("fastapi")?.call_method1(
                    "HTTPException",
                    (e.value(py).getattr("status")?, detail),
                )?))
            }
            result => result?.extract(py),
        })?;
        let plan = io
            .wait(|py| {
                let plan = py
                    .import("translate")?
                    .getattr("core")?
                    .getattr("TranslationUpload")?;
                py.import("asyncio")?
                    .call_method1("to_thread", (plan, name, &data))
            })
            .await?;
        let prepared = async {
            let office: Option<(String, String)> =
                Python::attach(|py| plan.bind(py).getattr("office")?.extract())?;
            if let Some((source, target)) = office {
                data = io
                    .wait(|py| {
                        py.import("office_preview")?
                            .call_method1("convert", (data, source, target))
                    })
                    .await?;
            }
            let reader = Python::attach(|py| plan.call_method1(py, "reader", (uid,)))?;
            let result = io
                .wait(|py| {
                    let layout = request
                        .bind(py)
                        .getattr("headers")?
                        .call_method1("get", ("x-studio-layout",))?
                        .eq("1")?;
                    py.import("asyncio")?.call_method1(
                        "to_thread",
                        (plan.getattr(py, "unpack")?, data, &reader, layout),
                    )
                })
                .await?;
            Ok::<_, PyErr>((reader, result))
        }
        .await;
        let (reader, data, mime, content, name) = Python::attach(|py| -> PyResult<_> {
            let (reader, result) = match prepared {
                Err(e)
                    if e.is_instance(py, &py.import("documents")?.getattr("DocumentError")?)
                        || e.is_instance(
                            py,
                            &py.import("office_preview")?.getattr("PreviewError")?,
                        ) =>
                {
                    let detail =
                        obj!(py,"code"=>"convert","message"=>"не удалось преобразовать документ");
                    return Err(PyErr::from_value(
                        py.import("fastapi")?
                            .call_method1("HTTPException", (422, detail))?,
                    ));
                }
                result => result?,
            };
            let (data, mime, content): (Value, Value, Value) = result.extract(py)?;
            let reader = reader.bind(py).get_item(2)?;
            plan.bind(py).call_method1(
                "before_save",
                (uid, options.bind(py).get_item(1)?, &reader, &content),
            )?;
            Ok((
                reader.unbind(),
                data,
                mime,
                content,
                plan.getattr(py, "stored")?,
            ))
        })?;
        let media = save(&io, uid, data, mime, name).await?;
        let accepted = Python::attach(|py| {
            plan.call_method1(py, "accept", (uid, options, &media, content, reader))
        });
        let id = match accepted {
            Err(e) if http(&e)? => {
                discard(&io, uid, &media).await?;
                return Err(e);
            }
            result => result?,
        };
        Python::attach(|py| {
            let app = py.import("translate")?;
            app.call_method1("_out", (app.call_method1("_row", (uid, id))?,))
                .map(Bound::unbind)
        })
    })
}

#[pyfunction]
fn recording_submit_stream(
    request: Value,
    stream: Value,
    file: (Value, Value, Value),
    engine: (Value, Value, Value),
    language: Value,
) -> Task {
    Task::new(move |io| async move {
        let (name, mime, length) = file;
        let (conn, model, mcp) = engine;
        let (uid, dub) = Python::attach(|py| -> PyResult<_> {
            let request = request.bind(py);
            let uid = request
                .getattr("state")?
                .getattr("user")?
                .getattr("id")?
                .extract()?;
            let dub = recording_reserve(
                uid,
                request,
                (
                    conn.bind(py).clone(),
                    model.bind(py).clone(),
                    mcp.bind(py).clone(),
                ),
                length.bind(py),
            )?;
            Ok((uid, dub.map_or_else(|| py.None(), Bound::unbind)))
        })?;
        let result = io
            .wait(|py| {
                py.import("media")?.call_method1(
                    "save_stream",
                    (
                        uid,
                        stream,
                        mime,
                        &name,
                        py.import("transcripts")?.getattr("UPLOAD_MAX")?,
                    ),
                )
            })
            .await;
        let media = Python::attach(|py| match result {
            Err(e) if e.is_instance(py, &py.import("media")?.getattr("TooBig")?) => {
                let detail = obj!(py,"code"=>"too_big","message"=>"запись больше 1 ГиБ");
                Err(PyErr::from_value(
                    py.import("fastapi")?
                        .call_method1("HTTPException", (413, detail))?,
                ))
            }
            other => storage(other),
        })?;
        let result = Python::attach(|py| {
            recording_recheck(
                uid.into_pyobject(py)?.as_any(),
                request.bind(py),
                media.bind(py),
                dub.bind(py),
            )
        });
        if let Err(e) = result {
            if http(&e)? {
                discard(&io, uid, &media).await?;
            }
            return Err(e);
        }
        Python::attach(|py| {
            let app = py.import("transcripts")?;
            let record = app.call_method(
                "_enqueue",
                (uid, conn, model, name, media, language),
                Some(&obj!(py,"mcp_source"=>mcp)),
            )?;
            if dub.is_truthy(py)? {
                app.getattr("DUBBING")?
                    .set_item(record.get_item("id")?, dub)?;
            }
            Ok(record.unbind())
        })
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(scan_submit_files, m)?)?;
    m.add_function(wrap_pyfunction!(translation_submit_file, m)?)?;
    m.add_function(wrap_pyfunction!(recording_submit_stream, m)?)
}
