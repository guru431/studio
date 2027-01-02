//! Поток событий DeepSeek Harness v4. Пропускаем подмешанный контекст,
//! связываем вызовы с результатами только внутри текущего ответа.
use super::{finite, get, slice};
use pyo3::exceptions::{PyRecursionError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyInt, PyList, PyString};
use std::collections::HashSet;

type Pair<'py> = (Bound<'py, PyAny>, Bound<'py, PyAny>);

fn pair<'py>(row: &Bound<'py, PyAny>) -> PyResult<Option<Pair<'py>>> {
    let provider = get(row, "provider")?;
    let model = get(row, "model")?;
    if provider.is_instance_of::<PyString>()
        && provider.is_truthy()?
        && model.is_instance_of::<PyString>()
        && model.is_truthy()?
    {
        return Ok(Some((provider, model)));
    }
    Ok(None)
}

#[pyfunction]
fn deepseek_overview<'py>(
    header: &Bound<'py, PyAny>,
    records: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyDict>> {
    let py = header.py();
    let mut title = PyString::new(py, "").into_any();
    for row in records.try_iter()? {
        let row = row?;
        if get(&row, "type")?.eq("session/title")? {
            let value = get(&get(&row, "data")?, "title")?;
            if value.is_instance_of::<PyString>() {
                title = value;
            }
        }
    }
    let created = finite(&get(header, "createdAt")?)
        .filter(|n| *n > 0.0 && *n < 1e15)
        .map(|n| n / 1000.0);
    Ok(row!(py, "title" => title, "created" => created))
}

#[pyfunction]
fn deepseek_recorded<'py>(records: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyDict>> {
    let py = records.py();
    let usage = crate::values::agent_module(py, "acp")?.getattr("usage")?;
    let (mut selection, mut context, mut source) = (None, None, None);
    let (mut effort, mut used, mut limit, mut preset) = (None, None, None, None);
    for row in records.try_iter()? {
        let row = row?;
        let data = get(&row, "data")?;
        if !data.is_instance_of::<PyDict>() {
            continue;
        }
        let kind = get(&row, "type")?;
        if kind.eq("model/selection")? {
            if let Some(model) = pair(&data)? {
                selection = Some(model);
                let value = get(&data, "reasoningEffort")?;
                effort =
                    (value.is_instance_of::<PyString>() && value.is_truthy()?).then_some(value);
            }
        } else if kind.eq("request/context")? {
            context = pair(&data)?.or(context);
            let value = get(&data, "contextWindow")?;
            if value.is_exact_instance_of::<PyInt>() && value.gt(0)? {
                limit = Some(value);
            }
        } else if kind.eq("assistant/message")? {
            source = pair(&get(&get(&data, "message")?, "source")?)?.or(source);
            let spent = usage.call1((get(&data, "usage")?,))?;
            if let Ok(spent) = spent.cast::<PyDict>()
                && let Some(n) = spent.get_item("total")?
            {
                used = Some(n);
            }
        } else if kind.eq("permission/preset")? {
            let value = get(&data, "preset")?;
            if value.is_instance_of::<PyString>() {
                preset = Some(value);
            }
        }
    }
    Ok(
        row!(py, "model" => selection.or(context).or(source), "effort" => effort, "used" => used, "limit" => limit, "preset" => preset),
    )
}

fn identifier(value: &Bound<'_, PyAny>, fallback: usize) -> String {
    value
        .extract::<String>()
        .ok()
        .filter(|s| {
            (1..=200).contains(&s.len())
                && s.bytes()
                    .all(|c| c.is_ascii_alphanumeric() || matches!(c, b'_' | b'-'))
        })
        .unwrap_or_else(|| fallback.to_string())
}

fn texts<'py>(blocks: &Bound<'py, PyList>) -> PyResult<Bound<'py, PyAny>> {
    let py = blocks.py();
    let result = PyList::empty(py);
    for block in blocks {
        if get(&block, "type")?.eq("text")? {
            let text = get(&block, "text")?;
            if text.is_instance_of::<PyString>() {
                result.append(text)?;
            }
        }
    }
    PyString::new(py, "\n").call_method1("join", (result,))
}

