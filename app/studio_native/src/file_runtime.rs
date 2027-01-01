//! Операции в пуле asyncio. Отмена не должна оставлять занятый файл или открытый канал.
use crate::async_task::{Task, Value};
use pyo3::exceptions::PyProcessLookupError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyTuple};

fn cancelled(py: Python<'_>, e: &PyErr) -> PyResult<bool> {
    Ok(e.is_instance(py, &py.import("asyncio")?.getattr("CancelledError")?))
}

#[pyfunction]
fn file_run_blocking(action: Value, args: Vec<Value>, dispose: Value) -> Task {
    Task::new(move |io| async move {
        let task = Python::attach(|py| {
            let runtime = py.import("asyncio")?;
            let work = runtime.call_method1(
                "to_thread",
                PyTuple::new(py, std::iter::once(action).chain(args).collect::<Vec<_>>())?,
            )?;
            runtime
                .call_method1("create_task", (work,))
                .map(Bound::unbind)
        })?;
        let e = match io
            .wait(|py| py.import("asyncio")?.call_method1("shield", (&task,)))
            .await
        {
            Err(e) if Python::attach(|py| cancelled(py, &e))? => e,
            other => return other,
        };
        // Повторная отмена может прийти до окончания вызова в потоке.
        while !Python::attach(|py| task.bind(py).call_method0("done")?.is_truthy())? {
            if let Err(next) = io
                .wait(|py| py.import("asyncio")?.call_method1("wait", ((&task,),)))
                .await
            {
                if !Python::attach(|py| cancelled(py, &next))? {
                    return Err(next);
                }
            }
        }
        let clean = Python::attach(|py| -> PyResult<_> {
            let task = task.bind(py);
            Ok(!task.call_method0("cancelled")?.is_truthy()?
                && task.call_method0("exception")?.is_none()
                && dispose.is_truthy(py)?)
        })?;
        if clean {
            io.wait(|py| {
                py.import("async_file")?
                    .call_method1("file_io", (dispose, task.bind(py).call_method0("result")?))
            })
            .await?;
        }
        Err(e)
    })
}

#[pyfunction]
fn discard_reader(file: &Bound<'_, PyAny>) -> PyResult<()> {
    file.call_method0("close")?;
    Ok(())
}

#[pyfunction]
fn file_open_context(path: Value) -> Task {
    Task::new(move |io| async move {
        let reader = io
            .wait(|py| {
                let options = obj!(py, "dispose"=>wrap_pyfunction!(discard_reader, py)?);
                py.import("async_file")?.call_method(
                    "file_io",
                    (path.getattr(py, "open")?, "rb"),
                    Some(&options),
                )
            })
            .await?;
        let result = io.emit(Python::attach(|py| reader.clone_ref(py))).await;
        // Закрываем файл также при GeneratorExit и отмене клиента.
        io.wait(|py| {
            py.import("async_file")?
                .call_method1("file_io", (reader.getattr(py, "close")?,))
        })
        .await?;
        result?;
        Ok(Python::attach(|py| py.None()))
    })
}

#[pyfunction]
fn process_communicate(process: Value, timeout: Value) -> Task {
    Task::new(move |io| async move {
        let result = io
            .wait(|py| {
                py.import("asyncio")?.call_method1(
                    "wait_for",
                    (process.bind(py).call_method0("communicate")?, timeout),
                )
            })
            .await;
        if result.is_err() {
            io.wait(|py| {
                let proc = process.bind(py);
                if let Err(e) = proc.call_method0("kill") {
                    if !e.is_instance_of::<PyProcessLookupError>(py) {
                        return Err(e);
                    }
                }
                // Потомок может удерживать каналы даже после выхода процесса.
                let transport = proc.getattr("_transport")?;
                for fd in [1, 2] {
                    transport
                        .call_method1("get_pipe_transport", (fd,))?
                        .call_method0("close")?;
                }
                proc.call_method0("wait")
            })
            .await?;
        }
        result
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(file_open_context, m)?)?;
    m.add_function(wrap_pyfunction!(file_run_blocking, m)?)?;
    m.add_function(wrap_pyfunction!(process_communicate, m)?)?;
    Ok(())
}
