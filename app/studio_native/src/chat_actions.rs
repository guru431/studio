//! Встроенные инструменты и отдельные запросы run_part с собственным сроком и счётчиком кругов.
use crate::async_task::{Task, Value};
use crate::dialog_stream_flow::{dialog_part_begin, dialog_part_decision, dialog_part_request};
use crate::sqlite::Obj;
use crate::tool_execution::{turn_part_error, turn_part_finish, turn_part_result};
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::PyException;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet, PySlice, PyString};

type Action<'py> = (Option<Obj<'py>>, Option<Obj<'py>>);

#[pyfunction]
pub(super) fn chat_builtin<'py>(task: &Obj<'py>, call: &Obj<'py>) -> PyResult<Action<'py>> {
    let py = task.py();
    let tools = py.import("chat_tools")?;
    let name = call.getattr("name")?;
    let in_part = task.hasattr("part")? && !task.getattr("part")?.is_none();
    if in_part && tools.getattr("PART_EXCLUDED")?.contains(&name)? {
        let refusal = obj!(py, "kind"=>tools.getattr("KIND_OF")?.get_item(&name)?,
            "error"=>tools.getattr("NOT_IN_PART")?);
        if name.eq("memory_save")? {
            refusal.set_item("action", "save")?;
        }
        return Ok((None, Some(refusal.into_any())));
    }
    let args = || -> PyResult<Obj<'_>> {
        let value = tools.call_method1("_args", (call.getattr("arguments")?,))?;
        Ok(if value.is_truthy()? {
            value
        } else {
            PyDict::new(py).into_any()
        })
    };
    Ok(match name.extract::<&str>()? {
        "run_part" => (
            None,
            Some(tools.call_method1(
                "part_refusal",
                (call, tools.getattr("web")?.getattr("NOT_OFFERED")?),
            )?),
        ),
        "todo_write" => (None, Some(tools.call_method1("_todo", (task, call))?)),
        "memory_save" | "memory_forget" => {
            (Some(tools.call_method1("_memory", (task, call))?), None)
        }
        "knowledge_search" => (Some(tools.call_method1("_knowledge", (task, call))?), None),
        "create_document" => (
            Some(
                tools
                    .getattr("chat_documents")?
                    .call_method1("create", (task, call.getattr("arguments")?))?,
            ),
            None,
        ),
        "sum_table" => (
            None,
            Some(
                tools
                    .getattr("chat_tables")?
                    .call_method1("call", (task, args()?))?,
            ),
        ),
        _ if tools
            .getattr("chat_native_tools")?
            .getattr("NAMES")?
            .contains(&name)? =>
        {
            (
                Some(
                    tools
                        .getattr("chat_native_tools")?
                        .call_method1("call", (task, &name, args()?))?,
                ),
                None,
            )
        }
        _ => {
            let view = tools.call_method1("_ask_view", (call.getattr("arguments")?,))?;
            if view.is_none() {
                (
                    None,
                    Some(obj!(py, "kind"=>"ask", "error"=>tools.getattr("BAD_ARGS")?).into_any()),
                )
            } else {
                let step = obj!(py, "kind"=>"ask", "question"=>view.get_item("question")?);
                let pause = tools
                    .getattr("chat_pending")?
                    .call_method1("pause", (task, "ask", call, view))?;
                (Some(pause), Some(step.into_any()))
            }
        }
    })
}

#[pyclass(module = "studio_native._core")]
struct PartRounds {
    rounds: usize,
    specs: Option<Py<PyList>>,
    #[pyo3(get)]
    text: Py<PyAny>,
    #[pyo3(get)]
    error: Option<Py<PyAny>>,
}

#[pymethods]
impl PartRounds {
    #[new]
    fn new(py: Python<'_>) -> Self {
        Self {
            rounds: 0,
            specs: None,
            text: PyString::new(py, "").into_any().unbind(),
            error: None,
        }
    }

