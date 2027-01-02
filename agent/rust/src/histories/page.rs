//! Последние сообщения в байтовом бюджете кадра. Сохраняем исходную историю
//! и ссылки шкалы времени на оставшиеся шаги и UTF-16 фрагменты.
use super::{get, slice};
use crate::turns::{clip, timeline_tail, timeline_width};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};

struct Page<'py> {
    dumps: Bound<'py, PyAny>,
}

impl<'py> Page<'py> {
    // По умолчанию json.dumps использует ensure_ascii и разделители ", " и ": ".
    fn size(&self, value: &Bound<'py, PyAny>) -> PyResult<usize> {
        self.dumps.call1((value,))?.len()
    }

    fn shrink(
        &self,
        item: &Bound<'py, PyDict>,
        budget: usize,
        step_max: isize,
        steps_cut: &str,
        head_cut: &str,
    ) -> PyResult<Bound<'py, PyDict>> {
        let py = item.py();
        let item = item.copy()?;
        if item.contains("progress")? {
            item.del_item("progress")?;
        }
        let steps = PyList::empty(py);
        for step in get(&item, "steps")?.try_iter()? {
            steps.append(clip(&step?, step_max)?)?;
        }
        item.set_item("steps", &steps)?;
        if self.size(&item)? <= budget {
            return Ok(item);
        }

        let text = get(&item, "text")?;
        let length = text.len()?;
        let timeline = item.get_item("timeline")?;
        // Ширина исходного текста нужна максимум один раз даже при двоичном поиске.
        let original = if timeline.is_some() {
            timeline_width(&text)?
        } else {
            0
        };
        let shortened = |keep: usize, skip: usize, prefix: &str| -> PyResult<Bound<'py, PyDict>> {
            let result = item.copy()?;
            let rest = slice(&text, length - keep, length)?;
            result.set_item("text", PyString::new(py, prefix).add(&rest)?)?;
            let kept = steps.get_slice(skip, steps.len());
            result.set_item("steps", &kept)?;
            if let Some(parts) = &timeline {
                let cut = if keep == length {
                    0
                } else {
                    original.saturating_sub(timeline_width(&rest)?)
                };
                result.set_item(
                    "timeline",
                    timeline_tail(parts, &kept, cut, Some(&PyString::new(py, prefix)))?,
                )?;
            }
            Ok(result)
        };

        let mut prefix = if steps.is_empty() {
            String::new()
        } else {
            format!("{steps_cut}\n")
        };
        let bare = shortened(length, steps.len(), &prefix)?;
        let references = PyDict::new(py);
        if let Some(parts) = &timeline {
            for part in parts.try_iter()? {
                let part = part?;
                if get(&part, "kind")?.eq("step")? {
                    references.set_item(part.get_item("id")?, self.size(&part)? + 2)?;
                }
            }
        }
        if let Some(mut room) = budget.checked_sub(self.size(&bare)?) {
            let mut drop = steps.len();
            while drop > 0 {
                let step = steps.get_item(drop - 1)?;
                let reference = references
                    .get_item(step.get_item("id")?)?
                    .map(|n| n.extract::<usize>())
                    .transpose()?
                    .unwrap_or(0);
                let Some(left) = room.checked_sub(self.size(&step)? + 2 + reference) else {
                    break;
                };
                room = left;
                drop -= 1;
            }
            return shortened(length, drop, &prefix);
        }

        // Не осталось шагов. Подбираем наиболее длинный хвост текста по настоящему
        // размеру JSON с учётом экранирования и пересчитанных позиций.
        prefix.push_str(head_cut);
        prefix.push('\n');
        let (mut left, mut right) = (0, length.min(budget));
        while left < right {
            let n = (left + right).div_ceil(2);
            let candidate = shortened(n, steps.len(), &prefix)?;
            if self.size(&candidate)? <= budget {
                left = n;
            } else {
                right = n - 1;
            }
        }
        shortened(left, steps.len(), &prefix)
    }
}

#[pyfunction]
fn history_fit<'py>(
    items: &Bound<'py, PyList>,
    budget: isize,
    step_max: isize,
    steps_cut: &str,
    head_cut: &str,
) -> PyResult<Bound<'py, PyList>> {
    let py = items.py();
    // Карточки подтверждения и очередь уже могли исчерпать весь бюджет снимка.
    let budget = budget.max(0) as usize;
    let page = Page {
        dumps: py.import("json")?.getattr("dumps")?,
    };
    let (mut start, mut total) = (items.len(), 2);
    while start > 0 {
        let item = items.get_item(start - 1)?;
        total += page.size(&item)? + if start < items.len() { 2 } else { 0 };
        if total > budget {
            if start == items.len() {
                let last = page.shrink(
                    item.cast::<PyDict>()?,
                    budget.saturating_sub(2),
                    step_max,
                    steps_cut,
                    head_cut,
                )?;
                return PyList::new(py, [last]);
            }
            break;
        }
        start -= 1;
    }
    Ok(items.get_slice(start, items.len()))
}

pub(super) fn register(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(history_fit, module)?)
}
