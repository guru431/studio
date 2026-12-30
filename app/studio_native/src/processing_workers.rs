//! Протоколы воркеров аудио, Office и локального посредника. Отмена
//! клиентского соединения останавливает запущенную операцию до удаления файлов.
use crate::{
    agent_json::json_decode,
    async_task::{Io, Task, Value},
    broker_policy::broker_worker_packet,
    document_steps::{office_header, office_size},
    media_runner::worker_job_services,
    recording_operations::recording_worker_reply,
};
use pyo3::exceptions::{PyFileNotFoundError, PyProcessLookupError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyTuple};

async fn send_audio(
    io: &Io,
    transfer: &Value,
    reader: Value,
    writer: &Value,
    options: Value,
    destination: Value,
) -> PyResult<Value> {
    io.wait(|py| {
        transfer
            .bind(py)
            .call_method1("submit", (writer, options))?;
        writer.bind(py).call_method0("drain")
    })
    .await?;
    let ack = io
        .wait(|py| reader.bind(py).call_method1("readexactly", (1,)))
        .await?;
    Python::attach(|py| transfer.call_method1(py, "acknowledge", (ack,)))?;
    loop {
        let part = io
            .wait(|py| reader.bind(py).call_method1("read", (65536,)))
            .await?;
        if !Python::attach(|py| part.is_truthy(py))? {
            break;
        }
        Python::attach(|py| transfer.call_method1(py, "append", (part,)))?;
    }
    if !Python::attach(|py| destination.is_none(py)) {
        io.wait(|py| {
            let worker = py.import("audio_worker")?;
            py.import("audio")?.call_method1(
                "file_io",
                (
                    transfer.getattr(py, "copy_result")?,
                    destination,
                    worker.getattr("TYPES")?,
                    worker.getattr("media_spool")?,
                ),
            )
        })
        .await?;
    }
    Python::attach(|py| transfer.call_method0(py, "take"))
}

#[pyfunction]
fn audio_send_worker(
    transfer: Value,
    socket: Value,
    sources: Value,
    destination: Value,
    options: Value,
) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            let worker = py.import("audio_worker")?;
            py.import("audio")?.call_method1(
                "file_io",
                (
                    transfer.getattr(py, "stage")?,
                    sources,
                    worker.getattr("PARTS_MAX")?,
                    worker.getattr("media_spool")?.getattr("OUTPUT_MAX")?,
                ),
            )
        })
        .await?;
        let pair = io
            .wait(|py| {
                let limit = py.import("audio_worker")?.getattr("RESULT_MAX")?.add(1)?;
                py.import("asyncio")?.call_method(
                    "open_unix_connection",
                    (socket,),
                    Some(&obj!(py,"limit"=>limit)),
                )
            })
            .await?;
        let (reader, writer): (Value, Value) = Python::attach(|py| pair.extract(py))?;
        let response = send_audio(&io, &transfer, reader, &writer, options, destination).await;
        Python::attach(|py| writer.call_method0(py, "close"))?;
        response
    })
}

// Если оба завершились в одном проходе, отключение клиента имеет приоритет.
// Стадия передачи файла в аудиоворкере определяет, кто удалит каталог.
async fn watch_client(
    io: &Io,
    work: Value,
    disconnected: Value,
    folder: Option<Value>,
) -> PyResult<Value> {
    let result = async {
        io.wait(|py| {
            let aio = py.import("asyncio")?;
            aio.call_method(
                "wait",
                ((&work, &disconnected),),
                Some(&obj!(py,"return_when"=>aio.getattr("FIRST_COMPLETED")?)),
            )
        })
        .await?;
        Python::attach(|py| {
            if folder.is_some() {
                recording_worker_reply(
                    work.bind(py),
                    disconnected.bind(py),
                    py.import("audio_worker")?
                        .getattr("RESULT_MAX")?
                        .extract()?,
                    &py.import("audio")?.getattr("AudioError")?,
                )
                .map(|data| data.map_or_else(|| py.None(), Bound::unbind))
            } else if disconnected.bind(py).call_method0("done")?.is_truthy()? {
                Ok(py.None())
            } else {
                work.call_method0(py, "result")
            }
        })
    }
    .await;
    io.wait(|py| {
        work.call_method0(py, "cancel")?;
        disconnected.call_method0(py, "cancel")?;
        py.import("asyncio")?.call_method(
            "gather",
            (&work, &disconnected),
            Some(&obj!(py,"return_exceptions"=>true)),
        )
    })
    .await?;
    if let Some(folder) = folder {
        let copy = Python::attach(|py| -> PyResult<_> {
            Ok(result.as_ref().is_ok_and(|data| !data.is_none(py))
                && disconnected
                    .bind(py)
                    .call_method0("cancelled")?
                    .is_truthy()?)
        })?;
        if !copy {
            io.wait(|py| {
                py.import("audio")?.call_method1(
                    "file_io",
                    (py.import("shutil")?.getattr("rmtree")?, folder, true),
                )
            })
            .await?;
        }
    }
    result
}

