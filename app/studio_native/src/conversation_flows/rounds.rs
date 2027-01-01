//! Переходы между кругами, сжатие истории, продолжение паузы и результаты MCP.
use super::{Reply, warning};
use crate::async_task::{Io, Task, Value};
use crate::binary::base64_data;
use crate::chat_calls::ChatCalls;
use crate::chat_execution::{chat_resume_calls, log};
use crate::chat_loop::ChatLoop;
use crate::dialog_streaming::{ChatPictures, dialog_update_summary};
use crate::sqlite::Obj;
use crate::stream_delivery::stream_wait_card;
use crate::streaming::result_images;
use crate::tool_execution::turn_resume_state;
use crate::turn_controls::TurnCompaction;
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::{PyOSError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySlice};

#[pyfunction]
pub(crate) fn chat_wait_card(task: Value) -> Task {
    Task::new(move |io| async move {
        let (now, error) = Python::attach(|py| -> PyResult<_> {
            let task = task.bind(py);
            let now = py.import("clock")?.call_method0("NOW")?.extract()?;
            let holding = py
                .import("ocr")?
                .call_method1("holding", (task.getattr("user_id")?,))?
                .is_truthy()?;
            let result = stream_wait_card(
                task,
                now,
                holding,
                py.import("chat_limits")?.as_any(),
                &py.import("card")?.getattr("info")?,
            )?;
            Ok((now, result.map(Bound::unbind)))
        })?;
        if let Some(error) = error {
            return Ok(error);
        }
        io.wait(|py| {
            py.import("clock")?
                .call_method1("SLEEP", (py.import("chat_limits")?.getattr("RETRY_SEC")?,))
        })
        .await?;
        Python::attach(|py| task.call_method1(py, "_after_card_wait", (now,)))
    })
}

#[pyfunction]
pub(crate) fn chat_ping_loop(task: Value) -> Task {
    Task::new(move |io| async move {
        loop {
            io.wait(|py| {
                task.setattr(py, "fresh", false)?;
                py.import("clock")?
                    .call_method1("SLEEP", (py.import("chat_limits")?.getattr("PING_SEC")?,))
            })
            .await?;
            Python::attach(|py| -> PyResult<()> {
                if !task.getattr(py, "fresh")?.is_truthy(py)? {
                    task.call_method1(py, "put", ("ping", py.None()))?;
                }
                Ok(())
            })?;
        }
    })
}

// advance возвращает awaitable или завершает обход. Ни один вызов модели
// или инструмента не начинает отдельную задачу и не теряет отмену родителя.
async fn drive(
    io: &Io,
    mut step: impl for<'py> FnMut(Python<'py>, &Obj<'py>) -> PyResult<Option<Obj<'py>>>,
) -> PyResult<()> {
    let mut result = Python::attach(|py| py.None());
    loop {
        let op = Python::attach(|py| step(py, result.bind(py)).map(|op| op.map(Bound::unbind)))?;
        let Some(op) = op else { return Ok(()) };
        result = io.wait(|py| Ok(op.into_bound(py))).await?;
    }
}

#[pyfunction]
pub(crate) fn chat_drive_calls(task: Value, calls: Py<PyList>, start: usize) -> Task {
    Task::new(move |io| async move {
        let mut batch = Python::attach(|py| ChatCalls::new(calls.bind(py), start))?;
        drive(&io, |py, result| {
            batch.advance(task.bind(py), calls.bind(py), result)
        })
        .await?;
        Ok(batch
            .error
            .unwrap_or_else(|| Python::attach(|py| py.None())))
    })
}

#[pyfunction]
pub(crate) fn chat_drive_rounds(task: Value) -> Task {
    Task::new(move |io| async move {
        let mut rounds = Python::attach(|py| ChatLoop::new(task.bind(py)))?;
        drive(&io, |py, result| rounds.advance(task.bind(py), result)).await?;
        Ok(rounds
            .error
            .unwrap_or_else(|| Python::attach(|py| py.None())))
    })
}

struct Material {
    boundary: usize,
    ids: Py<PyList>,
    turns: Value,
    seed: Value,
    kept: Value,
    batch: Value,
}

impl Material {
    fn build(plan: &mut TurnCompaction, task: &Obj<'_>) -> PyResult<Option<Self>> {
        let py = task.py();
        let core = py.import("chat_core")?;
        let ids = PyList::empty(py);
        let chat = task.getattr("chat_id")?;
        let question = task.getattr("user_message_id")?;
        if !question.is_none() {
            core.call_method(
                "compose",
                (&chat, &question, task.getattr("model")?),
                Some(&obj!(py,"ids"=>&ids)),
            )?;
        }
        let selected = plan.select_for(task, &ids, py.import("chat_limits")?.as_any(), |i| {
            core.call_method1("_last_skill", (&chat, ids.get_item(i - 2)?.get_item(-1)?))
        })?;
        let Some((boundary, rate, messages, selected)) = selected else {
            return Ok(None);
        };
        let (turns, seed, kept): (Value, Value, Value) = core
            .call_method1("_for_summary", (chat, question, messages, selected))?
            .extract()?;
        let options = obj!(py, "mcp_tool"=>task.getattr("mcp_model_tool")?, "seed"=>&seed);
        let batch = py.import("chat_summary_plan")?.call_method(
            "_summary_plan",
            (&turns, task.getattr("limit")?, rate),
            Some(&options),
        )?;
        Ok(Some(Self {
            boundary,
            ids: ids.unbind(),
            turns,
            seed,
            kept,
            batch: batch.unbind(),
        }))
    }

