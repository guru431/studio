//! Корзина и «Хранилище». Список уже ограничен правами и блокировками на сервере.
use crate::text::space;
use pyo3::prelude::*;
use pyo3::types::PyDict;
use std::cmp::Reverse;
use std::collections::HashMap;

type Dict<'py> = Bound<'py, PyDict>;
pub(super) type Entry = (String, String, String, Option<String>, String, bool);
pub(super) type Deleted = (Entry, Option<String>, f64, i64);

fn title(text: String, head: usize) -> String {
    let mut result = String::new();
    let mut len = 0;
    for word in text.split(space).filter(|word| !word.is_empty()) {
        if len > 0 {
            result.push(' ');
            len += 1;
        }
        for ch in word.chars() {
            if len >= head {
                if result.ends_with(' ') {
                    result.pop();
                }
                result.push('…');
                return result;
            }
            result.push(ch);
            len += 1;
        }
    }
    result
}

fn item(py: Python<'_>, entry: Entry, head: usize) -> PyResult<(Dict<'_>, bool)> {
    let (kind, section, id, text, fallback, compact) = entry;
    let text = text.unwrap_or_default();
    let text = if compact { title(text, head) } else { text };
    let default = text.is_empty() && !fallback.is_empty();
    let text = if text.is_empty() { fallback } else { text };
    Ok((
        obj!(py, "kind" => kind, "section" => section, "id" => id, "title" => text),
        default,
    ))
}

#[pyfunction]
pub fn recycle_items<'py>(
    py: Python<'py>,
    rows: &Bound<'py, PyAny>,
    head: usize,
) -> PyResult<Vec<Dict<'py>>> {
    let mut grouped = RecycleGroups::default();
    for row in rows.try_iter()? {
        grouped.push(py, row?.extract()?, head)?;
    }
    Ok(grouped.finish())
}

#[derive(Default)]
pub(super) struct RecycleGroups<'py> {
    groups: HashMap<(String, Option<String>, u64), usize>,
    items: Vec<(f64, Dict<'py>, i128)>,
}

impl<'py> RecycleGroups<'py> {
    pub(super) fn push(
        &mut self,
        py: Python<'py>,
        (entry, group, deleted, size): Deleted,
        head: usize,
    ) -> PyResult<()> {
        let Self { groups, items } = self;
        // SQLite REAL: равные метки удаления, включая оба нуля, образуют одну группу.
        let stamp = if deleted == 0.0 { 0 } else { deleted.to_bits() };
        let key = (entry.0.clone(), group, stamp);
        let index = *groups.entry(key).or_insert(items.len());
        if index == items.len() {
            let (out, default) = item(py, entry, head)?;
            out.set_item("deleted", deleted)?;
            out.set_item("bytes", size)?;
            if default {
                out.set_item("title_default", true)?;
            }
            items.push((deleted, out, i128::from(size)));
        } else {
            let (_, out, bytes) = &mut items[index];
            *bytes += i128::from(size);
            out.set_item("bytes", *bytes)?;
        }
        Ok(())
    }

    pub(super) fn finish(self) -> Vec<Dict<'py>> {
        let mut items = self.items;
        items.sort_by(|a, b| b.0.partial_cmp(&a.0).unwrap_or(std::cmp::Ordering::Equal));
        items.into_iter().map(|(_, item, _)| item).collect()
    }
}

#[pyfunction]
pub fn recycle_storage(
    py: Python<'_>,
    mut rows: Vec<(Entry, i64)>,
    counts: Vec<(String, i64, i64)>,
    failures: Vec<(String, i64)>,
    head: usize,
    limit: usize,
) -> PyResult<Dict<'_>> {
    rows.sort_by_key(|row| Reverse(row.1));
    let mut heaviest = Vec::new();
    for (entry, size) in rows.into_iter().take(limit) {
        let (out, _) = item(py, entry, head)?;
        out.set_item("bytes", size)?;
        heaviest.push(out);
    }
    let trash = PyDict::new(py);
    for (section, count, size) in counts {
        if count == 0 {
            continue;
        }
        if let Some(total) = trash.get_item(&section)? {
            total.set_item("count", total.get_item("count")?.add(count)?)?;
            total.set_item("bytes", total.get_item("bytes")?.add(size)?)?;
        } else {
            trash.set_item(section, obj!(py, "count" => count, "bytes" => size))?;
        }
    }
    let failed = PyDict::new(py);
    for (section, count) in failures {
        if count != 0 {
            failed.set_item(section, count)?;
        }
    }
    Ok(obj!(py, "heaviest" => heaviest, "trash" => trash, "failed" => failed))
}
