//! Отказы шлюза OCR и перевода. У Cleaner свои коды и срок жизни контекста.
use crate::sqlite::Obj;
use pyo3::prelude::*;
use pyo3::types::PyString;

#[pyfunction]
pub(super) fn translation_rejection(reply: &Obj<'_>, conn: &Obj<'_>, routed: bool) -> PyResult<()> {
    let py = reply.py();
    let app = py.import("translate_text")?;
    let status = reply.getattr("status_code")?;
    if routed {
        let cleaner = app.getattr("cleaner_route")?;
        let own = cleaner.call_method1("refusal", (reply,))?;
        if status.eq(404)? && !own.is_none() && own.get_item(0)?.eq("chat")? {
            return Err(PyErr::from_value(app.call_method1(
                "ContextLost",
                (cleaner.call_method1("words", (reply,))?,),
            )?));
        }
        return Err(PyErr::from_value(app.call_method1(
            "TranslateError",
            (cleaner.call_method1("failure", (reply, conn))?,),
        )?));
    }
    let upstream = app.getattr("upstream")?;
    if status.eq(503)? {
        let message = upstream.call_method1("message", (reply,))?;
        let text = if message.is_truthy()? {
            message
        } else {
            PyString::new(py, "карта занята").into_any()
        };
        return Err(PyErr::from_value(app.call_method1("Busy", (text,))?));
    }
    Err(PyErr::from_value(app.call_method1(
        "TranslateError",
        (upstream.call_method1("gateway_error", (reply, conn))?,),
    )?))
}

// Внешние ошибки транспорта могут содержать адрес, заголовки и тело запроса.
// Передаём в задание только разрешённую причину или имя класса ошибки.
#[pyfunction]
pub(super) fn document_transport_error<'py>(
    error: &Obj<'py>,
    conn: &Obj<'py>,
    scan: bool,
    routed: bool,
) -> PyResult<Obj<'py>> {
    let py = error.py();
    let app = py.import(if scan { "ocr" } else { "translate_text" })?;
    let upstream = app.getattr("upstream")?;
    let refusal = error.is_instance(&upstream.getattr("UpstreamRefused")?)?;
    let timeout = error.is_instance(&app.getattr("httpx")?.getattr("TimeoutException")?)?;
    let message = if refusal && routed {
        app.getattr("cleaner_route")?
            .call_method1("unreachable", (error, conn))?
    } else if refusal {
        upstream.call_method1("refused_words", (error, conn))?
    } else if !scan && error.is_instance(&app.getattr("HTTPException")?)? {
        error.getattr("detail")?.get_item("message")?
    } else if routed {
        app.getattr("cleaner_route")?
            .call_method1("down", (error, app.getattr("READ_SEC")?))?
    } else {
        let text = match (scan, timeout) {
            (true, true) => "распознавание не ответило вовремя".to_owned(),
            (false, true) => format!("шлюз не ответил за {} с", app.getattr("READ_SEC")?),
            (true, false) => format!(
                "распознавание недоступно: {}",
                error.get_type().getattr("__name__")?
            ),
            (false, false) => format!("шлюз недоступен: {}", error.get_type().getattr("__name__")?),
        };
        PyString::new(py, &text).into_any()
    };
    app.call_method1(if scan { "OcrError" } else { "TranslateError" }, (message,))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(translation_rejection, m)?)?;
    m.add_function(wrap_pyfunction!(document_transport_error, m)?)?;
    m.add_function(wrap_pyfunction!(
        crate::translation_io::translation_checked,
        m
    )?)?;
    Ok(())
}