    fn store(&self, plan: &TurnCompaction, task: &Obj<'_>, result: Option<Value>) -> Reply {
        let py = task.py();
        let limits = py.import("chat_limits")?;
        let (summary, words) = match result {
            Some(result) => result.bind(py).extract::<(Value, Value)>()?,
            None => (py.None(), py.None()),
        };
        if summary.is_none(py) {
            task.call_method1("_recovery", (py.None(),))?;
            return plan
                .failure(
                    words.bind(py),
                    &task.getattr("limit")?,
                    &py.import("chat_context")?.getattr("_too_big")?,
                    &limits.getattr("TOO_LONG_WORDS")?,
                )?
                .into_py_any(py);
        }
        let summary = task.call_method1("_retain_summary", (summary, &self.seed, &self.turns))?;
        let head = py
            .import("chat_core")?
            .call_method1("_summary_head", (&summary, &self.kept))?;
        let upto = dialog_update_summary(
            &py.import("state")?.getattr("DB")?,
            task,
            self.boundary,
            self.ids.bind(py).as_any(),
            &summary,
            head.extract()?,
            &py.import("clock")?.getattr("NOW")?,
        )?;
        log(
            task,
            &limits,
            "чат %s: ответ %s — пересказ сохранён до %s",
            Some(upto.get_item(PySlice::new(py, 0, 8, 1))?),
        )?;
        task.call_method1("_recovery", (py.None(),))?;
        Ok(py.None())
    }
}

#[pyfunction]
pub(crate) fn chat_compact_history(task: Value, specs: Value, force: bool) -> Task {
    Task::new(move |io| async move {
        let (plan, material) = Python::attach(|py| -> PyResult<_> {
            let task = task.bind(py);
            let mut plan = TurnCompaction::new(
                task,
                specs.bind(py),
                force,
                py.import("chat_limits")?.as_any(),
                &py.import("mcp_sections")?.getattr("chat_message_limit")?,
            )?;
            let material = if plan.needed {
                Material::build(&mut plan, task)?
            } else {
                None
            };
            Ok((plan, material))
        })?;
        let Some(material) = material else {
            return Python::attach(|py| plan.error.into_py_any(py));
        };
        let reply = if Python::attach(|py| material.batch.is_none(py)) {
            None
        } else {
            Some(
                io.wait(|py| {
                    let batch = material.batch.bind(py);
                    task.bind(py).call_method1(
                        "_summarize",
                        (batch.get_item(0)?, batch.get_item(1)?, &material.seed),
                    )
                })
                .await?,
            )
        };
        Python::attach(|py| material.store(&plan, task.bind(py), reply))
    })
}

#[pyfunction]
pub(crate) fn chat_save_pictures(task: Value, step: Py<PyDict>, images: Value) -> Task {
    Task::new(move |io| async move {
        let mut pictures = Python::attach(|py| {
            ChatPictures::new(
                &py.import("state")?.getattr("DB")?,
                task.bind(py),
                step.bind(py),
                py.import("chat_limits")?
                    .getattr("RESULT_IMAGES_MAX")?
                    .extract()?,
            )
        })?;
        let items = Python::attach(|py| images.bind(py).try_iter().map(Bound::unbind))?;
        while let Some(name) = pictures.name() {
            let next = Python::attach(|py| {
                items
                    .bind(py)
                    .clone()
                    .next()
                    .transpose()
                    .map(|value| value.map(Bound::unbind))
            })?;
            let Some(item) = next else { break };
            let picture = io
                .wait(|py| {
                    let processor = py.import("chat_stream")?.getattr("normalize_image")?;
                    let data = base64_data(&item.bind(py).get_item(0)?)?;
                    py.import("asyncio")?
                        .call_method1("to_thread", (processor, data))
                })
                .await;
            let picture = match picture {
                Err(err) if Python::attach(|py| err.is_instance_of::<PyValueError>(py)) => continue,
                other => other?,
            };
            let saved = io
                .wait(|py| {
                    py.import("media")?.call_method(
                        "save_async",
                        (task.getattr(py, "user_id")?, picture, "image/png", &name),
                        Some(&obj!(py,"thumb"=>true)),
                    )
                })
                .await;
            let recorded = Python::attach(|py| -> PyResult<bool> {
                let task = task.bind(py);
                let media = match saved {
                    Err(err)
                        if err.is_instance_of::<PyOSError>(py)
                            || err
                                .is_instance(py, &py.import("media")?.getattr("StorageError")?) =>
                    {
                        warning(task, "чат %s: картинка результата не сохранена (%s)", &err)?;
                        return Ok(false);
                    }
                    other => other?,
                };
                pictures.record(
                    &py.import("state")?.getattr("DB")?,
                    task,
                    &name.into_bound_py_any(py)?,
                    media.bind(py),
                    &py.import("clock")?.call_method0("NOW")?,
                )?;
                Ok(true)
            })?;
            if !recorded {
                break;
            }
        }
        Python::attach(|py| {
            pictures.finish(
                &py.import("state")?.getattr("DB")?,
                task.bind(py),
                step.bind(py),
                py.import("chat_limits")?.as_any(),
            )?;
            Ok(py.None())
        })
    })
}

