//! Передача между уже проверенными сторонами. Соединения открывает брокер.
//! Для HTTP-запроса читаем ровно Content-Length, для туннеля — до EOF.
use crate::{
    async_task::{Io, Task, Value},
    broker_session::BrokerBody,
};
use pyo3::prelude::*;
use pyo3::types::PyDict;

async fn write(io: &Io, writer: &Value, part: Value) -> PyResult<()> {
    io.wait(|py| {
        writer.call_method1(py, "write", (part,))?;
        writer.bind(py).call_method0("drain")
    })
    .await?;
    Ok(())
}

#[pyfunction]
fn broker_transfer(reader: Value, writer: Value, length: Option<u64>) -> Task {
    Task::new(move |io| async move {
        if let Some(length) = length {
            let mut chunks = BrokerBody::new(length);
            while let Some(size) = chunks.__next__() {
                let part = io
                    .wait(|py| reader.bind(py).call_method1("readexactly", (size,)))
                    .await?;
                write(&io, &writer, part).await?;
            }
        } else {
            loop {
                let part = io
                    .wait(|py| reader.bind(py).call_method1("read", (65536,)))
                    .await?;
                if !Python::attach(|py| part.is_truthy(py))? {
                    break;
                }
                write(&io, &writer, part).await?;
            }
            Python::attach(|py| -> PyResult<()> {
                if writer.bind(py).call_method0("can_write_eof")?.is_truthy()? {
                    writer.call_method0(py, "write_eof")?;
                }
                Ok(())
            })?;
        }
        Ok(Python::attach(|py| py.None()))
    })
}

#[pyfunction]
fn broker_exchange_channels(
    left: Value,
    left_writer: Value,
    right: Value,
    right_writer: Value,
) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            let app = py.import("media_broker")?;
            let aio = app.getattr("asyncio")?;
            let transfer = |reader: Value, writer: Value| {
                let coroutine = app.call_method1("relay", (reader, writer))?;
                aio.call_method1("create_task", (coroutine,))
                    .map(Bound::unbind)
            };
            let upload = transfer(left, right_writer)?;
            let download = match transfer(right, left_writer) {
                Ok(task) => task,
                Err(e) => {
                    upload.call_method0(py, "cancel")?;
                    return Err(e);
                }
            };
            let exchange = Py::new(py, broker_exchange(upload, download))?;
            py.import("studio_native")?
                .call_method1("execute", (exchange,))
        })
        .await
    })
}

#[pyfunction]
fn broker_exchange(upload: Value, download: Value) -> Task {
    Task::new(move |io| async move {
        let result = async {
            let completed = io
                .wait(|py| {
                    let aio = py.import("asyncio")?;
                    aio.call_method(
                        "wait",
                        ((&upload, &download),),
                        Some(&obj!(py,"return_when"=>aio.getattr("FIRST_COMPLETED")?)),
                    )
                })
                .await?;
            let downloading = Python::attach(|py| -> PyResult<_> {
                let done = completed.bind(py).get_item(0)?;
                for task in done.try_iter()? {
                    task?.call_method0("result")?;
                }
                Ok(!done.contains(&download)?)
            })?;
            if downloading {
                io.wait(|py| Ok(download.bind(py).clone())).await?;
            }
            Ok(Python::attach(|py| py.None()))
        }
        .await;
        io.wait(|py| {
            upload.call_method0(py, "cancel")?;
            download.call_method0(py, "cancel")?;
            py.import("asyncio")?.call_method(
                "gather",
                (&upload, &download),
                Some(&obj!(py,"return_exceptions"=>true)),
            )
        })
        .await?;
        result
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(broker_exchange_channels, m)?)?;
    m.add_function(wrap_pyfunction!(broker_transfer, m)?)?;
    m.add_function(wrap_pyfunction!(broker_exchange, m)?)
}
