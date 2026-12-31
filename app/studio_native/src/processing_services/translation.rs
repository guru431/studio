//! Переходы между текстом, распознаванием, фрагментами MCP и выгрузкой перевода.
use crate::{
    async_task::{Task, Value},
    document_execution::{document_resume_stage, document_wait},
    scan_requests::scan_check_target,
    translation_inputs::{translation_repeat_file, translation_repeat_plan},
    translation_pieces::TranslationPieces,
    translation_service::TranslationExport,
};
use pyo3::IntoPyObjectExt;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PySet};

#[pyfunction]
fn translation_wait_card(job: Value, waited: Option<(f64, f64)>) -> Task {
    Task::new(move |io| async move {
        let (stage, times) = Python::attach(|py| {
            document_wait(
                &py.import("state")?.getattr("DB")?,
                job.bind(py),
                waited,
                false,
            )
            .map(|(stage, times)| (stage.unbind(), times))
        })?;
        io.wait(|py| {
            let app = py.import("translate")?;
            let pause = app
                .getattr("clock")?
                .call_method1("SLEEP", (app.getattr("RETRY_SEC")?,))?;
            app.call_method1("_abortable", (&job, pause))
        })
        .await?;
        Python::attach(|py| {
            document_resume_stage(
                &py.import("state")?.getattr("DB")?,
                job.bind(py),
                stage.bind(py),
                false,
            )?;
            times.into_py_any(py)
        })
    })
}

#[pyfunction]
fn translation_spot_page(job: Value, png: Value) -> Task {
    Task::new(move |io| async move {
        let mut waited = Python::attach(|py| py.None());
        loop {
            let text = io
                .wait(|py| {
                    let app = py.import("translate")?;
                    let job = job.bind(py);
                    job.call_method1("check_reader", (app.getattr("cleaner_route")?,))?;
                    let prompt = app.getattr("translate_spot")?.getattr("PROMPT")?;
                    app.getattr("ocr")?.call_method(
                        "recognize",
                        (job.getattr("ocr_conn")?, &png, prompt),
                        Some(&obj!(py, "model"=>job.getattr("ocr_model")?)),
                    )
                })
                .await;
            match text {
                Err(e)
                    if Python::attach(|py| -> PyResult<_> {
                        let app = py.import("translate")?;
                        let ocr = app.getattr("ocr")?;
                        if e.is_instance(py, &app.getattr("HTTPException")?) {
                            let message = e.value(py).getattr("detail")?.get_item("message")?;
                            return Err(PyErr::from_value(
                                ocr.call_method1("OcrError", (message,))?,
                            ));
                        }
                        Ok(e.is_instance(py, &ocr.getattr("Busy")?))
                    })? =>
                {
                    waited = io
                        .wait(|py| {
                            py.import("translate")?
                                .call_method1("_busy", (&job, waited))
                        })
                        .await?;
                }
                result => return result,
            }
        }
    })
}

#[pyfunction]
fn translation_tool_request(
    session: Value,
    job: Value,
    source: Value,
    text: String,
    origin: String,
    lang: String,
    context: String,
) -> Task {
    Task::new(move |io| async move {
        let (connection, tool, listed): (Value, Value, Value) =
            Python::attach(|py| session.extract(py))?;
        let (mut output, instructions) = Python::attach(|py| {
            let settings = py.import("translate_text")?;
            let arguments = source.bind(py).get_item("arguments")?;
            TranslationPieces::for_tool(
                &text,
                context,
                tool.bind(py),
                arguments.cast()?,
                settings.as_any(),
            )
            .map(|(output, instructions)| (output, instructions.unbind()))
        })?;
        loop {
            let args = Python::attach(|py| -> PyResult<_> {
                let rules = py.import("translate_text")?.getattr("PROMPT_RULES")?;
                let Some(values) =
                    output.values(job.bind(py), &origin, &lang, instructions.bind(py), &rules)?
                else {
                    return Ok(None);
                };
                let params = py.import("mcp_sections")?.call_method1(
                    "media_arguments",
                    ("translate", &tool, values, PySet::empty(py)?),
                )?;
                Ok(Some(params.unbind()))
            })?;
            let Some(args) = args else {
                break;
            };
            let result = io
                .wait(|py| {
                    py.import("mcp_sections")?.call_method1(
                        "media_result",
                        (
                            job.getattr(py, "user_id")?,
                            "translate",
                            &source,
                            &connection,
                            &tool,
                            &listed,
                            args,
                        ),
                    )
                })
                .await?;
            Python::attach(|py| {
                output.accept_tool(result.bind(py), py.import("translate_text")?.as_any())
            })?;
        }
        Python::attach(|py| output.text.into_py_any(py))
    })
}

