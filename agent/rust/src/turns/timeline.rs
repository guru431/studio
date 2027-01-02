//! Позиции фрагментов в кодовых единицах UTF-16, как в строках браузера.
use super::*;
use pyo3::types::PySet;

pub(super) const MAX_PARTS: usize = 2000;

#[pyfunction]
pub(crate) fn timeline_width(text: &Bound<'_, PyAny>) -> PyResult<usize> {
    if let Ok(value) = text.extract::<&str>() {
        return Ok(if value.is_ascii() {
            value.len()
        } else {
            value.encode_utf16().count()
        });
    }
    // Не все имена Windows представимы в UTF-8.
    Ok(text
        .call_method1("encode", ("utf-16-le", "surrogatepass"))?
        .len()?
        / 2)
}

#[pyfunction(signature = (parts, start, end, *, block=None, phase=None))]
pub(super) fn text_part<'py>(
    parts: &Bound<'py, PyList>,
    start: usize,
    end: usize,
    block: Option<&Bound<'py, PyAny>>,
    phase: Option<&Bound<'py, PyAny>>,
) -> PyResult<()> {
    if end <= start {
        return Ok(());
    }
    let none = parts.py().None().into_bound(parts.py());
    let (block, phase) = (block.unwrap_or(&none), phase.unwrap_or(&none));
    if let Some(last) = parts.len().checked_sub(1) {
        let prev = parts.get_item(last)?.cast_into::<PyDict>()?;
        if field(&prev, "kind")?.eq("text")?
            && field(&prev, "end")?.eq(start)?
            && field(&prev, "block")?.eq(block)?
            && field(&prev, "phase")?.eq(phase)?
        {
            return prev.set_item("end", end);
        }
    }
    let part = row!(parts.py(), "kind"=> "text", "start"=>start, "end"=>end);
    if block.is_instance_of::<PyString>() {
        part.set_item("block", slice(block, 0, 200)?)?;
    }
    if matches!(
        phase.extract::<&str>(),
        Ok("commentary" | "partial_answer" | "final_answer")
    ) {
        part.set_item("phase", phase)?;
    }
    parts.append(part)
}

fn timeline<'py>(message: &Bound<'py, PyDict>) -> PyResult<Bound<'py, PyList>> {
    if let Some(list) = message.get_item("timeline")? {
        return Ok(list.cast_into()?);
    }
    let list = PyList::empty(message.py());
    message.set_item("timeline", &list)?;
    Ok(list)
}

#[pyfunction(signature = (message, text, *, block=None, phase=None))]
fn append_text<'py>(
    message: &Bound<'py, PyDict>,
    text: &Bound<'py, PyAny>,
    block: Option<&Bound<'py, PyAny>>,
    phase: Option<&Bound<'py, PyAny>>,
) -> PyResult<()> {
    let parts = timeline(message)?;
    let mut start = 0;
    for part in parts.iter().rev() {
        let part = part.cast::<PyDict>()?;
        if field(part, "kind")?.eq("text")? {
            start = field(part, "end")?.extract::<usize>()?;
            break;
        }
    }
    message.set_item("text", field(message, "text")?.add(text)?)?;
    text_part(
        &parts,
        start,
        start.saturating_add(timeline_width(text)?),
        block,
        phase,
    )
}

#[pyfunction]
fn append_step(message: &Bound<'_, PyDict>, step: &Bound<'_, PyDict>) -> PyResult<()> {
    field(message, "steps")?.cast::<PyList>()?.append(step)?;
    timeline(message)?
        .append(row!(message.py(),"kind"=>"step", "id"=>step.as_any().get_item("id")?))
}

#[pyfunction(signature = (parts, steps, *, cut=0, prefix=None))]
pub(crate) fn timeline_tail<'py>(
    parts: &Bound<'py, PyAny>,
    steps: &Bound<'py, PyAny>,
    cut: usize,
    prefix: Option<&Bound<'py, PyAny>>,
) -> PyResult<Bound<'py, PyList>> {
    let py = parts.py();
    let kept = PySet::empty(py)?;
    for step in steps.try_iter()? {
        kept.add(step?.get_item("id")?)?;
    }
    let offset = prefix.map(timeline_width).transpose()?.unwrap_or(0);
    let out = PyList::empty(py);
    text_part(&out, 0, offset, None, None)?;
    let adjust = |n: usize| n.saturating_sub(cut).saturating_add(offset);
    for part in parts.try_iter()? {
        let part = part?.cast_into::<PyDict>()?;
        let kind = field(&part, "kind")?;
        if kind.eq("step")? && kept.contains(part.as_any().get_item("id")?)? {
            out.append(part.copy()?)?;
        } else if kind.eq("text")? {
            let end = field(&part, "end")?.extract::<usize>()?;
            if end > cut {
                text_part(
                    &out,
                    adjust(field(&part, "start")?.extract()?),
                    adjust(end),
                    part.get_item("block")?.as_ref(),
                    part.get_item("phase")?.as_ref(),
                )?;
            }
        }
    }
    Ok(out)
}

#[pyfunction]
pub(super) fn timeline_compact<'py>(message: &Bound<'py, PyDict>) -> PyResult<Bound<'py, PyDict>> {
    if let Some(parts) = message.get_item("timeline")? {
        let parts = parts.cast::<PyList>()?;
        if !(2..=MAX_PARTS).contains(&parts.len())
            || !parts.iter().any(|p| {
                p.get_item("kind")
                    .is_ok_and(|k| k.eq("text").unwrap_or(false))
            })
        {
            message.del_item("timeline")?;
        }
    }
    Ok(message.clone())
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("TIMELINE_MAX", MAX_PARTS)?;
    m.add_function(wrap_pyfunction!(timeline_width, m)?)?;
    m.add_function(wrap_pyfunction!(text_part, m)?)?;
    m.add_function(wrap_pyfunction!(append_text, m)?)?;
    m.add_function(wrap_pyfunction!(append_step, m)?)?;
    m.add_function(wrap_pyfunction!(timeline_tail, m)?)?;
    m.add_function(wrap_pyfunction!(timeline_compact, m)?)
}