fn arguments<'py>(mut value: Bound<'py, PyAny>) -> PyResult<Bound<'py, PyAny>> {
    let py = value.py();
    if value.is_instance_of::<PyString>() {
        match py.import("json")?.call_method1("loads", (&value,)) {
            Ok(parsed) => value = parsed,
            Err(error)
                if error.is_instance_of::<PyValueError>(py)
                    || error.is_instance_of::<PyRecursionError>(py) => {}
            Err(error) => return Err(error),
        }
    }
    if value.is_instance_of::<PyDict>() {
        Ok(value)
    } else {
        Ok(row!(py, "arguments" => value).into_any())
    }
}

struct History<'py> {
    timeline: Bound<'py, PyModule>,
    images: Bound<'py, PyModule>,
    clip: Bound<'py, PyAny>,
    step_of: Bound<'py, PyAny>,
    calls: Bound<'py, PyDict>,
    seen: HashSet<String>,
    items: Bound<'py, PyList>,
}

impl<'py> History<'py> {
    fn user(
        &mut self,
        data: &Bound<'py, PyAny>,
        stamp: Option<f64>,
        image_blocks: Option<&Bound<'py, PyDict>>,
    ) -> PyResult<bool> {
        let py = data.py();
        let content = get(data, "content")?;
        let Ok(content) = content.cast::<PyList>() else {
            return Ok(false);
        };
        if !get(&get(data, "source")?, "kind")?.eq("user")? {
            return Ok(false);
        }
        let id = identifier(&get(data, "id")?, self.items.len());
        if !self.seen.insert(id.clone()) {
            return Ok(false);
        }
        let row = row!(py, "id" => &id, "role" => "user", "text" => texts(content)?, "steps" => PyList::empty(py), "time" => stamp);
        let blocks = self.images.call_method1("blocks", (content,))?;
        if blocks.is_truthy()? {
            let images = PyList::empty(py);
            for index in 0..blocks.len()? {
                images.append(self.images.call_method1("reference", (index,))?)?;
            }
            row.set_item("images", images)?;
            if let Some(map) = image_blocks {
                map.call_method1("setdefault", (&id, PyList::empty(py)))?
                    .call_method1("extend", (blocks,))?;
            }
        }
        self.items.append(row)?;
        self.calls.clear();
        Ok(true)
    }

    fn assistant(&self, current: &Bound<'py, PyDict>, message: &Bound<'py, PyAny>) -> PyResult<()> {
        let py = current.py();
        if let Some((_, model)) = pair(&get(message, "source")?)? {
            current.set_item("model", slice(&model, 0, 100)?)?;
        }
        let content = get(message, "content")?;
        let Ok(content) = content.cast::<PyList>() else {
            return Ok(());
        };
        for block in content {
            let kind = get(&block, "type")?;
            let text = get(&block, "text")?;
            if kind.eq("tool-call")? {
                let key = get(&block, "id")?;
                if !key.is_instance_of::<PyString>()
                    || !(1..=200).contains(&key.len()?)
                    || self.calls.contains(&key)?
                {
                    continue;
                }
                let name = get(&block, "name")?;
                let title = if name.is_truthy()? {
                    slice(name.str()?.as_any(), 0, 200)?
                } else {
                    PyString::new(py, "Tool").into_any()
                };
                let update = row!(py, "toolCallId" => &key, "title" => title, "rawInput" => arguments(get(&block, "arguments")?)?);
                let step = self.step_of.call1((update,))?;
                self.calls.set_item(key, &step)?;
                self.timeline.call_method1("append_step", (current, step))?;
            } else if text.is_instance_of::<PyString>() && text.is_truthy()? {
                if kind.eq("text")? {
                    let part = if get(current, "text")?.is_truthy()? {
                        PyString::new(py, "\n\n").add(text)?
                    } else {
                        text
                    };
                    self.timeline.call_method1("append_text", (current, part))?;
                } else if kind.eq("reasoning")? {
                    let thought = match self.calls.get_item("thought")? {
                        Some(value) => value,
                        None => {
                            let step = row!(py, "id" => "thought", "tool" => "Рассуждения", "input" => PyDict::new(py), "text" => "", "error" => false);
                            self.calls.set_item("thought", &step)?;
                            self.timeline
                                .call_method1("append_step", (current, &step))?;
                            step.into_any()
                        }
                    };
                    let prior = thought.get_item("text")?;
                    let merged = if prior.is_truthy()? {
                        prior.add("\n\n")?.add(text)?
                    } else {
                        text
                    };
                    thought.set_item("text", self.clip.call1((merged,))?)?;
                }
            }
        }
        Ok(())
    }

