//! Чтение ограниченных форм и выдача результатов инструментов PDF.
use crate::{
    async_task::{Io, Task, Value},
    bounded_body::collect_body,
    pdf_batches::pdf_result_type,
};
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::{PyException, PyOverflowError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyTuple};

async fn body(io: Io, request: &Value, limit: usize) -> PyResult<Value> {
    let source = Python::attach(|py| {
        let stream = request.bind(py).call_method0("stream")?;
        py.import("builtins")?
            .call_method1("aiter", (stream,))
            .map(Bound::unbind)
    })?;
    collect_body(io, source, limit).await
}

#[pyfunction]
fn image_read_upload(
    request: Value,
    extra: Value,
    fields: Value,
    maximum: usize,
    pixels: usize,
) -> Task {
    Task::new(move |io| async move {
        let limit = Python::attach(|py| -> PyResult<_> {
            let app = py.import("image_upload")?;
            let limit = app.getattr("MAX_BODY")?.extract::<usize>()?;
            let base = app.getattr("MAX_UPLOAD")?.extract::<usize>()?;
            let overhead = if extra.is_none(py) {
                limit.checked_sub(base)
            } else {
                Some(limit)
            };
            overhead
                .and_then(|extra| maximum.checked_add(extra))
                .ok_or_else(|| PyOverflowError::new_err("image body"))
        })?;
        let raw = body(io.clone(), &request, limit).await?;
        let (fields, image): (Value, Value) = Python::attach(|py| {
            let app = py.import("image_upload")?;
            if raw.is_none(py) {
                return Err(PyErr::from_value(app.call_method1(
                    "UploadError",
                    ("слишком большое тело запроса", 413),
                )?));
            }
            let content_type = request
                .bind(py)
                .getattr("headers")?
                .call_method1("get", ("content-type", ""))?;
            let options =
                obj!(py, "extra_files"=>extra, "file_fields"=>fields, "max_upload"=>maximum);
            app.call_method("decode_form", (raw, content_type), Some(&options))?
                .extract()
        })?;
        let image = io
            .wait(|py| {
                let normalize = py.import("image_upload")?.getattr("normalize_image")?;
                py.import("asyncio")?
                    .call_method1("to_thread", (normalize, image, pixels))
            })
            .await?;
        Python::attach(|py| (fields, image).into_py_any(py))
    })
}

#[pyfunction]
fn document_read_body(request: Value) -> Task {
    Task::new(move |io| async move {
        let limit = Python::attach(|py| -> PyResult<usize> {
            py.import("documents")?.getattr("BODY_MAX")?.extract()
        })?;
        let raw = body(io, &request, limit).await?;
        Python::attach(|py| {
            let app = py.import("documents")?;
            if raw.is_none(py) {
                let max = app.getattr("DOC_MAX")?.extract::<usize>()? >> 20;
                return Err(PyErr::from_value(app.call_method1(
                    "DocumentError",
                    (format!("файл больше {max} МиБ"), 413),
                )?));
            }
            app.getattr("auth")?.call_method1("recheck", (request,))?;
            Ok(raw)
        })
    })
}

#[pyfunction]
fn document_read_upload(request: Value, maximum: Option<usize>) -> Task {
    Task::new(move |io| async move {
        let raw = io
            .wait(|py| py.import("documents")?.call_method1("_body", (&request,)))
            .await?;
        io.wait(|py| {
            let app = py.import("documents")?;
            let content_type = request
                .bind(py)
                .getattr("headers")?
                .call_method1("get", ("content-type", ""))?;
            let aio = py.import("asyncio")?;
            if let Some(maximum) = maximum {
                aio.call_method1(
                    "to_thread",
                    (app.getattr("_parts")?, raw, content_type, maximum),
                )
            } else {
                aio.call_method1("to_thread", (app.getattr("_parse")?, raw, content_type))
            }
        })
        .await
    })
}

