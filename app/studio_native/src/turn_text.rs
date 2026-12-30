//! Текст ответа и рассуждения всех кругов. Лимиты и замены измеряются в знаках.
use crate::text::space;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyString};

type Value<'py> = Bound<'py, PyAny>;

#[pyclass]
pub struct TurnText {
    text: String,
    chars: usize,
}

#[pymethods]
impl TurnText {
    #[new]
    #[pyo3(signature = (text=""))]
    pub(crate) fn new(text: &str) -> Self {
        Self {
            text: text.to_owned(),
            chars: text.chars().count(),
        }
    }

    fn __len__(&self) -> usize {
        self.chars
    }

    #[getter]
    fn text(&self) -> &str {
        &self.text
    }

    pub fn append(&mut self, piece: &str) {
        self.text.push_str(piece);
        self.chars += piece.chars().count();
    }

    fn needs_space(&self) -> bool {
        self.text.chars().next_back().is_some_and(|c| !space(c))
    }

    fn replace_tail(&mut self, length: usize, replacement: &str) {
        // Индекс среза Python может быть отрицательным.
        let keep = if length <= self.chars {
            self.chars - length
        } else {
            self.chars.saturating_sub(length - self.chars)
        };
        let end = self
            .text
            .char_indices()
            .nth(keep)
            .map_or(self.text.len(), |(pos, _)| pos);
        self.text.truncate(end);
        self.chars = keep;
        self.append(replacement);
    }

    pub fn clip(&mut self, maximum: usize, mark: &str) -> bool {
        if self.chars <= maximum {
            return false;
        }
        self.replace_tail(self.chars - maximum, mark);
        true
    }
}

#[pyfunction]
pub(super) fn turn_thought<'py>(
    task: &Value<'py>,
    now: &Value<'py>,
) -> PyResult<(Option<Value<'py>>, Option<f64>)> {
    let text = task.getattr("reasoning")?;
    if !text.is_truthy()? {
        return Ok((None, None));
    }
    let start = task.getattr("think_from")?.extract::<Option<f64>>()?;
    let running = if let Some(start) = start {
        now.call0()?.extract::<f64>()? - start
    } else {
        0.
    };
    Ok((
        Some(text.getattr("text")?),
        Some(task.getattr("reasoning_sec")?.extract::<f64>()? + running),
    ))
}

#[pyfunction]
pub(super) fn turn_thought_end(task: &Value<'_>, now: &Value<'_>) -> PyResult<()> {
    if let Some(start) = task.getattr("think_from")?.extract::<Option<f64>>()? {
        let elapsed = now.call0()?.extract::<f64>()? - start;
        task.setattr(
            "reasoning_sec",
            task.getattr("reasoning_sec")?.extract::<f64>()? + elapsed,
        )?;
        task.setattr("think_from", task.py().None())?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn turn_card_wait(
    previous: Option<(f64, f64)>,
    now: f64,
    holding: bool,
    maximum: f64,
) -> Option<((f64, f64), f64)> {
    let (shown, mut counted) = previous.unwrap_or((now, now));
    if holding {
        counted = now;
    }
    (now - counted < maximum).then_some(((shown, counted), now - shown))
}

#[pyfunction]
pub(super) fn turn_output_full(
    params: &Bound<'_, PyDict>,
    limit: &Value<'_>,
    reserve: &Value<'_>,
) -> PyResult<bool> {
    if limit.is_none() {
        return Ok(false);
    }
    let available = limit.sub(reserve)?;
    for key in ["max_tokens", "max_completion_tokens"] {
        if let Some(value) = params.get_item(key)? {
            if value.ge(&available)? {
                return Ok(true);
            }
        } else if available.le(0)? {
            return Ok(true);
        }
    }
    Ok(false)
}

#[pyfunction]
pub(crate) fn turn_scan_failure<'py>(
    rows: &Value<'py>,
    count: usize,
    label: &str,
) -> PyResult<Option<Bound<'py, PyString>>> {
    for row in rows.try_iter()? {
        let row = row?;
        let state = row.get_item("state")?;
        if state.eq("error")? || state.eq("cancelled")? {
            return Ok(Some(PyString::new(
                rows.py(),
                &format!("{label}: {}", row.get_item("detail")?),
            )));
        }
    }
    Ok((rows.len()? < count)
        .then(|| PyString::new(rows.py(), &format!("{label}: документ удалён"))))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<TurnText>()?;
    m.add_function(wrap_pyfunction!(turn_thought, m)?)?;
    m.add_function(wrap_pyfunction!(turn_thought_end, m)?)?;
    m.add_function(wrap_pyfunction!(turn_card_wait, m)?)?;
    m.add_function(wrap_pyfunction!(turn_output_full, m)?)?;
    m.add_function(wrap_pyfunction!(turn_scan_failure, m)?)?;
    Ok(())
}