    fn result(&self, message: &Bound<'py, PyAny>) -> PyResult<()> {
        let py = message.py();
        let Some(step) = self.calls.get_item(get(message, "toolCallId")?)? else {
            return Ok(());
        };
        let content = get(message, "content")?;
        let Ok(content) = content.cast::<PyList>() else {
            return Ok(());
        };
        let status = if get(message, "isError")?.is(PyBool::new(py, true)) {
            "failed"
        } else {
            "completed"
        };
        let inner = row!(py, "type" => "text", "text" => texts(content)?);
        let block = row!(py, "type" => "content", "content" => inner);
        let update = row!(py, "toolCallId" => step.get_item("id")?, "status" => status, "content" => PyList::new(py, [block])?);
        step.call_method1("update", (self.step_of.call1((update, &step))?,))?;
        Ok(())
    }
}

#[pyfunction]
fn deepseek_history<'py>(
    records: &Bound<'py, PyAny>,
    image_blocks: Option<&Bound<'py, PyDict>>,
) -> PyResult<Bound<'py, PyList>> {
    let py = records.py();
    let mut history = History {
        timeline: crate::values::agent_module(py, "timeline")?,
        images: crate::values::agent_module(py, "history_images")?,
        clip: crate::values::agent_module(py, "events")?.getattr("clip")?,
        step_of: crate::values::agent_module(py, "acp")?.getattr("step_of")?,
        calls: PyDict::new(py),
        seen: HashSet::new(),
        items: PyList::empty(py),
    };
    let mut current = None;
    for row in records.try_iter()? {
        let row = row?;
        let data = get(&row, "data")?;
        if !data.is_instance_of::<PyDict>() {
            continue;
        }
        let kind = get(&row, "type")?;
        let time = get(&row, "time")?;
        let stamp = if time.is_exact_instance_of::<PyInt>() {
            finite(&time)
                .filter(|n| *n > 0.0 && *n <= 8_640_000_000_000_000.0)
                .map(|n| n / 1000.0)
        } else {
            None
        };
        if kind.eq("user/message")? {
            if history.user(&data, stamp, image_blocks)? {
                current = None;
            }
        } else if kind.eq("assistant/message")? {
            let message = get(&data, "message")?;
            if current.is_none() {
                let id = identifier(&get(&message, "id")?, history.items.len());
                let item = row!(py, "id" => id, "role" => "assistant", "text" => "", "steps" => PyList::empty(py), "time" => stamp);
                history.items.append(&item)?;
                current = Some(item);
            }
            if let Some(item) = &current {
                history.assistant(item, &message)?;
            }
        } else if kind.eq("tool/result")? && current.is_some() {
            history.result(&get(&data, "message")?)?;
        }
    }
    let page = PyList::empty(py);
    for item in &history.items {
        if get(&item, "text")?.is_truthy()?
            || get(&item, "steps")?.is_truthy()?
            || get(&item, "images")?.is_truthy()?
        {
            page.append(history.timeline.call_method1("compact", (item,))?)?;
        }
    }
    Ok(page)
}

pub(super) fn register(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(deepseek_overview, module)?)?;
    module.add_function(wrap_pyfunction!(deepseek_recorded, module)?)?;
    module.add_function(wrap_pyfunction!(deepseek_history, module)?)
}
