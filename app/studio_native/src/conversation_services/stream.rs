//! Выбор канала хода, начало выполнения инструментов и завершение SSE.
use crate::async_task::{Task, Value};
use crate::conversation::tool_message;
use crate::conversation_flows::{
    chat_cleaner_events, chat_drive_rounds, chat_gateway_round, chat_mcp_round,
};
use crate::stream_round::stream_sse;
use pyo3::IntoPyObjectExt;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySlice, PyTuple};

#[pyfunction]
pub(crate) fn chat_model_round(
    py: Python<'_>,
    task: Value,
    payload: Value,
    offer: (bool, bool),
    mode: (bool, bool),
) -> PyResult<Task> {
    Ok(if task.getattr(py, "mcp_model_sid")?.is_none(py) {
        chat_gateway_round(task, payload, offer, mode)
    } else {
        chat_mcp_round(task, payload, mode)
    })
}

#[pyfunction]
pub(crate) fn chat_model_stream(py: Python<'_>, task: Value) -> PyResult<Task> {
    let conn = task.bind(py).getattr("conn")?;
    Ok(
        if !conn.is_none() && conn.getattr("cleaner")?.is_truthy()? {
            chat_cleaner_events(task)
        } else {
            chat_drive_rounds(task)
        },
    )
}

#[pyfunction]
pub(crate) fn chat_free_images(task: Value) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            let app = py.import("chat_stream")?;
            let task = task.bind(py);
            let prefix = PySlice::new(py, 0, 8, 1);
            app.getattr("chat_limits")?.getattr("log")?.call_method1(
                "info",
                (
                    "чат %s: ответ %s — освобождаю модели картинок",
                    task.getattr("chat_id")?.get_item(&prefix)?,
                    task.getattr("message_id")?.get_item(prefix)?,
                ),
            )?;
            app.getattr("images")?
                .call_method1("free_models", (task.getattr("conn")?,))
        })
        .await
    })
}

#[pyfunction]
pub(crate) fn chat_send_tools(task: Value, calls: Py<PyList>, text: Value) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            let task = task.bind(py);
            let args = py.import("web")?.getattr("args_of")?;
            // В историю для vLLM записываются только корректные JSON-аргументы.
            let step = tool_message(
                calls.bind(py),
                text.bind(py),
                task.getattr("steps")?.len()?,
                &args,
            )?;
            task.getattr("messages")?.call_method1("append", (step,))?;
            task.call_method1("_calls", (calls, 0))
        })
        .await
    })
}

#[pyfunction]
pub(crate) fn chat_call_web(task: Value, call: Value, primary: Value) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            let task = task.bind(py);
            let call = call.bind(py);
            let web = py.import("web")?;
            // Ключ Exa запрашивается самим инструментом при разрешённом поиске.
            let key = py.import("functools")?.call_method1("partial",(web.getattr("exa_key")?,task.getattr("user_id")?))?;
            let args = (call.getattr("name")?,call.getattr("arguments")?,key,task.getattr("tools")?,task.getattr("known")?);
            let options = obj!(py,"primary_search"=>primary,"web_on"=>task.getattr("_web_on")?,"page_cache"=>task.getattr("page_cache")?);
            web.call_method("call",args,Some(&options))
        }).await
    })
}

#[pyfunction]
fn chat_event_response(response: Value, send: Value, args: Py<PyTuple>) -> Task {
    Task::new(move |io| async move {
        let result = io.wait(|py| send.bind(py).call1(args.bind(py))).await;
        // Отмена возможна уже при отправке заголовков, до первого чтения генератора.
        io.wait(|py| {
            let response = response.bind(py);
            response.getattr("st")?.call_method0("disconnect")?;
            response.getattr("body_iterator")?.call_method0("aclose")
        })
        .await?;
        result
    })
}

#[pyfunction]
fn chat_ended_events(question: Value, answer: Value, status: Value) -> Task {
    Task::new(move |io| async move {
        let turn = Python::attach(|py| {
            let data = obj!(py,"user_message_id"=>question,"assistant_message_id"=>answer);
            stream_sse("turn", &data)?.into_py_any(py)
        })?;
        io.emit(turn).await?;
        let done = Python::attach(|py| {
            let data = obj!(py,"status"=>status,"usage"=>py.None(),"gen_ms"=>py.None(),"total_ms"=>py.None());
            stream_sse("done", &data)?.into_py_any(py)
        })?;
        io.emit(done).await?;
        Ok(Python::attach(|py| py.None()))
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(chat_model_round, m)?)?;
    m.add_function(wrap_pyfunction!(chat_model_stream, m)?)?;
    m.add_function(wrap_pyfunction!(chat_free_images, m)?)?;
    m.add_function(wrap_pyfunction!(chat_send_tools, m)?)?;
    m.add_function(wrap_pyfunction!(chat_call_web, m)?)?;
    m.add_function(wrap_pyfunction!(chat_event_response, m)?)?;
    m.add_function(wrap_pyfunction!(chat_ended_events, m)?)?;
    Ok(())
}