#[pyfunction]
fn audio_receive_worker(work: Value, disconnected: Value, folder: Value) -> Task {
    Task::new(move |io| async move { watch_client(&io, work, disconnected, Some(folder)).await })
}

#[pyfunction]
fn office_send_worker(socket: Value, header: Value, data: Value) -> Task {
    Task::new(move |io| async move {
        let pair = io
            .wait(|py| {
                py.import("asyncio")?
                    .call_method1("open_unix_connection", (socket,))
            })
            .await?;
        let (reader, writer): (Value, Value) = Python::attach(|py| pair.extract(py))?;
        let response = async {
            io.wait(|py| {
                writer.call_method1(py, "write", (header,))?;
                writer.call_method1(py, "write", (data,))?;
                writer.bind(py).call_method0("drain")
            })
            .await?;
            let answer = io
                .wait(|py| {
                    reader.bind(py).call_method1(
                        "readexactly",
                        (py.import("office_preview")?.getattr("SIZE_BYTES")?,),
                    )
                })
                .await?;
            io.wait(|py| {
                let app = py.import("office_preview")?;
                let Some(size) =
                    office_size(answer.bind(py).extract()?, app.getattr("LIMIT")?.extract()?)
                else {
                    return Err(PyErr::from_value(app.call_method0("PreviewError")?));
                };
                reader.bind(py).call_method1("readexactly", (size,))
            })
            .await
        }
        .await;
        Python::attach(|py| writer.call_method0(py, "close"))?;
        response
    })
}

#[pyfunction]
fn office_receive_worker(reader: Value, binary: Value) -> Task {
    Task::new(move |io| async move {
        let packet = io
            .wait(|py| {
                reader.bind(py).call_method1(
                    "readexactly",
                    (py.import("office_preview")?.getattr("REQUEST_BYTES")?,),
                )
            })
            .await?;
        let (index, size) = Python::attach(|py| {
            let app = py.import("office_preview")?;
            match office_header(
                packet.bind(py).extract()?,
                app.getattr("PAIRS")?.len()?,
                app.getattr("LIMIT")?.extract()?,
            ) {
                Some(header) => Ok(header),
                None => Err(PyErr::from_value(app.call_method0("PreviewError")?)),
            }
        })?;
        let data = io
            .wait(|py| reader.bind(py).call_method1("readexactly", (size,)))
            .await?;
        let (work, disconnected) = Python::attach(|py| -> PyResult<_> {
            let app = py.import("office_preview")?;
            let pair = app.getattr("PAIRS")?.get_item(index)?;
            let create = py.import("asyncio")?.getattr("create_task")?;
            let render = app.call_method1(
                "render",
                (data, pair.get_item(0)?, binary, pair.get_item(1)?),
            )?;
            let work = create.call1((render,))?;
            let disconnected = create.call1((reader.bind(py).call_method1("read", (1,))?,))?;
            Ok((work.unbind(), disconnected.unbind()))
        })?;
        watch_client(&io, work, disconnected, None).await
    })
}

#[pyfunction]
fn office_run_steps(steps: Value, env: Value, folder: Value) -> Task {
    Task::new(move |io| async move {
        loop {
            let command = Python::attach(|py| steps.call_method0(py, "current"))?;
            if !Python::attach(|py| command.is_truthy(py))? {
                break;
            }
            let proc = io
                .wait(|py| {
                    let aio = py.import("asyncio")?;
                    let null = aio.getattr("subprocess")?.getattr("DEVNULL")?;
                    let argv = PyTuple::new(py, command.extract::<Vec<Value>>(py)?)?;
                    let options = obj!(py,
                        "env" => &env, "cwd" => &folder, "start_new_session" => true,
                        "stdin" => &null, "stdout" => &null, "stderr" => null,
                    );
                    aio.call_method("create_subprocess_exec", argv, Some(&options))
                })
                .await?;
            let result = io.wait(|py| proc.bind(py).call_method0("wait")).await;
            if Python::attach(|py| -> PyResult<_> {
                Ok(proc.bind(py).getattr("returncode")?.is_none())
            })? {
                Python::attach(|py| {
                    let pid = proc.bind(py).getattr("pid")?;
                    let kill = py.import("signal")?.getattr("SIGKILL")?;
                    match py.import("os")?.call_method1("killpg", (pid, kill)) {
                        Err(e) if !e.is_instance_of::<PyProcessLookupError>(py) => Err(e),
                        _ => Ok(()),
                    }
                })?;
                io.wait(|py| proc.bind(py).call_method0("wait")).await?;
            }
            Python::attach(|py| -> PyResult<()> {
                if !steps
                    .bind(py)
                    .call_method1("complete", (result?,))?
                    .is_truthy()?
                {
                    return Err(PyErr::from_value(
                        py.import("office_preview")?.call_method0("PreviewError")?,
                    ));
                }
                Ok(())
            })?;
        }
        Ok(Python::attach(|py| py.None()))
    })
}

