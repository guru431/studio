//! События хода. Обрезка не меняет исходные поля инструмента или шаг в истории.
use super::timeline::{self, text_part, timeline_width};
use super::*;
use pyo3::exceptions::PyRecursionError;

#[pyfunction]
pub(crate) fn clip<'py>(value: &Bound<'py, PyAny>, limit: isize) -> PyResult<Bound<'py, PyAny>> {
    fn copy<'py>(v: &Bound<'py, PyAny>, limit: isize) -> PyResult<Bound<'py, PyAny>> {
        let py = v.py();
        if v.is_instance_of::<PyString>() && v.len()? as isize > limit {
            return slice(v, 0, limit.saturating_sub(1))?.add("…");
        }
        if v.is_instance_of::<PyDict>() {
            return Ok(PyDict::new(py).into_any());
        }
        if v.is_instance_of::<PyList>() {
            return Ok(PyList::empty(py).into_any());
        }
        Ok(v.clone())
    }
    let out = copy(value, limit)?;
    if !value.is_instance_of::<PyDict>() && !value.is_instance_of::<PyList>() {
        return Ok(out);
    }
    // Произвольная глубина ввода CLI не должна расходовать системный стек.
    let max = value
        .py()
        .import("sys")?
        .call_method0("getrecursionlimit")?
        .extract::<usize>()?;
    let mut pending = vec![(value.clone(), out.clone(), 0)];
    while let Some((src, dst, depth)) = pending.pop() {
        if depth >= max {
            return Err(PyRecursionError::new_err("Слишком глубокий ввод"));
        }
        let mut child = |item: &Bound<'py, PyAny>| -> PyResult<Bound<'py, PyAny>> {
            let result = copy(item, limit)?;
            if item.is_instance_of::<PyDict>() || item.is_instance_of::<PyList>() {
                pending.push((item.clone(), result.clone(), depth + 1));
            }
            Ok(result)
        };
        if let Ok(fields) = src.cast::<PyDict>() {
            let d = dst.cast::<PyDict>()?;
            for (k, v) in fields.iter() {
                d.set_item(k, child(&v)?)?;
            }
        } else {
            let l = dst.cast::<PyList>()?;
            for item in src.cast::<PyList>()?.iter() {
                l.append(child(&item)?)?;
            }
        }
    }
    Ok(out)
}

pub(super) fn ascii_size(v: &Bound<'_, PyAny>) -> PyResult<usize> {
    // Стандартный кодировщик Python точно учитывает все escape-последовательности канала.
    v.py().import("json")?.call_method1("dumps", (v,))?.len()
}

#[pyfunction]
pub(super) fn bound_event<'py>(
    e: &Bound<'py, PyDict>,
    maximum: usize,
    tight: isize,
) -> PyResult<Bound<'py, PyDict>> {
    if ascii_size(e)? <= maximum {
        return Ok(e.clone());
    }
    let py = e.py();
    let out = e.copy()?;
    for k in ["input", "text", "questions", "changes"] {
        if let Some(v) = e.get_item(k)? {
            out.set_item(k, clip(&v, tight)?)?;
        }
    }
    if let Some(changes) = out.get_item("changes")?
        && let Ok(rows) = changes.cast::<PyList>()
    {
        let marked = PyList::empty(py);
        for change in rows.iter() {
            if let Ok(change) = change.cast::<PyDict>() {
                change.set_item("truncated", true)?;
                marked.append(change)?;
            }
        }
        out.set_item("changes", marked)?;
    }
    if out.contains("input")? && ascii_size(&out)? > maximum {
        out.set_item("input", row!(py,"…"=>"ввод не показан — слишком большой"))?;
    }
    Ok(out)
}

#[pyfunction]
fn text_of<'py>(content: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyAny>> {
    if content.is_instance_of::<PyString>() {
        return Ok(content.clone());
    }
    let py = content.py();
    let parts = PyList::empty(py);
    if let Ok(blocks) = content.cast::<PyList>() {
        for b in blocks.iter() {
            let Ok(block) = b.cast::<PyDict>() else {
                continue;
            };
            let kind = field(block, "type")?;
            if kind.eq("text")? {
                if let Some(s) = block
                    .get_item("text")?
                    .filter(|s| s.is_instance_of::<PyString>())
                {
                    parts.append(s)?;
                }
            } else if kind.eq("image")? {
                parts.append("[изображение]")?;
            }
        }
    }
    PyString::new(py, "\n").call_method1("join", (parts,))
}

