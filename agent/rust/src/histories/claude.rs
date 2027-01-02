//! История Claude Code. Записи SDK несут части ответов, а результаты вызовов
//! приходят в отдельных пользовательских записях. Не смешиваем ветки и подзадачи.
use super::{get, slice};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};
use std::cmp::Reverse;

#[pyfunction]
fn claude_chats<'py>(
    sessions: &Bound<'py, PyAny>,
    live: &Bound<'py, PyDict>,
    pattern: &Bound<'py, PyAny>,
    title_max: usize,
    prompt_title: usize,
) -> PyResult<Vec<Bound<'py, PyDict>>> {
    let py = sessions.py();
    let mut items = Vec::new();
    let int = py.import("builtins")?.getattr("int")?;
    let seconds = |n: Bound<'py, PyAny>| -> PyResult<i64> {
        Ok(int.call1((n,))?.extract::<i64>()?.div_euclid(1000))
    };
    for session in sessions.try_iter()? {
        let session = session?;
        let chat = session.getattr("session_id")?;
        if !pattern.call_method1("fullmatch", (&chat,))?.is_truthy()? {
            continue;
        }
        let mut title = session.getattr("custom_title")?;
        if !title.is_truthy()? {
            title = session.getattr("summary")?;
        }
        if !title.is_truthy()? {
            let prompt = session.getattr("first_prompt")?;
            title = if prompt.is_truthy()? {
                slice(&prompt, 0, prompt_title)?
            } else {
                PyString::new(py, "").into_any()
            };
        }
        let modified = seconds(session.getattr("last_modified")?)?;
        let created = session.getattr("created_at")?;
        let created = if created.is_none() {
            modified
        } else {
            seconds(created)?
        };
        let running = live.get_item(&chat)?;
        let asking = running
            .as_ref()
            .map(|value| value.is_truthy())
            .transpose()?
            .unwrap_or(false);
        items.push((
            Reverse(modified),
            row!(py, "chat" => chat, "title" => slice(&title, 0, title_max)?,
            "created" => created, "modified" => modified, "tag" => session.getattr("tag")?,
            "running" => running.is_some(), "asking" => asking),
        ));
    }
    items.sort_by_key(|item| item.0);
    Ok(items.into_iter().map(|(_, item)| item).collect())
}

struct Session<'py> {
    events: Bound<'py, PyModule>,
    timeline: Bound<'py, PyModule>,
    diffs: Bound<'py, PyModule>,
    images: Bound<'py, PyModule>,
    steps: Bound<'py, PyDict>,
}

