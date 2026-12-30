//! Вызовы одного круга, в том числе продолжение с позиции сохранённой паузы.
//! На каждый исполненный вызов приходится ровно один ответ модели, до общей выдачи фото.
use crate::assistant_tools::tool_positions;
use crate::chat_execution::{Action, chat_next_call};
use crate::sqlite::Obj;
use crate::tool_execution::{turn_fit_builtin, turn_record_call};
use crate::turn_controls::turn_tool_response;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

enum Stage {
    Next,
    Pause,
    Mcp(Py<PyAny>),
    Part { key: Py<PyAny>, images: Py<PyAny> },
    Builtin(Py<PyAny>),
    Web(Py<PyAny>),
    Pictures(Py<PyDict>),
    Done,
}

#[pyclass(module = "studio_native._core")]
pub(super) struct ChatCalls {
    positions: Vec<usize>,
    index: usize,
    stage: Stage,
    #[pyo3(get)]
    pub(super) error: Option<Py<PyAny>>,
}

#[pymethods]
impl ChatCalls {
    #[new]
    pub(super) fn new(calls: &Bound<'_, PyList>, start: usize) -> PyResult<Self> {
        Ok(Self {
            positions: tool_positions(calls, start)?,
            index: 0,
            stage: Stage::Next,
            error: None,
        })
    }

    pub(super) fn advance<'py>(
        &mut self,
        task: &Obj<'py>,
        calls: &Bound<'py, PyList>,
        result: &Obj<'py>,
    ) -> PyResult<Option<Obj<'py>>> {
        let py = task.py();
        let tools = py.import("chat_tools")?;
        let parts = py.import("chat_parts")?;
        let pending = py.import("chat_pending")?;
        let paused = || {
            py.import("chat_limits")?
                .getattr("PAUSED")
                .map(Bound::unbind)
        };
        loop {
            let stage = std::mem::replace(&mut self.stage, Stage::Done);
            let index = self.index;
            let (key, step) = match stage {
                Stage::Done => return Ok(None),
                Stage::Pause => {
                    self.error = Some(paused()?);
                    return Ok(None);
                }
                Stage::Next => {
                    let Some(&position) = self.positions.get(index) else {
                        return task.call_method0("_flush_images").map(Some);
                    };
                    let call = calls.get_item(index)?;
                    let action = chat_next_call(
                        task,
                        calls,
                        index,
                        position,
                        (
                            tools.as_any().clone(),
                            pending.as_any().clone(),
                            parts.as_any().clone(),
                        ),
                    )?;
                    match action {
                        Action::Stop(reason) => {
                            self.error = Some(reason.unbind());
                            return Ok(None);
                        }
                        Action::Pause(view) => {
                            self.stage = Stage::Pause;
                            return pending
                                .call_method1("pause", (task, "confirm", call, view))
                                .map(Some);
                        }
                        Action::Mcp(key, step, contract) => {
                            self.stage = Stage::Mcp(key.clone().unbind());
                            return task
                                .call_method1("_call_mcp", (call, key, step, contract))
                                .map(Some);
                        }
                        Action::Part(key) => {
                            self.stage = Stage::Part {
                                key: key.unbind(),
                                images: task.getattr("round_images")?.unbind(),
                            };
                            task.setattr("round_images", PyList::empty(py))?;
                            return parts.call_method1("run", (task, call)).map(Some);
                        }
                        Action::Builtin(key) => {
                            self.stage = Stage::Builtin(key.unbind());
                            return tools.call_method1("call", (task, call)).map(Some);
                        }
                        Action::Web(key, primary) => {
                            self.stage = Stage::Web(key.unbind());
                            return task.call_method1("_call_web", (call, primary)).map(Some);
                        }
                        Action::Done(key, step) => (Some(key), step),
                    }
                }
                Stage::Pictures(step) => (None, step.into_bound(py)),
                Stage::Mcp(key) => (
                    Some(key.into_bound(py)),
                    result.clone().cast_into::<PyDict>()?,
                ),
                Stage::Part { key, images } => {
                    task.setattr("round_images", images)?;
                    (
                        Some(key.into_bound(py)),
                        result.clone().cast_into::<PyDict>()?,
                    )
                }
                Stage::Builtin(key) => {
                    if task.getattr("paused")?.is_truthy()? {
                        self.error = Some(paused()?);
                        return Ok(None);
                    }
                    let name = calls.get_item(index)?.getattr("name")?;
                    let step =
                        turn_fit_builtin(name.extract()?, result.cast()?, &task.getattr("_fit")?)?;
                    (Some(key.into_bound(py)), step)
                }
                Stage::Web(key) => {
                    let step = task
                        .call_method1("_fit", (result,))?
                        .cast_into::<PyDict>()?;
                    let links = py.import("web")?.call_method1("found_links", (&step,))?;
                    task.getattr("known")?.call_method1("update", (links,))?;
                    (Some(key.into_bound(py)), step)
                }
            };
            if let Some(key) = key {
                let images = turn_record_call(&step, task.getattr("seen")?.cast()?, &key)?;
                if images.is_truthy()? {
                    let op = task.call_method1("_result_images", (&step, images))?;
                    self.stage = Stage::Pictures(step.unbind());
                    return Ok(Some(op));
                }
            }
            let call = calls.get_item(index)?;
            task.call_method1("_step", (&step,))?;
            turn_tool_response(
                task,
                &call,
                &step,
                &py.import("chat_core")?.getattr("_for_model")?,
            )?;
            self.index += 1;
            self.stage = Stage::Next;
        }
    }
}
