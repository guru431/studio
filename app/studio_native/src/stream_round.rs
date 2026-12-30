//! Поток ответа модели. Часы, запись в базу и события страницы остаются у задачи.
use crate::context::edit_content;
use crate::contracts::clean;
use crate::digests::sha256_hex;
use crate::generation::{ToolCalls, stream_choices, stream_json};
use crate::requests::sane_strings;
use crate::streaming::stream_usage;
use crate::text::trim;
use crate::turn_text::TurnText;
use pyo3::exceptions::{PyRecursionError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyList, PySlice, PyString};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Feed = PyResult<(bool, Option<String>)>;

fn bad_json(py: Python<'_>, error: &PyErr) -> bool {
    error.is_instance_of::<PyValueError>(py) || error.is_instance_of::<PyRecursionError>(py)
}

fn parse<'py>(py: Python<'py>, data: &str) -> PyResult<Option<Dict<'py>>> {
    let value = match stream_json(py, data) {
        Ok(v) => v,
        Err(e) if bad_json(py, &e) => {
            // CPython принимает нестандартные числа и одиночные суррогаты UTF-16.
            let kwargs = obj!(py, "object_hook"=>wrap_pyfunction!(sane_strings,py)?);
            match py
                .import("json")?
                .getattr("loads")?
                .call((data,), Some(&kwargs))
            {
                Ok(v) => v,
                Err(e) if bad_json(py, &e) => return Ok(None),
                Err(e) => return Err(e),
            }
        }
        Err(e) => return Err(e),
    };
    Ok(value.cast_into::<PyDict>().ok())
}

#[pyclass]
pub(super) struct ChatRound {
    silent: bool,
    part: bool,
    limits: Py<PyAny>,
    parts: Py<PyAny>,
    down: String,
    #[pyo3(get)]
    started: Option<f64>,
    #[pyo3(get)]
    ending: Option<String>,
    text: String,
    chars: usize,
    thought_chars: usize,
}

#[pymethods]
impl ChatRound {
    #[new]
    pub(super) fn new(
        silent: bool,
        part: bool,
        limits: Py<PyAny>,
        parts: Py<PyAny>,
        down: String,
    ) -> Self {
        Self {
            silent,
            part,
            limits,
            parts,
            down,
            started: None,
            ending: None,
            text: String::new(),
            chars: 0,
            thought_chars: 0,
        }
    }

    #[getter]
    pub(super) fn text(&self) -> &str {
        &self.text
    }