impl<'py> Session<'py> {
    fn user(
        &self,
        id: &Bound<'py, PyAny>,
        content: &Bound<'py, PyAny>,
    ) -> PyResult<Option<Bound<'py, PyDict>>> {
        let py = id.py();
        let limit = self.images.getattr("COUNT")?.extract::<usize>()?;
        let mut offset = 0;
        let refs = self.images.call_method1("references", (content,))?;
        let filtered = PyList::empty(py);
        if let Ok(blocks) = content.cast::<PyList>() {
            for block in blocks {
                let kind = get(&block, "type")?;
                if !kind.eq("image")? && refs.is_truthy()? {
                    filtered.append(&block)?;
                }
                if !kind.eq("tool_result")? {
                    continue;
                }
                let error = get(&block, "is_error")?.is_truthy()?;
                let result = get(&block, "content")?;
                let pictures = if error || offset >= limit {
                    PyList::empty(py)
                } else {
                    self.images
                        .call_method1("claude_result_blocks", (&result,))?
                        .cast::<PyList>()?
                        .get_slice(0, limit - offset)
                };
                if let Some(step) = self.steps.get_item(get(&block, "tool_use_id")?)? {
                    let text = self.events.call_method1("text_of", (result,))?;
                    step.set_item("text", self.events.call_method1("clip", (text,))?)?;
                    step.set_item("error", error)?;
                    let input = step.get_item("input")?;
                    if !error {
                        let changes = self
                            .diffs
                            .call_method1("for_tool", (step.get_item("tool")?, &input))?;
                        if changes.is_truthy()? {
                            step.set_item("changes", changes)?;
                        }
                    }
                    if !pictures.is_empty() {
                        let images = self
                            .images
                            .call_method1("claude_result_refs", (id, offset, &pictures, input))?;
                        if images.is_truthy()? {
                            step.set_item("images", images)?;
                        }
                    }
                }
                // Смещение относится к исходному сообщению, включая непривязанные результаты.
                offset += pictures.len();
            }
        }
        let visible = if refs.is_truthy()? {
            filtered.as_any()
        } else {
            content
        };
        let text = self.events.call_method1("text_of", (visible,))?;
        if !text.is_truthy()? && !refs.is_truthy()? {
            return Ok(None);
        }
        let item = row!(py, "id" => id, "role" => "user", "text" => text, "steps" => PyList::empty(py), "time" => py.None());
        if refs.is_truthy()? {
            item.set_item("images", refs)?;
        }
        Ok(Some(item))
    }

    fn assistant(
        &self,
        answer: &Bound<'py, PyDict>,
        id: &Bound<'py, PyAny>,
        content: &Bound<'py, PyAny>,
    ) -> PyResult<()> {
        let py = id.py();
        let add_text = |text: &Bound<'py, PyAny>| -> PyResult<()> {
            if text.is_instance_of::<PyString>() && text.is_truthy()? {
                let part = if get(answer, "text")?.is_truthy()? {
                    PyString::new(py, "\n\n").add(text)?
                } else {
                    text.clone()
                };
                self.timeline.call_method(
                    "append_text",
                    (answer, part),
                    Some(&row!(py, "block" => id)),
                )?;
            }
            Ok(())
        };
        if content.is_instance_of::<PyString>() {
            return add_text(content);
        }
        if let Ok(blocks) = content.cast::<PyList>() {
            for block in blocks {
                let kind = get(&block, "type")?;
                if kind.eq("text")? {
                    add_text(&get(&block, "text")?)?;
                } else if kind.eq("tool_use")? {
                    let key = get(&block, "id")?;
                    let input = self.events.call_method1("clip", (get(&block, "input")?,))?;
                    let step = row!(py, "id" => &key, "tool" => get(&block, "name")?, "input" => input, "text" => "", "error" => false);
                    self.timeline.call_method1("append_step", (answer, &step))?;
                    self.steps.set_item(key, step)?;
                }
            }
        }
        Ok(())
    }
}

#[pyfunction]
fn claude_normalize<'py>(
    messages: &Bound<'py, PyAny>,
    include_subagents: bool,
    model_pattern: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyList>> {
    let py = messages.py();
    let session = Session {
        events: crate::values::agent_module(py, "events")?,
        timeline: crate::values::agent_module(py, "timeline")?,
        diffs: crate::values::agent_module(py, "diffs")?,
        images: crate::values::agent_module(py, "history_images")?,
        steps: PyDict::new(py),
    };
    let items = PyList::empty(py);
    let mut answer = None;
    for message in messages.try_iter()? {
        let message = message?;
        if !include_subagents && !message.getattr("parent_tool_use_id")?.is_none() {
            continue;
        }
        let body = message.getattr("message")?;
        let content = get(&body, "content")?;
        let kind = message.getattr("type")?;
        if kind.eq("user")? {
            if let Some(item) = session.user(&message.getattr("uuid")?, &content)? {
                items.append(item)?;
                answer = None;
            }
        } else if kind.eq("assistant")? {
            let id = message.getattr("uuid")?;
            if answer.is_none() {
                let item = row!(py, "id" => &id, "role" => "assistant", "text" => "", "steps" => PyList::empty(py), "time" => py.None());
                items.append(&item)?;
                answer = Some(item);
                session.steps.clear();
            }
            if let Some(item) = &answer {
                let model = get(&body, "model")?;
                if model.is_instance_of::<PyString>()
                    && model_pattern
                        .call_method1("fullmatch", (&model,))?
                        .is_truthy()?
                {
                    item.set_item("model", model)?;
                }
                session.assistant(item, &id, &content)?;
            }
        }
    }
    for item in &items {
        session.timeline.call_method1("compact", (item,))?;
    }
    Ok(items)
}

