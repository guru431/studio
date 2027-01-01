//! Подготовка PDF в отдельной рабочей папке. Chromium получает только разрешённые
//! переменные окружения, процесс и отменой со стороны клиента управляет сервер.
use crate::{
    dialog_export_io::dialog_pdf_source, dialog_file_io::dialog_pdf_result,
    reply_export::chat_pdf_env, sqlite::Obj, translation_intake::fail,
};
use pyo3::exceptions::{PyOSError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList, PySet};
use std::path::PathBuf;

#[pyfunction]
pub(super) fn dialog_pdf_reserve(
    running: &Bound<'_, PySet>,
    uid: i64,
    error: &Obj<'_>,
) -> PyResult<()> {
    if running.contains(uid)? {
        return fail(error, 429, "export_busy", "PDF уже готовится — подождите");
    }
    if running.len() >= 2 {
        return fail(
            error,
            429,
            "export_busy",
            "сервер готовит другие PDF — повторите через минуту",
        );
    }
    running.add(uid)
}

fn working_dir<'py>(base: &Obj<'py>, prefix: &str) -> PyResult<Obj<'py>> {
    let py = base.py();
    let path = py.import("tempfile")?.call_method(
        "mkdtemp",
        (),
        Some(&obj!(py, "prefix"=>prefix, "dir"=>base)),
    )?;
    py.import("pathlib")?.call_method1("Path", (path,))
}

#[pyfunction]
pub(super) fn dialog_render_pdf<'py>(
    text: &Obj<'py>,
    selection: bool,
    tool: &Obj<'py>,
    tmp: &Obj<'py>,
    browser: &Obj<'py>,
    limits: (u64, u64),
) -> PyResult<Bound<'py, PyBytes>> {
    let py = text.py();
    let app = py.import("chat_exports")?;
    let error = app.getattr("HTTPException")?;
    if !tool.call_method0("is_file")?.is_truthy()? {
        return fail(
            &error,
            503,
            "pdf_unavailable",
            "экспорт PDF ещё не настроен",
        );
    }
    let (timeout, max_bytes) = limits;
    let os = py.import("os")?;
    let process = py.import("subprocess")?;
    let expired = process.getattr("TimeoutExpired")?;
    let null = process.getattr("DEVNULL")?;
    let now = || app.getattr("clock")?.call_method0("NOW")?.extract::<f64>();
    let root = working_dir(tmp, "chat-export-")?;
    let mut socket = None;
    let result = (|| {
        let directory = root.extract::<PathBuf>()?;
        let source = directory.join("chat.md");
        let target = directory.join("chat.pdf");
        let document = if selection {
            app.call_method1(
                "_html_block",
                (app.call_method1("selection_html", (text,))?,),
            )?
        } else {
            text.clone()
        };
        let env = chat_pdf_env(
            &os.getattr("environ")?,
            &root,
            timeout.into_pyobject(py)?.as_any(),
            browser,
        )?;
        // На Linux sun_path имеет 108 байт вместе с NUL. Переносим только сокет,
        // не исходный текст, профиль или готовый PDF.
        if !browser.is_none()
            && os.getattr("name")?.eq("posix")?
            && directory
                .join("org.chromium.Chromium.XXXXXX/SingletonSocket")
                .as_os_str()
                .len()
                >= 108
        {
            let short = working_dir(
                pyo3::types::PyString::new(py, "/tmp").as_any(),
                "studio-pdf-",
            )?;
            env.set_item("STUDIO_PDF_SOCKET_DIR", short.str()?)?;
            socket = Some(short);
        }
        let started = now()?;
        let convert = || {
            app.call_method1("_printable", (&document,))?;
            dialog_pdf_source(py, source.clone(), document.extract()?)?;
            let argv = PyList::new(
                py,
                [
                    py.import("sys")?.getattr("executable")?,
                    tool.str()?.into_any(),
                    source.into_pyobject(py)?.str()?.into_any(),
                    target.clone().into_pyobject(py)?.str()?.into_any(),
                ],
            )?;
            let options = obj!(py, "stdout"=>&null, "stderr"=>&null, "env"=>env, "timeout"=>timeout.saturating_add(30));
            let completed = app.call_method("_run_converter", (argv,), Some(&options))?;
            dialog_pdf_result(
                py,
                target,
                completed.getattr("returncode")?.extract()?,
                max_bytes,
            )
        };
        match convert() {
            Err(e)
                if e.matches(py, &expired)?
                    || e.is_instance_of::<PyOSError>(py)
                    || e.is_instance_of::<PyValueError>(py) =>
            {
                if e.matches(py, &expired)? || now()? - started >= timeout as f64 {
                    return fail(
                        &error,
                        503,
                        "pdf_timeout",
                        "переписка слишком длинная для PDF — скачайте Markdown или PDF выделенного фрагмента",
                    );
                }
                fail(
                    &error,
                    503,
                    "pdf_failed",
                    "не удалось подготовить PDF — повторите позже",
                )
            }
            other => other,
        }
    })();
    app.call_method1("_remove", (root,))?;
    if let Some(short) = socket {
        app.call_method1("_remove", (short,))?;
    }
    result
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(dialog_render_pdf, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_pdf_reserve, m)?)?;
    Ok(())
}
