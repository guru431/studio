//! Локальные сокеты Office и звука. Таймауты исполняются в задаче самого обработчика,
//! поэтому внешняя отмена при остановке службы продолжает распространяться.
use crate::{
    async_task::{Io, Task, Value},
    document_conversion::office_find_converter,
    processing_flows::processing_workers::receive_office,
};
use pyo3::exceptions::{PyEOFError, PyOSError, PyOverflowError, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict};
use std::future::Future;

/// asyncio.timeout преобразует в TimeoutError только собственную отмену.
/// Выходу из контекста передаём и исключения чтения, и отмену извне.
pub(super) async fn timeout<T, F: Future<Output = PyResult<T>>>(
    io: &Io,
    seconds: f64,
    run: impl FnOnce(Value) -> F,
) -> PyResult<T> {
    let timer = Python::attach(|py| {
        py.import("asyncio")?
            .call_method1("timeout", (seconds,))
            .map(Bound::unbind)
    })?;
    let token = io
        .wait(|py| timer.bind(py).call_method0("__aenter__"))
        .await?;
    let result = run(token).await;
    io.wait(|py| match &result {
        Err(err) => timer.bind(py).call_method1(
            "__aexit__",
            (err.get_type(py), err.value(py), err.traceback(py)),
        ),
        Ok(_) => timer
            .bind(py)
            .call_method1("__aexit__", (py.None(), py.None(), py.None())),
    })
    .await?;
    result
}

#[pyfunction]
fn worker_open_listener(root: Value, audio: bool, serve: Value) -> Task {
    Task::new(move |io| async move {
        let config = Python::attach(|py| -> PyResult<_> {
            let app = py.import(if audio {
                "audio_worker"
            } else {
                "office_preview"
            })?;
            let socket = app.getattr("SOCKET")?;
            let which = app.getattr("shutil")?.getattr("which")?;
            let partial = py.import("functools")?.getattr("partial")?;
            let semaphore = py.import("asyncio")?.getattr("Semaphore")?;
            let (path, handler) = if audio {
                let binary = which.call1((app.getattr("audio")?.getattr("FFMPEG")?,))?;
                if !binary.is_truthy()? {
                    return Ok(None);
                }
                let path = root.bind(py).call_method1("joinpath", (socket,))?;
                path.call_method("unlink", (), Some(&obj!(py, "missing_ok"=>true)))?;
                let slots = semaphore.call1((app.getattr("SLOTS")?,))?;
                (path, partial.call1((serve, root, binary, slots))?)
            } else {
                let os = app.getattr("os")?;
                let Some((binary, path)) = office_find_converter(
                    root.bind(py),
                    &socket,
                    &which,
                    &os.getattr("access")?,
                    &os.getattr("X_OK")?,
                )?
                else {
                    return Ok(None);
                };
                (
                    path,
                    partial.call1((serve, binary, semaphore.call1((1,))?))?,
                )
            };
            Ok(Some((path.unbind(), handler.unbind())))
        })?;
        let Some((path, handler)) = config else {
            return Ok(Python::attach(|py| py.None()));
        };
        let server = io
            .wait(|py| {
                let aio = py.import("asyncio")?;
                if audio {
                    aio.call_method(
                        "start_unix_server",
                        (handler, path.bind(py).str()?),
                        Some(&obj!(py, "limit"=>4096)),
                    )
                } else {
                    aio.call_method1("start_unix_server", (handler, &path))
                }
            })
            .await?;
        Python::attach(|py| path.call_method1(py, "chmod", (0o600,)))?;
        Ok(server)
    })
}