    fn advance<'py>(&mut self, task: &Obj<'py>, response: &Obj<'py>) -> PyResult<Option<Obj<'py>>> {
        let py = task.py();
        let parts = py.import("chat_parts")?;
        let local = parts.getattr("sections")?.getattr("is_local")?;
        if let Some(specs) = self.specs.take() {
            let error = response.get_item(0)?;
            self.text = response.get_item(3)?.unbind();
            if !error.is_none() {
                self.error = Some(error.unbind());
                return Ok(None);
            }
            let decision = dialog_part_decision(
                task,
                specs.bind(py),
                response.get_item(2)?.cast_into()?,
                self.text.bind(py).clone(),
                &response.get_item(1)?,
                &parts.getattr("chat")?,
                &local,
            )?;
            self.text = decision.get_item(3)?.unbind();
            return match decision.get_item(0)?.extract::<&str>()? {
                "stop" => {
                    self.error = decision.get_item(1)?.extract()?;
                    Ok(None)
                }
                "release" => task.call_method0("_free_images").map(Some),
                "wait" => task.call_method0("_wait_card").map(Some),
                _ => {
                    self.rounds += 1;
                    task.call_method1("_tools", (decision.get_item(2)?, self.text.bind(py)))
                        .map(Some)
                }
            };
        }
        // Результат ожидания карты или инструментов. Пустая строка также завершает часть.
        if !response.is_none() {
            self.error = Some(response.clone().unbind());
            return Ok(None);
        }
        let stamp = parts.getattr("clock")?.call_method0("NOW")?;
        if stamp.gt(task.getattr("deadline")?)? || stamp.gt(task.getattr("part_deadline")?)? {
            self.error = Some(parts.getattr("TIME")?.unbind());
            return Ok(None);
        }
        let request = dialog_part_request(
            task,
            self.rounds,
            parts
                .getattr("chat_tools")?
                .getattr("PART_ROUNDS")?
                .extract()?,
            &parts.getattr("_specs")?,
            &parts.getattr("model_options")?.getattr("api_id")?,
            &local,
        )?;
        self.specs = Some(request.get_item(0)?.cast_into()?.unbind());
        task.call_method(
            "_round",
            (request.get_item(1)?, false),
            Some(&obj!(py, "part"=>true)),
        )
        .map(Some)
    }
}

#[pyfunction]
pub(super) fn chat_part_rounds(task: Value) -> Task {
    Task::new(move |io| async move {
        let (mut rounds, mut result) = Python::attach(|py| (PartRounds::new(py), py.None()));
        while let Some(operation) = Python::attach(|py| {
            rounds
                .advance(task.bind(py), result.bind(py))
                .map(|next| next.map(Bound::unbind))
        })? {
            result = io.wait(|py| Ok(operation.into_bound(py))).await?;
        }
        Python::attach(|py| (rounds.error, rounds.text).into_py_any(py))
    })
}

#[pyfunction]
fn chat_part_done<'py>(
    task: &Obj<'py>,
    step: &Bound<'py, PyDict>,
    started: &Obj<'py>,
    text: &Obj<'py>,
    error: &Obj<'py>,
    exception: &Obj<'py>,
) -> PyResult<()> {
    let py = task.py();
    let parts = py.import("chat_parts")?;
    let failed = !exception.is_none();
    let stopped =
        failed && exception.is_instance(&parts.getattr("asyncio")?.getattr("CancelledError")?)?;
    let (error, result) = if failed {
        (
            parts.getattr(if stopped { "STOPPED" } else { "FAILED" })?,
            PyString::new(py, "").into_any(),
        )
    } else {
        turn_part_result(
            text,
            error,
            parts
                .getattr("chat_tools")?
                .getattr("PART_RESULT_MAX")?
                .extract()?,
            &parts.getattr("EMPTY")?,
            &task.getattr("_fit")?,
        )?
    };
    let elapsed = parts.getattr("clock")?.call_method0("NOW")?.sub(started)?;
    let event = turn_part_finish(step, &result, &error, elapsed.extract()?)?;
    if failed {
        task.call_method1("_step", (step,))?;
    } else {
        task.setattr("fresh", true)?;
    }
    task.call_method1("put", ("part", event))?;
    let status = if stopped {
        "остановлена".to_owned()
    } else if failed {
        format!("сбой ({})", exception.get_type().name()?)
    } else {
        step.as_any().get_item("state")?.extract()?
    };
    let prefix = PySlice::new(py, 0, 8, 1);
    parts.getattr("log")?.call_method1(
        "info",
        (
            "чат %s: ответ %s — часть %d: %s, %d мс",
            task.getattr("chat_id")?.get_item(&prefix)?,
            task.getattr("message_id")?.get_item(&prefix)?,
            step.as_any().get_item("n")?,
            status,
            step.as_any().get_item("ms")?,
        ),
    )?;
    Ok(())
}

