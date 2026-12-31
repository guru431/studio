//! Пауза между переподключениями и завершение каналов Open WebUI.
use super::{Task, Value};
use crate::integration_flows::owui_connect_socket;
use crate::owui_link_state::owui_settled;
use crate::owui_transport::owui_join;
use pyo3::exceptions::PyException;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PySet, PyString};

#[pyfunction]
fn owui_pause(link: Value, seconds: Value) -> Task {
    Task::new(move |io| async move {
        let (sleep, wake) = Python::attach(|py| -> PyResult<_> {
            let schedule = py.import("asyncio")?.getattr("ensure_future")?;
            let sleeper =
                schedule.call1((py.import("clock")?.call_method1("SLEEP", (seconds,))?,))?;
            let waker = schedule.call1((link.bind(py).getattr("wake")?.call_method0("wait")?,))?;
            Ok((sleeper.unbind(), waker.unbind()))
        })?;
        let waited = io
            .wait(|py| {
                let aio = py.import("asyncio")?;
                let first = obj!(py, "return_when"=>aio.getattr("FIRST_COMPLETED")?);
                aio.call_method("wait", (PySet::new(py, [&sleep, &wake])?,), Some(&first))
            })
            .await;
        io.wait(|py| {
            sleep.call_method0(py, "cancel")?;
            wake.call_method0(py, "cancel")?;
            link.bind(py).getattr("wake")?.call_method0("clear")?;
            py.import("asyncio")?.call_method(
                "gather",
                (sleep, wake),
                Some(&obj!(py, "return_exceptions"=>true)),
            )
        })
        .await?;
        waited.map(|_| Python::attach(|py| py.None()))
    })
}

#[pyfunction]
fn owui_close_transport(link: Value) -> Task {
    Task::new(move |io| async move {
        let transport = Python::attach(|py| -> PyResult<_> {
            let transport = link.getattr(py, "transport")?;
            link.setattr(py, "transport", py.None())?;
            Ok(transport)
        })?;
        if !Python::attach(|py| transport.is_none(py)) {
            let result = io.wait(|py| transport.bind(py).call_method0("close")).await;
            if let Err(e) = result {
                if !Python::attach(|py| e.is_instance_of::<PyException>(py)) {
                    return Err(e);
                }
            }
        }
        Ok(Python::attach(|py| py.None()))
    })
}

#[pyfunction]
fn owui_receive_frame(link: Value, timeout: Value) -> Task {
    Task::new(move |io| async move {
        loop {
            let frame = io
                .wait(|py| {
                    let receive = link.bind(py).getattr("transport")?.call_method0("recv")?;
                    py.import("asyncio")?
                        .call_method1("wait_for", (receive, &timeout))
                })
                .await?;
            if Python::attach(|py| frame.bind(py).is_instance_of::<PyString>()) {
                return Ok(frame);
            }
        }
    })
}

#[pyfunction]
fn connect(_errors: Value, link: Value, account: Value) -> Task {
    owui_connect_socket(link, account)
}

#[pyfunction]
fn owui_open_link(link: Value) -> Task {
    Task::new(move |io| async move {
        let acc = Python::attach(|py| {
            let link = link.bind(py);
            let previous = link.getattr("acc")?;
            let current = py.import("owui")?.call_method1(
                "load",
                (previous.getattr("user_id")?, previous.getattr("id")?),
            )?;
            link.setattr("acc", &current)?;
            Ok::<_, PyErr>(current.unbind())
        })?;
        let token = io
            .wait(|py| {
                let errors = py.import("owui")?.call_method1("_errors", (&acc,))?;
                py.import("studio_native")?.call_method1(
                    "within",
                    (errors, wrap_pyfunction!(connect, py)?, &link, &acc),
                )
            })
            .await?;
        io.wait(|py| {
            let app = py.import("owui_link")?;
            let limits = (
                app.getattr("MIN_SILENCE_SEC")?.extract()?,
                app.getattr("MAX_SILENCE_SEC")?.extract()?,
                app.getattr("SILENCE_SEC")?.extract()?,
            );
            let join = owui_join(
                link.clone_ref(py),
                token,
                app.getattr("CONNECT_WAIT_SEC")?.unbind(),
                limits,
                app.getattr("REFUSAL")?.unbind(),
                app.getattr("_Dropped")?.unbind(),
            );
            py.import("studio_native")?.call_method1("execute", (join,))
        })
        .await?;
        Python::attach(|py| {
            py.import("owui_link")?.getattr("log")?.call_method1(
                "info",
                ("owui %d: соединение установлено", acc.getattr(py, "id")?),
            )?;
            owui_settled(link.bind(py), &py.import("asyncio")?.getattr("Event")?)?;
            Ok(py.None())
        })
    })
}

#[pyfunction]
fn owui_shutdown_link(link: Value) -> Task {
    Task::new(move |io| async move {
        let task = Python::attach(|py| -> PyResult<_> {
            let task = link.bind(py).getattr("task")?;
            if task.call_method0("done")?.is_truthy()? {
                return Ok(None);
            }
            task.call_method0("cancel")?;
            Ok(Some(task.unbind()))
        })?;
        if let Some(task) = task {
            // Отменённая задача может сама завершить закрытие транспорта.
            let _ = io.wait(|py| Ok(task.into_bound(py))).await;
        }
        io.wait(|py| link.bind(py).call_method0("_close_transport"))
            .await
    })
}

#[pyfunction]
fn owui_shutdown() -> Task {
    Task::new(move |io| async move {
        let accounts = Python::attach(|py| {
            let app = py.import("owui_link")?;
            app.getattr("WAITING")?.call_method0("clear")?;
            app.getattr("LINKS")?
                .cast::<PyDict>()?
                .keys()
                .extract::<Vec<Value>>()
        })?;
        for aid in accounts {
            let result = io
                .wait(|py| py.import("owui_link")?.call_method1("drop_account", (aid,)))
                .await;
            if let Err(e) = result {
                if !Python::attach(|py| e.is_instance_of::<PyException>(py)) {
                    return Err(e);
                }
            }
        }
        Ok(Python::attach(|py| py.None()))
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(owui_pause, m)?)?;
    m.add_function(wrap_pyfunction!(owui_close_transport, m)?)?;
    m.add_function(wrap_pyfunction!(owui_receive_frame, m)?)?;
    m.add_function(wrap_pyfunction!(owui_open_link, m)?)?;
    m.add_function(wrap_pyfunction!(owui_shutdown_link, m)?)?;
    m.add_function(wrap_pyfunction!(owui_shutdown, m)?)
}