#[pyfunction]
fn pdf_run_request(
    request: Value,
    operation: Value,
    files: Option<Value>,
    options: Vec<Value>,
) -> Task {
    Task::new(move |io| async move {
        let files = if let Some(files) = files {
            files
        } else {
            let uploaded = io
                .wait(|py| {
                    let app = py.import("pdf_tools")?;
                    let maximum = if operation.bind(py).eq("merge")? {
                        app.getattr("PAGES_MAX")?.extract::<usize>()?
                    } else {
                        1
                    };
                    app.getattr("documents")?
                        .call_method1("read_uploads", (&request, maximum))
                })
                .await;
            Python::attach(|py| match uploaded {
                Err(e) if e.is_instance(py, &py.import("documents")?.getattr("DocumentError")?) => {
                    let error = e.value(py);
                    let detail = obj!(py, "code"=>"upload", "message"=>error.str()?);
                    Err(PyErr::from_value(py.import("pdf_tools")?.call_method1(
                        "HTTPException",
                        (error.getattr("status")?, detail),
                    )?))
                }
                other => other,
            })?
        };
        io.wait(|py| {
            let app = py.import("pdf_tools")?;
            let lock = app.getattr("WORK")?;
            if lock.call_method0("locked")?.is_truthy()? {
                return crate::translation_intake::fail(
                    &app.getattr("HTTPException")?,
                    409,
                    "busy",
                    "Подождите, пока завершится обработка PDF",
                );
            }
            let native = py.import("studio_native")?;
            let job = Py::new(py, pdf_execute_job(request, operation, files, options))?;
            native.call_method1("scoped", (lock, native.getattr("execute")?, job))
        })
        .await
    })
}

#[pyfunction]
fn pdf_process_request(operation: Value, files: Value, options: Vec<Value>) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            let app = py.import("pdf_tools")?;
            let worker = py.import("document_worker")?;
            let mut args = if worker.call_method0("enabled")?.is_truthy()? {
                vec![
                    worker.getattr("run")?.unbind(),
                    "pdf".into_py_any(py)?,
                    files,
                    operation,
                ]
            } else {
                vec![app.getattr("apply")?.unbind(), operation, files]
            };
            args.extend(options);
            // Обработка продолжается в потоке и при отмене запроса.
            app.call_method1("file_io", PyTuple::new(py, args)?)
        })
        .await
    })
}

#[pyfunction]
fn pdf_execute_job(request: Value, operation: Value, files: Value, options: Vec<Value>) -> Task {
    Task::new(move |io| async move {
        let result = io
            .wait(|py| {
                let mut args = vec![operation, files];
                args.extend(options);
                py.import("pdf_tools")?
                    .call_method1("_process", PyTuple::new(py, args)?)
            })
            .await;
        Python::attach(|py| {
            let app = py.import("pdf_tools")?;
            let result = match result {
                Err(e) if e.is_instance_of::<PyException>(py) => {
                    let docs = app.getattr("documents")?;
                    let (status, message) = if e.is_instance(py, &app.getattr("PdfToolError")?)
                        || e.is_instance(py, &docs.getattr("DocumentError")?)
                        || e.is_instance(py, &app.getattr("ocr_render")?.getattr("ScanError")?)
                    {
                        (
                            e.value(py).getattr("status")?,
                            e.value(py).str()?.into_any(),
                        )
                    } else {
                        // Текст неизвестного исключения парсера может содержать исходный документ.
                        (422.into_bound_py_any(py)?, docs.getattr("BROKEN")?)
                    };
                    let details = obj!(py, "code"=>"pdf", "message"=>message);
                    return Err(PyErr::from_value(
                        app.call_method1("HTTPException", (status, details))?,
                    ));
                }
                other => other?,
            };
            app.getattr("auth")?.call_method1("recheck", (request,))?;
            if result.bind(py).is_instance_of::<PyDict>() {
                return Ok(result);
            }
            let (data, name): (Value, String) = result.extract(py)?;
            let filename = app
                .getattr("media")?
                .call_method1("disposition", (&name,))?;
            let headers = obj!(py, "Content-Disposition"=>filename, "Cache-Control"=>"no-store");
            let options = obj!(py, "media_type"=>pdf_result_type(py, &name)?, "headers"=>headers);
            app.call_method("Response", (data,), Some(&options))
                .map(Bound::unbind)
        })
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(pdf_process_request, m)?)?;
    m.add_function(wrap_pyfunction!(pdf_run_request, m)?)?;
    m.add_function(wrap_pyfunction!(image_read_upload, m)?)?;
    m.add_function(wrap_pyfunction!(document_read_body, m)?)?;
    m.add_function(wrap_pyfunction!(document_read_upload, m)?)?;
    m.add_function(wrap_pyfunction!(pdf_execute_job, m)?)
}