async fn fill(io: &Io, task: &Value) -> Reply {
    io.wait(|py| {
        let task = task.bind(py);
        py.import("chat_core")?.call_method1(
            "fill_photos",
            (
                task.getattr("chat_id")?,
                task.getattr("user_id")?,
                task.getattr("messages")?,
                task.getattr("photos")?,
            ),
        )
    })
    .await
}

#[pyfunction]
pub(crate) fn chat_flush_pictures(task: Value) -> Task {
    Task::new(move |io| async move {
        let pending = Python::attach(|py| -> PyResult<bool> {
            let task = task.bind(py);
            let ids = task.getattr("round_images")?;
            if !ids.is_truthy()? {
                return Ok(false);
            }
            task.setattr("round_images", PyList::empty(py))?;
            let note = py.import("chat_limits")?.getattr("RESULT_IMAGES_NOTE")?;
            let images = result_images(ids.cast()?, note.extract()?)?;
            task.getattr("messages")?
                .call_method1("append", (images,))?;
            Ok(true)
        })?;
        if !pending {
            return Ok(Python::attach(|py| py.None()));
        }
        let result = fill(&io, &task).await;
        Python::attach(|py| {
            let task = task.bind(py);
            match result {
                Err(err) if err.is_instance_of::<PyOSError>(py) => {
                    task.getattr("messages")?.call_method0("pop")?;
                    warning(
                        task,
                        "чат %s: картинки результата не прочитались (%s)",
                        &err,
                    )?;
                }
                other => {
                    let messages = other?;
                    task.setattr("messages", &messages)?;
                    let core = py.import("chat_core")?;
                    let maximum = core.call_method1(
                        "_max_images",
                        (task.getattr("conn")?, task.getattr("model")?),
                    )?;
                    core.call_method1("_cap_images", (messages, maximum))?;
                }
            }
            Ok(py.None())
        })
    })
}

#[pyfunction]
pub(crate) fn chat_resume_tools(task: Value) -> Task {
    Task::new(move |io| async move {
        let resume = Python::attach(|py| -> PyResult<_> {
            let task = task.bind(py);
            let resume = task.getattr("resume")?;
            turn_resume_state(task, resume.cast()?)?;
            if task.getattr("parts")?.gt(0)? {
                py.import("chat_parts")?.call_method1("extend", (task,))?;
            }
            Ok(resume.unbind())
        })?;
        let photos = fill(&io, &task).await;
        let messages = match photos {
            Err(err) if Python::attach(|py| err.is_instance_of::<PyOSError>(py)) => {
                return Python::attach(|py| {
                    warning(task.bind(py), "чат %s: вложение не прочиталось (%s)", &err)?;
                    Ok(py.import("chat_limits")?.getattr("STORAGE")?.unbind())
                });
            }
            other => other?,
        };
        io.wait(|py| {
            let task = task.bind(py);
            task.setattr("messages", messages)?;
            let args = chat_resume_calls(
                task,
                resume.bind(py).cast()?,
                &py.import("chat_context")?.getattr("ToolCall")?,
                &py.import("chat_pending")?.getattr("resume_step")?,
                &py.import("chat_core")?.getattr("_for_model")?,
            )?;
            task.call_method1("_calls", args)
        })
        .await
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(chat_wait_card, m)?)?;
    m.add_function(wrap_pyfunction!(chat_ping_loop, m)?)?;
    m.add_function(wrap_pyfunction!(chat_drive_calls, m)?)?;
    m.add_function(wrap_pyfunction!(chat_drive_rounds, m)?)?;
    m.add_function(wrap_pyfunction!(chat_compact_history, m)?)?;
    m.add_function(wrap_pyfunction!(chat_save_pictures, m)?)?;
    m.add_function(wrap_pyfunction!(chat_flush_pictures, m)?)?;
    m.add_function(wrap_pyfunction!(chat_resume_tools, m)?)?;
    Ok(())
}