#[pyfunction]
fn scan_tool_request(session: Value, job: Value, png: Value) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            let (session, tool, listed): (Value, Value, Value) = session.extract(py)?;
            let job = job.bind(py);
            scan_check_target(job, Some(session.bind(py)))?;
            py.import("mcp_sections")?.call_method1(
                "run_media",
                (
                    job.getattr("user_id")?,
                    "ocr",
                    job.getattr("mcp_source")?,
                    session,
                    tool,
                    listed,
                    png,
                    "image/png",
                    "page.png",
                ),
            )
        })
        .await
    })
}

#[pyfunction]
fn translation_repeat_request(uid: i64, tid: String, body: Value, request: Value) -> Task {
    Task::new(move |io| async move {
        let (row, new, engine) = Python::attach(|py| -> PyResult<_> {
            let db = py.import("state")?.getattr("DB")?;
            let row = py.import("translate")?.call_method1("_row", (uid, &tid))?;
            let (new, engine) =
                translation_repeat_plan(&db, uid, &row, request.bind(py), body.bind(py))?;
            Ok((
                row.unbind(),
                new.map(Bound::unbind),
                (engine.0.unbind(), engine.1.unbind(), engine.2.unbind()),
            ))
        })?;
        let new = if let Some(new) = new {
            new
        } else {
            let file = if Python::attach(|py| row.bind(py).get_item("kind")?.eq("photo"))? {
                None
            } else {
                let data = io
                    .wait(|py| {
                        py.import("translate")?.call_method1(
                            "_read_media",
                            (uid, row.bind(py).get_item("source_media_id")?),
                        )
                    })
                    .await?;
                Some(
                    io.wait(|py| {
                        py.import("translate")?
                            .call_method1("_read_file", (uid, row.bind(py).get_item("name")?, data))
                    })
                    .await?,
                )
            };
            Python::attach(|py| {
                let engine = (
                    engine.0.into_bound(py),
                    engine.1.into_bound(py),
                    engine.2.into_bound(py),
                );
                let input = file.as_ref().map(|f| f.bind(py).extract()).transpose()?;
                translation_repeat_file(
                    uid,
                    row.bind(py),
                    request.bind(py),
                    body.bind(py),
                    engine,
                    input,
                )
                .map(Bound::unbind)
            })?
        };
        Python::attach(|py| {
            let app = py.import("translate")?;
            app.getattr("log")?.call_method1(
                "info",
                (
                    "перевод %s: повтор %s",
                    super::prefix(new.bind(py))?,
                    tid.chars().take(8).collect::<String>(),
                ),
            )?;
            app.call_method1("_out", (app.call_method1("_row", (uid, new))?,))
                .map(Bound::unbind)
        })
    })
}

#[pyfunction]
fn translation_export_file(
    uid: i64,
    tid: Value,
    format: String,
    lang: String,
    request: Value,
) -> Task {
    Task::new(move |io| async move {
        let plan = Python::attach(|py| {
            let row = py.import("translate")?.call_method1("_row", (uid, tid))?;
            TranslationExport::new(&row, format, lang)
        })?;
        let data = if let Some(source) = plan.source.as_ref() {
            Some(
                io.wait(|py| {
                    py.import("translate")?
                        .call_method1("_read_media", (uid, source))
                })
                .await?,
            )
        } else {
            None
        };
        let recheck = plan.source.is_some();
        let result = io
            .wait(|py| {
                let pairs = plan.pairs(&py.import("state")?.getattr("DB")?)?;
                let render = Py::new(py, plan)?.getattr(py, "render")?;
                py.import("asyncio")?
                    .call_method1("to_thread", (render, data, pairs))
            })
            .await?;
        if recheck {
            Python::attach(|py| {
                py.import("auth")?
                    .call_method1("recheck", (request,))
                    .map(drop)
            })?;
        }
        Ok(result)
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(translation_wait_card, m)?)?;
    m.add_function(wrap_pyfunction!(translation_spot_page, m)?)?;
    m.add_function(wrap_pyfunction!(translation_tool_request, m)?)?;
    m.add_function(wrap_pyfunction!(scan_tool_request, m)?)?;
    m.add_function(wrap_pyfunction!(translation_repeat_request, m)?)?;
    m.add_function(wrap_pyfunction!(translation_export_file, m)?)
}