fn main_reply<'py>(message: &Bound<'py, PyAny>) -> PyResult<Option<Bound<'py, PyDict>>> {
    if !message.getattr("type")?.eq("assistant")?
        || !message.getattr("parent_tool_use_id")?.is_none()
    {
        return Ok(None);
    }
    Ok(message.getattr("message")?.cast_into::<PyDict>().ok())
}

#[pyfunction]
fn claude_last_model<'py>(
    history: &Bound<'py, PyAny>,
    pattern: &Bound<'py, PyAny>,
) -> PyResult<Option<Bound<'py, PyAny>>> {
    for index in (0..history.len()?).rev() {
        if let Some(body) = main_reply(&history.get_item(index)?)? {
            let model = get(&body, "model")?;
            if model.is_instance_of::<PyString>()
                && pattern.call_method1("fullmatch", (&model,))?.is_truthy()?
            {
                return Ok(Some(model));
            }
        }
    }
    Ok(None)
}

fn cache<'py>(
    body: &Bound<'py, PyDict>,
    previous: &Bound<'py, PyAny>,
    permissions: &Bound<'py, PyModule>,
) -> PyResult<Bound<'py, PyAny>> {
    let py = body.py();
    let model = get(body, "model")?;
    let id = get(body, "id")?;
    if !model.is_instance_of::<PyString>() || !id.is_instance_of::<PyString>() {
        return Ok(py.None().into_bound(py));
    }
    if get(previous, "message_id")?.eq(&id)? && get(previous, "model")?.eq(&model)? {
        return Ok(previous.clone());
    }
    let ttl = permissions.call_method1("claude_cache_ttl", (get(body, "usage")?,))?;
    Ok(row!(py, "model" => model, "message_id" => id, "ttl_seconds" => ttl).into_any())
}

type Stats<'py> = (Option<Bound<'py, PyDict>>, Option<Bound<'py, PyAny>>);

#[pyfunction]
fn claude_stats<'py>(
    history: &Bound<'py, PyAny>,
    previous: &Bound<'py, PyAny>,
) -> PyResult<Stats<'py>> {
    let py = history.py();
    let permissions = crate::values::agent_module(py, "permissions")?;
    let usage_of = permissions.getattr("token_usage")?;
    let messages = PyDict::new(py);
    let mut last = None;
    for message in history.try_iter()? {
        let message = message?;
        let Some(body) = main_reply(&message)? else {
            continue;
        };
        if get(&body, "model")?.eq("<synthetic>")? {
            continue;
        }
        let usage = usage_of.call1((get(&body, "usage")?,))?;
        let mut key = get(&body, "id")?;
        last = Some(body);
        let Ok(counts) = usage.cast::<PyDict>() else {
            continue;
        };
        if counts.is_empty() {
            continue;
        }
        if !key.is_truthy()? {
            key = message.getattr("uuid")?;
        }
        let record = match messages.get_item(&key)? {
            Some(row) => row.cast_into::<PyDict>()?,
            None => {
                let row = PyDict::new(py);
                messages.set_item(key, &row)?;
                row
            }
        };
        for (name, value) in counts {
            let replace = match record.get_item(&name)? {
                Some(prev) => value.gt(prev)?,
                None => true,
            };
            if replace {
                record.set_item(name, value)?;
            }
        }
    }

    let total = PyDict::new(py);
    for (_, counts) in messages {
        for (name, value) in counts.cast::<PyDict>()? {
            let sum = match total.get_item(&name)? {
                Some(prev) => prev.add(value)?,
                None => value,
            };
            total.set_item(name, sum)?;
        }
    }
    let status = last
        .as_ref()
        .map(|body| cache(body, previous, &permissions))
        .transpose()?;
    Ok(((!total.is_empty()).then_some(total), status))
}

pub(super) fn register(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(claude_chats, module)?)?;
    module.add_function(wrap_pyfunction!(claude_normalize, module)?)?;
    module.add_function(wrap_pyfunction!(claude_last_model, module)?)?;
    module.add_function(wrap_pyfunction!(claude_stats, module)?)
}