    pub(super) fn feed_checked<'py>(
        &mut self,
        line: &str,
        task: &Value<'py>,
        calls: PyRefMut<'py, ToolCalls>,
        usage: &Dict<'py>,
        now: &Value<'py>,
    ) -> Feed {
        if let Some(words) =
            crate::chat_execution::deadline(task, self.part, now, self.parts.bind(task.py()))?
        {
            return Ok((false, Some(words)));
        }
        self.feed(line, task, calls, usage, now)
    }

    pub(super) fn finish(&self, task: &Value<'_>, now: &Value<'_>) -> PyResult<()> {
        task.call_method0("_think_end")?;
        if let Some(start) = self.started.filter(|_| !self.silent) {
            let prior = task
                .getattr("gen_sec")?
                .extract::<Option<f64>>()?
                .unwrap_or(0.0);
            task.setattr("gen_sec", prior + now.call0()?.extract::<f64>()? - start)?;
        }
        Ok(())
    }

    fn feed<'py>(
        &mut self,
        line: &str,
        task: &Value<'py>,
        mut calls: PyRefMut<'py, ToolCalls>,
        usage: &Dict<'py>,
        now: &Value<'py>,
    ) -> Feed {
        let py = task.py();
        let Some(data) = line.strip_prefix("data:").map(trim) else {
            return Ok((false, None));
        };
        if data == "[DONE]" {
            self.ending.get_or_insert_with(|| "stop".to_owned());
            return Ok((true, None));
        }
        let Some(chunk) = parse(py, data)? else {
            return Ok((false, None));
        };
        if let Some(error) = chunk
            .get_item("error")?
            .filter(|v| v.is_truthy().unwrap_or(false))
        {
            let words = if let Ok(d) = error.cast::<PyDict>() {
                d.get_item("message")?
                    .unwrap_or_else(|| py.None().into_bound(py))
            } else {
                error
            };
            if words
                .extract::<&str>()
                .is_ok_and(|v| v.to_lowercase().starts_with("litellm.apiconnectionerror"))
            {
                return Ok((false, Some(self.down.clone())));
            }
            let message = words.str()?.to_str()?.chars().take(300).collect::<String>();
            return Ok((false, Some(format!("модель прервала ответ: {message}"))));
        }
        let params = if self.silent {
            None
        } else {
            Some(task.getattr("applied_parameters")?.cast_into::<PyDict>()?)
        };
        if stream_usage(&chunk, params.as_ref(), usage)? && !self.silent {
            task.call_method1("_report_tokens", (usage,))?;
        }
        let limits = self.limits.bind(py);
        let maximum = limits.getattr("ANSWER_MAX")?.extract::<usize>()?;
        for (thought, piece, fragments, finish) in stream_choices(&chunk)? {
            let fragments = fragments.filter(|v| v.is_truthy().unwrap_or(false));
            if self.started.is_none()
                && (thought.is_some() || fragments.is_some() || piece.is_some())
            {
                self.started = Some(now.call0()?.extract()?);
            }
            if let Some(thought) = thought {
                if self.part {
                    self.thought_chars += thought.len()?;
                    let (key, words) = if task.getattr("thinking")?.is(PyBool::new(py, false)) {
                        ("STRAY_MAX", "LOOPED")
                    } else {
                        ("REASONING_MAX", "THINK_LONG")
                    };
                    if limits.getattr(key)?.lt(self.thought_chars)? {
                        return Ok((false, Some(self.parts.bind(py).getattr(words)?.extract()?)));
                    }
                } else if !self.silent {
                    let error = task.call_method1("_think", (thought,))?;
                    if !error.is_none() {
                        return Ok((false, Some(error.extract()?)));
                    }
                }
            }
            if let Some(piece) = piece {
                self.chars += piece.len()?;
                self.text.push_str(piece.extract()?);
                if self.silent || self.part {
                    let limit = if self.part {
                        maximum
                    } else {
                        limits
                            .getattr("SUMMARY_TOKENS")?
                            .extract::<usize>()?
                            .saturating_mul(6)
                    };
                    if self.chars > limit {
                        self.text.clear();
                        self.chars = 0;
                        return Ok((false, Some(limits.getattr("NO_ANSWER")?.extract()?)));
                    }
                } else {
                    task.call_method0("_think_end")?;
                    task.call_method1("_delta", (piece,))?;
                }
            }
            if let Some(fragments) = fragments {
                if !calls.extend(&fragments)? {
                    return Ok((
                        false,
                        Some("Слишком много данных в вызовах инструментов".into()),
                    ));
                }
            }
            if let Some(finish) = finish {
                self.ending = Some(finish.extract()?);
            }
        }
        if let Some(answer) = task.getattr_opt("answer")? {
            if answer
                .cast::<TurnText>()?
                .try_borrow_mut()?
                .clip(maximum, limits.getattr("CUT_SIZE")?.extract()?)
            {
                return Ok((false, Some("ответ слишком длинный — обрезан".into())));
            }
        } else {
            let content = task.getattr("content")?;
            if content.len()? > maximum {
                let head = content.get_item(PySlice::new(py, 0, maximum as isize, 1))?;
                task.setattr("content", head.add(limits.getattr("CUT_SIZE")?)?)?;
                return Ok((false, Some("ответ слишком длинный — обрезан".into())));
            }
        }
        Ok((false, None))
    }
}

#[pyfunction]
pub(crate) fn mcp_thought(
    reply: &Dict<'_>,
    silent: bool,
    part: bool,
    maximum: usize,
) -> PyResult<(bool, Option<String>)> {
    let mut thought = reply.get_item("reasoning_content")?;
    if !thought
        .as_ref()
        .is_some_and(|v| v.is_truthy().unwrap_or(false))
    {
        thought = reply.get_item("reasoning")?;
    }
    if let Some(thought) = thought.filter(|v| v.is_instance_of::<PyString>()) {
        if part && thought.len()? > maximum {
            return Ok((true, None));
        }
        if !silent && !part {
            return Ok((
                false,
                Some(clean(Some(thought), maximum.saturating_add(1))?),
            ));
        }
    }
    Ok((false, None))
}

#[pyfunction]
pub(crate) fn mcp_delta<'py>(
    text: &Value<'py>,
    size: isize,
    silent: bool,
    part: bool,
    limits: &Value<'py>,
) -> PyResult<(Value<'py>, Option<String>)> {
    let maximum = limits.getattr("ANSWER_MAX")?.extract::<isize>()?;
    let n = text.len()? as isize;
    if silent || part {
        let limit = if part {
            maximum
        } else {
            limits
                .getattr("SUMMARY_TOKENS")?
                .extract::<isize>()?
                .saturating_mul(6)
        };
        let error = if n > limit {
            Some(limits.getattr("NO_ANSWER")?.extract()?)
        } else {
            None
        };
        return Ok((PyString::new(text.py(), "").into_any(), error));
    }
    let remaining = maximum.saturating_sub(size);
    if n > remaining {
        let head = text.get_item(PySlice::new(text.py(), 0, remaining, 1))?;
        return Ok((
            head.add(limits.getattr("CUT_SIZE")?)?,
            Some("Ответ слишком длинный".into()),
        ));
    }
    Ok((text.clone(), None))
}