async fn office_reply(
    io: &Io,
    binary: Value,
    slots: Value,
    reader: Value,
    writer: &Value,
    size: usize,
) -> PyResult<()> {
    Python::attach(|py| {
        if slots.bind(py).call_method0("locked")?.is_truthy()? {
            return Err(PyErr::from_value(
                py.import("office_preview")?.call_method0("PreviewError")?,
            ));
        }
        Ok(())
    })?;
    io.wait(|py| slots.bind(py).call_method0("acquire")).await?;
    let result = receive_office(io.clone(), reader, binary).await;
    Python::attach(|py| slots.call_method0(py, "release"))?;
    let pdf = result?;
    if Python::attach(|py| pdf.is_none(py)) {
        return Ok(());
    }
    io.wait(|py| {
        let length = pdf.bind(py).len()?.into_pyobject(py)?;
        let header = length.call_method1("to_bytes", (size, "big"))?;
        writer.call_method1(py, "write", (header,))?;
        writer.call_method1(py, "write", (pdf,))?;
        writer.bind(py).call_method0("drain")
    })
    .await
    .map(drop)
}

#[pyfunction]
fn office_serve_client(binary: Value, slots: Value, reader: Value, writer: Value) -> Task {
    Task::new(move |io| async move {
        let (seconds, size) = Python::attach(|py| -> PyResult<(f64, usize)> {
            let app = py.import("office_preview")?;
            Ok((
                app.getattr("TIMEOUT")?.extract()?,
                app.getattr("SIZE_BYTES")?.extract()?,
            ))
        })?;
        let result = timeout(&io, seconds, |_| {
            office_reply(&io, binary, slots, reader, &writer, size)
        })
        .await;
        Python::attach(|py| {
            let accepted = result.or_else(|e| {
                if e.is_instance_of::<PyOSError>(py)
                    || e.is_instance_of::<PyEOFError>(py)
                    || e.is_instance(py, &py.import("office_preview")?.getattr("PreviewError")?)
                {
                    writer
                        .call_method1(py, "write", (PyBytes::new(py, &vec![0; size]),))
                        .map(drop)
                } else {
                    Err(e)
                }
            });
            writer.call_method0(py, "close")?;
            accepted.map(|()| py.None())
        })
    })
}

async fn audio_reply(
    io: &Io,
    root: Value,
    binary: Value,
    slots: Value,
    reader: Value,
    writer: &Value,
    started: &mut bool,
) -> PyResult<()> {
    io.wait(|py| slots.bind(py).call_method0("acquire")).await?;
    let result = async {
        let data = io
            .wait(|py| {
                py.import("audio_worker")?
                    .call_method1("_serve_job", (root, binary, reader))
            })
            .await?;
        if !Python::attach(|py| data.is_none(py)) {
            *started = true;
            io.wait(|py| {
                let packet = PyBytes::new(py, b"+").add(data)?;
                writer.call_method1(py, "write", (packet,))?;
                writer.bind(py).call_method0("drain")
            })
            .await?;
        }
        Ok(())
    }
    .await;
    Python::attach(|py| slots.call_method0(py, "release"))?;
    result
}

#[pyfunction]
fn audio_serve_client(
    root: Value,
    binary: Value,
    slots: Value,
    reader: Value,
    writer: Value,
) -> Task {
    Task::new(move |io| async move {
        let seconds = Python::attach(|py| -> PyResult<f64> {
            py.import("audio")?.getattr("TIMEOUT_SEC")?.extract()
        })?;
        let mut started = false;
        let result = timeout(&io, seconds, |_| {
            audio_reply(&io, root, binary, slots, reader, &writer, &mut started)
        })
        .await;
        Python::attach(|py| {
            let accepted = result.or_else(|e| {
                if !(e.is_instance_of::<PyOSError>(py)
                    || e.is_instance_of::<PyEOFError>(py)
                    || e.is_instance_of::<PyValueError>(py)
                    || e.is_instance_of::<PyTypeError>(py)
                    || e.is_instance_of::<PyOverflowError>(py)
                    || e.is_instance(py, &py.import("audio")?.getattr("AudioError")?))
                {
                    return Err(e);
                }
                // После начала положительного ответа нельзя дописать отрицательное подтверждение.
                if !started {
                    writer.call_method1(py, "write", (PyBytes::new(py, b"-"),))?;
                }
                Ok(())
            });
            writer.call_method0(py, "close")?;
            accepted.map(|()| py.None())
        })
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(worker_open_listener, m)?)?;
    m.add_function(wrap_pyfunction!(office_serve_client, m)?)?;
    m.add_function(wrap_pyfunction!(audio_serve_client, m)?)
}
