//! Печать чата. Разрешение на чтение проверяется также после долгого
//! запуска конвертера. Отмена останавливает всю созданную группу процессов.
use super::uid;
use crate::async_task::{Task, Value};
use crate::dialog_export_io::dialog_pdf_wait;
use crate::dialog_exports::dialog_printable;
use crate::dialog_pdf::dialog_pdf_reserve;
use crate::sqlite::Obj;
use pyo3::exceptions::{PyProcessLookupError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PySet};

#[pyfunction]
fn chat_printable(document: &Obj<'_>) -> PyResult<()> {
    let py = document.py();
    let app = py.import("chat_exports")?;
    let tokens = app.getattr("MD2PDF")?.call_method1("parse", (document,))?;
    if !dialog_printable(&tokens, document)? {
        return Err(PyValueError::new_err("pdf"));
    }
    let checker = app.call_method("_Printed", (), Some(&obj!(py,"convert_charrefs"=>true)))?;
    checker.call_method1("feed", (document,))?;
    checker.call_method0("close")?;
    Ok(())
}

#[pyfunction]
pub(crate) fn chat_clean_exports(directory: &Obj<'_>, remove: &Obj<'_>) -> PyResult<()> {
    let options = obj!(directory.py(),"ignore_errors"=>true);
    for path in directory
        .call_method1("glob", ("chat-export-*",))?
        .try_iter()?
    {
        let path = path?;
        if path.call_method0("is_dir")?.is_truthy()?
            && !path.call_method0("is_symlink")?.is_truthy()?
        {
            remove.call((path,), Some(&options))?;
        }
    }
    Ok(())
}

#[pyfunction]
pub(crate) fn chat_pdf_finished<'py>(
    process: &Obj<'py>,
    argv: &Obj<'py>,
    timeout: &Obj<'py>,
    cancel: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = process.py();
    let app = py.import("chat_exports")?;
    let subprocess = app.getattr("subprocess")?;
    let monotonic = app.getattr("time")?.getattr("monotonic")?;
    if !dialog_pdf_wait(process, timeout.extract()?, cancel, &monotonic)? {
        let os = app.getattr("os")?;
        let killed = if os.getattr("name")?.eq("posix")? {
            let signal = py.import("signal")?.getattr("SIGKILL")?;
            os.call_method1("killpg", (process.getattr("pid")?, signal))
        } else {
            process.call_method0("kill")
        };
        if let Err(e) = killed {
            if !e.is_instance_of::<PyProcessLookupError>(py) {
                return Err(e);
            }
        }
        return Err(PyErr::from_value(
            subprocess.call_method1("TimeoutExpired", (argv, timeout))?,
        ));
    }
    subprocess.call_method1("CompletedProcess", (argv, process.getattr("returncode")?))
}

#[pyfunction]
fn chat_pdf_slot(user: i64) -> Task {
    Task::new(move |io| async move {
        let running = Python::attach(|py| -> PyResult<_> {
            let app = py.import("chat_exports")?;
            let running = app.getattr("RUNNING")?.cast_into::<PySet>()?;
            dialog_pdf_reserve(&running, user, &app.getattr("HTTPException")?)?;
            Ok(running.unbind())
        })?;
        let done = io.emit(Python::attach(|py| py.None())).await;
        Python::attach(|py| {
            running.bind(py).discard(user)?;
            done?;
            Ok(py.None())
        })
    })
}

#[pyfunction]
pub(crate) fn chat_export_check(
    request: Value,
    chat: Value,
    agent: Option<(Value, Value)>,
) -> Task {
    Task::new(move |io| async move {
        if let Some((aid, pid)) = agent {
            let reply = io
                .wait(|py| {
                    let code = py.import("claude_code")?;
                    code.call_method1("own_agent", (&request, &aid))?;
                    let options =
                        obj!(py,"project"=>pid,"chat"=>chat,"before"=>py.None(),"limit"=>1);
                    code.call_method("ask", (request, aid, "history"), Some(&options))
                })
                .await?;
            Python::attach(|py| {
                py.import("chat_shares")?
                    .call_method1("unreadable", (reply,))
                    .map(Bound::unbind)
            })
        } else {
            Python::attach(|py| {
                let app = py.import("chat")?;
                let row = app.call_method1("_chat_row", (uid(request.bind(py))?, chat))?;
                app.call_method1("unprotected", (row,))?;
                Ok(py.None())
            })
        }
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(chat_printable, m)?)?;
    m.add_function(wrap_pyfunction!(chat_clean_exports, m)?)?;
    m.add_function(wrap_pyfunction!(chat_pdf_finished, m)?)?;
    m.add_function(wrap_pyfunction!(chat_pdf_slot, m)?)?;
    m.add_function(wrap_pyfunction!(chat_export_check, m)?)?;
    Ok(())
}