#[pyfunction]
fn worker_broker_request(path: Value, services: Option<(String, Value)>) -> Task {
    Task::new(move |io| async move {
        let pair = io
            .wait(|py| {
                let socket = path
                    .bind(py)
                    .getattr("parent")?
                    .call_method1("joinpath", ("egress.sock",))?;
                py.import("asyncio")?
                    .call_method1("open_unix_connection", (socket,))
            })
            .await?;
        let (reader, writer): (Value, Value) = Python::attach(|py| pair.extract(py))?;
        let result = async {
            io.wait(|py| {
                let mode = if services.is_some() { b"C" } else { b"A" };
                let packet = broker_worker_packet(mode, &path.bind(py).getattr("name")?, b"")?;
                writer.call_method1(py, "write", (packet,))?;
                writer.bind(py).call_method0("drain")
            })
            .await?;
            if let Some((proxy, key)) = services {
                let reply = io
                    .wait(|py| {
                        py.import("asyncio")?.call_method1(
                            "wait_for",
                            (reader.call_method1(py, "read", (4096,))?, 5),
                        )
                    })
                    .await?;
                Python::attach(|py| {
                    let counts = json_decode(reply.bind(py))?;
                    worker_job_services(counts.cast()?, &proxy, key.bind(py))
                        .map(|result| result.into_any().unbind())
                })
            } else {
                io.wait(|py| reader.bind(py).call_method1("readexactly", (1,)))
                    .await
            }
        }
        .await;
        Python::attach(|py| writer.call_method0(py, "close"))?;
        result
    })
}

#[pyfunction]
fn media_worker_loop(app: Value, queue: Value, stop: Value) -> Task {
    Task::new(move |io| async move {
        while !Python::attach(|py| stop.bind(py).call_method0("is_set")?.is_truthy())? {
            if Python::attach(|py| {
                let app = app.bind(py);
                queue
                    .bind(py)
                    .call_method1(
                        "maintenance",
                        (app.getattr("reap")?, app.getattr("os")?.getattr("environ")?),
                    )?
                    .is_truthy()
            })? {
                let binary = io
                    .wait(|py| {
                        py.import("asyncio")?.call_method1(
                            "to_thread",
                            (
                                app.bind(py).getattr("ytdlp_versions")?.getattr("active")?,
                                "yt-dlp",
                            ),
                        )
                    })
                    .await?;
                if Python::attach(|py| {
                    queue
                        .bind(py)
                        .call_method1("changed", (&binary,))?
                        .is_truthy()
                })? {
                    let version = io
                        .wait(|py| {
                            py.import("asyncio")?.call_method1(
                                "to_thread",
                                (app.getattr(py, "version")?, &binary, "--version"),
                            )
                        })
                        .await?;
                    Python::attach(|py| queue.call_method1(py, "update", (binary, version)))?;
                }
            }
            let selected = match Python::attach(|py| queue.call_method0(py, "select")) {
                Err(e) if Python::attach(|py| e.is_instance_of::<PyFileNotFoundError>(py)) => {
                    continue;
                }
                other => other?,
            };
            if !Python::attach(|py| selected.is_none(py)) {
                let allowed = io
                    .wait(|py| app.bind(py).call_method1("job_allowed", (&selected,)))
                    .await?;
                Python::attach(|py| {
                    queue.call_method1(py, "launch", (selected, allowed, app.getattr(py, "Job")?))
                })?;
            }
            io.wait(|py| {
                queue.call_method0(py, "heartbeat")?;
                py.import("asyncio")?.call_method1("sleep", (1,))
            })
            .await?;
        }
        Ok(Python::attach(|py| py.None()))
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(audio_send_worker, m)?)?;
    m.add_function(wrap_pyfunction!(audio_receive_worker, m)?)?;
    m.add_function(wrap_pyfunction!(office_send_worker, m)?)?;
    m.add_function(wrap_pyfunction!(office_receive_worker, m)?)?;
    m.add_function(wrap_pyfunction!(office_run_steps, m)?)?;
    m.add_function(wrap_pyfunction!(worker_broker_request, m)?)?;
    m.add_function(wrap_pyfunction!(media_worker_loop, m)?)
}