#[pyfunction]
pub(super) fn stream_call_key(
    call: &Value<'_>,
    calls: &Dict<'_>,
    args: &Value<'_>,
) -> PyResult<String> {
    let py = call.py();
    let name = call.getattr("name")?;
    let name = if let Some(spec) = calls.get_item(&name)? {
        format!(
            "mcp:{}:{}",
            spec.get_item(0)?.getattr("sid")?,
            spec.get_item(1)?
        )
    } else {
        name.extract::<String>()?
    };
    let raw = call.getattr("arguments")?;
    let value = if args.is_none() { &raw } else { args };
    let text = match crate::agent_json::compact_json(value, true) {
        Ok(text) => text,
        Err(e) if e.is_instance_of::<PyRecursionError>(py) => raw,
        Err(e) => return Err(e),
    };
    let data = PyString::new(py, &format!("{name}\0"))
        .add(text)?
        .call_method0("encode")?;
    sha256_hex(&data)
}

#[pyfunction]
pub(super) fn held_tools<'py>(
    names: &Dict<'py>,
    tools: &Value<'py>,
    open_world: &Value<'py>,
) -> PyResult<List<'py>> {
    let out = PyList::empty(names.py());
    for (name, kind) in names {
        if tools.contains(kind)? {
            out.append(name)?;
        }
    }
    let mut sorted = open_world
        .try_iter()?
        .map(|n| n?.extract::<String>())
        .collect::<PyResult<Vec<_>>>()?;
    sorted.sort_unstable();
    for name in sorted {
        out.append(name)?;
    }
    Ok(out)
}

#[pyfunction]
pub(crate) fn compacted_dialog<'py>(
    messages: &List<'py>,
    boundary: usize,
    head: &str,
) -> PyResult<List<'py>> {
    let row = messages.get_item(boundary)?.cast_into::<PyDict>()?.copy()?;
    let content = edit_content(
        messages.py(),
        &row.as_any().get_item("content")?,
        head,
        true,
    )?;
    row.set_item("content", content)?;
    let result = messages.get_slice(boundary, messages.len());
    result.set_item(0, row)?;
    result.insert(0, messages.get_item(0)?)?;
    Ok(result)
}

#[pyfunction]
pub(crate) fn summary_layout_fits(
    layout: (Option<i64>, Option<usize>, usize),
    limit: usize,
) -> bool {
    let (plain, part, count) = layout;
    plain.is_none_or(|n| i128::from(n) >= limit as i128)
        || count != 0 && part.is_none_or(|n| n.saturating_mul(count) >= limit)
}

#[pyfunction]
pub(super) fn summary_request<'py>(
    summary: &str,
    chunk: &str,
    footer: &str,
    model: &Value<'py>,
    openai: bool,
    thinking: bool,
    limits: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let py = model.py();
    let prompt = format!("Summary so far:\n{summary}\n\nTranscript:\n{chunk}{footer}");
    let payload = PyDict::new(py);
    payload.set_item(
        if openai {
            "max_completion_tokens"
        } else {
            "max_tokens"
        },
        limits.getattr("SUMMARY_TOKENS")?,
    )?;
    if thinking {
        payload.set_item("thinking", false)?;
    }
    payload.set_item("model", model)?;
    payload.set_item("stream", true)?;
    let system = obj!(py,"role"=>"system","content"=>limits.getattr("SUMMARY_NOTE")?);
    let user = obj!(py,"role"=>"user","content"=>prompt);
    payload.set_item("messages", PyList::new(py, [system, user])?)?;
    Ok(payload)
}

#[pyfunction]
pub(super) fn stream_sse(event: &str, data: &Dict<'_>) -> PyResult<String> {
    let json = crate::turn::json(data)?;
    Ok(format!("event: {event}\ndata: {json}\n\n"))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<ChatRound>()?;
    m.add_function(wrap_pyfunction!(mcp_thought, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_delta, m)?)?;
    m.add_function(wrap_pyfunction!(stream_call_key, m)?)?;
    m.add_function(wrap_pyfunction!(held_tools, m)?)?;
    m.add_function(wrap_pyfunction!(compacted_dialog, m)?)?;
    m.add_function(wrap_pyfunction!(summary_layout_fits, m)?)?;
    m.add_function(wrap_pyfunction!(summary_request, m)?)?;
    m.add_function(wrap_pyfunction!(stream_sse, m)?)?;
    Ok(())
}