#[pyfunction]
fn ask_event<'py>(
    request_id: &Bound<'py, PyAny>,
    tool: &Bound<'py, PyAny>,
    data: &Bound<'py, PyDict>,
    always: bool,
    limits: (isize, usize, isize),
) -> PyResult<Bound<'py, PyDict>> {
    let py = data.py();
    let (size, maximum, tight) = limits;
    let event = row!(py,"k"=>"ask","request_id"=>request_id);
    if tool.eq("AskUserQuestion")? {
        let questions = PyList::empty(py);
        if let Some(qs) = data.get_item("questions")?
            && qs.is_truthy()?
        {
            for q in qs.try_iter()? {
                let Ok(q) = q?.cast_into::<PyDict>() else {
                    continue;
                };
                let options = PyList::empty(py);
                if let Some(opts) = q.get_item("options")?
                    && opts.is_truthy()?
                {
                    for opt in opts.try_iter()? {
                        if let Ok(o) = opt?.cast_into::<PyDict>() {
                            options.append(row!(py,"label"=>field(&o,"label")?, "description"=>field(&o,"description")?))?;
                        }
                    }
                }
                questions.append(
                    row!(py,"question"=>field(&q,"question")?, "header"=>field(&q,"header")?,
                    "multi"=>field(&q,"multiSelect")?.is_truthy()?, "options"=>options),
                )?;
            }
        }
        event.set_item("kind", "question")?;
        event.set_item("questions", clip(&questions, size)?)?;
    } else {
        event.set_item("kind", "permission")?;
        event.set_item("tool", tool)?;
        event.set_item("input", clip(data, size)?)?;
        event.set_item("always", always)?;
    }
    bound_event(&event, maximum, tight)
}

#[pyclass(subclass)]
struct Feed {
    #[pyo3(get, set)]
    text: Py<PyAny>,
    #[pyo3(get, set)]
    steps: Py<PyList>,
    #[pyo3(get, set)]
    timeline: Py<PyList>,
    #[pyo3(get, set)]
    _ordered: bool,
    position: usize,
    by_id: Py<PyDict>,
    deltas: bool,
}

impl Feed {
    fn add_text(&mut self, out: &Bound<'_, PyList>, text: &Bound<'_, PyAny>) -> PyResult<()> {
        let py = out.py();
        self.text = self.text.bind(py).add(text)?.unbind();
        out.append(row!(py,"k"=>"text","text"=>text))
    }
    fn gap(&mut self, out: &Bound<'_, PyList>) -> PyResult<()> {
        let py = out.py();
        let text = self.text.bind(py);
        if text.is_truthy()? && !text.call_method1("endswith", ("\n",))?.is_truthy()? {
            self.add_text(out, &PyString::new(py, "\n\n"))?;
        }
        Ok(())
    }
}

#[pymethods]
impl Feed {
    #[new]
    fn new(py: Python<'_>) -> Self {
        Self {
            text: empty(py).unbind(),
            steps: PyList::empty(py).unbind(),
            timeline: PyList::empty(py).unbind(),
            _ordered: true,
            position: 0,
            by_id: PyDict::new(py).unbind(),
            deltas: false,
        }
    }