/// Подмена контекста действует только до окончания части. Возвращаем основной
/// контекст до вызова _fit либо записи ошибки и отмены.
#[pyfunction]
fn chat_run_part(task: Value, call: Value) -> Task {
    Task::new(move |io| async move {
        let (step, state) = Python::attach(|py| -> PyResult<_> {
            let app = py.import("chat_parts")?;
            let tools = app.getattr("chat_tools")?;
            let chat = app.getattr("chat")?;
            let parsed = app.call_method1("_args", (&call,))?;
            let errors = (
                app.getattr("BAD_ARGS")?,
                app.getattr("ONE_PER_ROUND")?,
                app.getattr("LIMIT")?,
            );
            if let Some(reason) =
                turn_part_error(&parsed, task.bind(py), &tools.getattr("PARTS_MAX")?, errors)?
            {
                return Ok((
                    tools
                        .call_method1("part_refusal", (&call, reason))?
                        .unbind(),
                    None,
                ));
            }
            let started = dialog_part_begin(
                task.bind(py),
                &parsed.get_item(0)?,
                chat.getattr("PARTS_TOTAL_SEC")?.extract()?,
                chat.getattr("STREAM_TOTAL_SEC")?.extract()?,
                &app.getattr("clock")?.getattr("NOW")?,
            )?;
            Ok((
                started.get_item(0)?.unbind(),
                Some((
                    parsed.unbind(),
                    started.get_item(1)?.unbind(),
                    started.get_item(2)?.unbind(),
                )),
            ))
        })?;
        let Some((parsed, started, saved)) = state else {
            return Ok(step);
        };
        let result = io
            .wait(|py| {
                let task = task.bind(py);
                let app = py.import("chat_parts")?;
                let job = parsed.bind(py);
                task.setattr(
                    "messages",
                    app.call_method1("_request", (task, job.get_item(0)?, job.get_item(1)?))?,
                )?;
                task.setattr("seen", PySet::empty(py)?)?;
                task.setattr("part", step.bind(py).get_item("n")?)?;
                let deadline = app
                    .getattr("clock")?
                    .call_method0("NOW")?
                    .add(app.getattr("chat")?.getattr("STREAM_TOTAL_SEC")?)?;
                task.setattr("part_deadline", deadline)?;
                app.call_method1("_rounds", (task,))
            })
            .await;
        Python::attach(|py| {
            let task = task.bind(py);
            for (i, attr) in ["messages", "seen", "spec_size", "part_deadline"]
                .iter()
                .enumerate()
            {
                task.setattr(*attr, saved.bind(py).get_item(i)?)?;
            }
            task.setattr("part", py.None())?;
            let none = py.None().into_bound(py);
            let row = step.bind(py).cast()?;
            match result {
                Ok(pair) => {
                    let pair = pair.bind(py);
                    chat_part_done(
                        task,
                        row,
                        started.bind(py),
                        &pair.get_item(1)?,
                        &pair.get_item(0)?,
                        &none,
                    )?;
                }
                Err(err) => {
                    if err.is_instance_of::<PyException>(py)
                        || err.is_instance(py, &py.import("asyncio")?.getattr("CancelledError")?)
                    {
                        chat_part_done(
                            task,
                            row,
                            started.bind(py),
                            &none,
                            &none,
                            err.value(py).as_any(),
                        )?;
                    }
                    return Err(err);
                }
            }
            Ok(step)
        })
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(chat_run_part, m)?)?;
    m.add_class::<PartRounds>()?;
    m.add_function(wrap_pyfunction!(chat_builtin, m)?)?;
    m.add_function(wrap_pyfunction!(chat_part_done, m)?)?;
    Ok(())
}