    fn position<'py>(&self, py: Python<'py>) -> PyResult<Option<Bound<'py, PyDict>>> {
        if !self._ordered {
            return Ok(None);
        }
        let mut steps = 0;
        for part in self.timeline.bind(py).iter() {
            if field(part.cast()?, "kind")?.eq("step")? {
                steps += 1;
            }
        }
        Ok(Some(row!(py,"text"=>self.position,"steps"=>steps)))
    }

    fn note(&mut self, event: &Bound<'_, PyDict>) -> PyResult<()> {
        if !self._ordered {
            return Ok(());
        }
        let py = event.py();
        let list = self.timeline.bind(py);
        let kind = field(event, "k")?;
        if kind.eq("text")? {
            let end = self.position
                + event
                    .get_item("text")?
                    .map(|t| timeline_width(&t))
                    .transpose()?
                    .unwrap_or(0);
            text_part(
                list,
                self.position,
                end,
                event.get_item("block")?.as_ref(),
                event.get_item("phase")?.as_ref(),
            )?;
            self.position = end;
        } else if kind.eq("step")? {
            list.append(row!(py,"kind"=>"step","id"=>event.as_any().get_item("id")?))?;
        }
        if list.len() > timeline::MAX_PARTS {
            list.call_method0("clear")?;
            self._ordered = false;
        }
        Ok(())
    }

    fn stream<'py>(&mut self, ev: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyList>> {
        let out = PyList::empty(ev.py());
        let Ok(ev) = ev.cast::<PyDict>() else {
            return Ok(out);
        };
        let kind = field(ev, "type")?;
        if kind.eq("content_block_start")?
            && let Ok(block) = field(ev, "content_block")?.cast_into::<PyDict>()
            && field(&block, "type")?.eq("text")?
        {
            self.gap(&out)?;
        } else if kind.eq("content_block_delta")?
            && let Ok(delta) = field(ev, "delta")?.cast_into::<PyDict>()
            && field(&delta, "type")?.eq("text_delta")?
        {
            self.deltas = true;
            let text = field(&delta, "text")?;
            if text.is_instance_of::<PyString>() && text.is_truthy()? {
                self.add_text(&out, &text)?;
            }
        }
        Ok(out)
    }

    fn assistant<'py>(
        &mut self,
        content: &Bound<'py, PyAny>,
        tool_use: &Bound<'py, PyAny>,
        text_block: &Bound<'py, PyAny>,
        limits: (isize, usize, isize),
    ) -> PyResult<Bound<'py, PyList>> {
        let py = content.py();
        let out = PyList::empty(py);
        let (size, maximum, tight) = limits;
        for block in content.try_iter()? {
            let b = block?;
            if b.is_instance(tool_use)? {
                let id = b.getattr("id")?;
                let e = bound_event(
                    &row!(py,"k"=>"step","id"=>&id,"tool"=>b.getattr("name")?,
                    "input"=>clip(&b.getattr("input")?,size)?),
                    maximum,
                    tight,
                )?;
                let saved = e.copy()?;
                saved.del_item("k")?;
                saved.set_item("text", "")?;
                saved.set_item("error", false)?;
                self.steps.bind(py).append(&saved)?;
                self.by_id.bind(py).set_item(&id, &saved)?;
                out.append(e)?;
            } else if !self.deltas && b.is_instance(text_block)? {
                let text = b.getattr("text")?;
                if text.is_truthy()? {
                    self.gap(&out)?;
                    self.add_text(&out, &text)?;
                }
            }
        }
        Ok(out)
    }

    fn results<'py>(
        &self,
        message: &Bound<'py, PyAny>,
        result_block: &Bound<'py, PyAny>,
        history: &Bound<'py, PyAny>,
        limits: (isize, usize, isize),
    ) -> PyResult<(Bound<'py, PyList>, Bound<'py, PyList>)> {
        let py = message.py();
        let out = PyList::empty(py);
        let images = PyList::empty(py);
        let count = history.getattr("COUNT")?.extract::<usize>()?;
        let (size, maximum, tight) = limits;
        for block in message.getattr("content")?.try_iter()? {
            let b = block?;
            if !b.is_instance(result_block)? {
                continue;
            }
            let id = b.getattr("tool_use_id")?;
            let content = b.getattr("content")?;
            let error = b.getattr("is_error")?.is_truthy()?;
            let e = bound_event(
                &row!(py,"k"=>"result","id"=>&id,"text"=>clip(&text_of(&content)?,size)?,
                "error"=>error),
                maximum,
                tight,
            )?;
            let pictures = if error {
                PyList::empty(py)
            } else {
                history
                    .call_method1("claude_result_blocks", (&content,))?
                    .cast_into::<PyList>()?
                    .get_slice(0, count.saturating_sub(images.len()))
            };
            if let Some(step) = self.by_id.bind(py).get_item(&id)? {
                step.set_item("text", field(&e, "text")?)?;
                step.set_item("error", error)?;
                let input = step.get_item("input")?;
                if !error {
                    let changes = diffs::tool_changes(&step.get_item("tool")?, &input)?;
                    if !changes.is_empty() {
                        step.set_item("changes", &changes)?;
                        e.set_item("changes", changes)?;
                    }
                }
                let refs = history.call_method1(
                    "claude_result_refs",
                    (message.getattr("uuid")?, images.len(), &pictures, input),
                )?;
                if refs.is_truthy()? {
                    step.set_item("images", &refs)?;
                    e.set_item("images", refs)?;
                }
            }
            for picture in pictures.iter() {
                let source = picture.get_item("source")?;
                images.append(row!(py,"mime"=>source.get_item("media_type")?, "data"=>source.get_item("data")?))?;
            }
            out.append(e)?;
        }
        Ok((out, images))
    }
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<Feed>()?;
    m.add_function(wrap_pyfunction!(clip, m)?)?;
    m.add_function(wrap_pyfunction!(bound_event, m)?)?;
    m.add_function(wrap_pyfunction!(text_of, m)?)?;
    m.add_function(wrap_pyfunction!(ask_event, m)?)
}
