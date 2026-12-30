//! Пагинация записей из разрешённых баз и выгрузка встреч и сроков.
use crate::lookup::{date_bound, iso, lookup_rows};
use crate::records::dated;
use crate::selection::escape;
use pyo3::exceptions::PyOverflowError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet, PySlice, PyString};
use std::collections::{BTreeMap, BTreeSet};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;

#[pyfunction]
pub fn join_chunks<'py>(rows: &Value<'py>, overlap: isize) -> PyResult<Value<'py>> {
    // Срезы Python уже измеряются в символах. Не перекодируем весь документ в UTF-8 и обратно.
    let py = rows.py();
    let out = PyList::empty(py);
    let tail = PySlice::new(py, overlap, isize::MAX, 1);
    for row in rows.try_iter()? {
        let row = row?;
        let value = row.get_item(1)?;
        if overlap > 0 && row.get_item(0)?.gt(1)? {
            out.append(value.get_item(&tail)?)?;
        } else {
            out.append(value)?;
        }
    }
    PyString::new(py, "").call_method1("join", (out,))
}

#[derive(PartialEq, Eq, PartialOrd, Ord)]
enum RecordKey {
    Line(usize),
    Hash(String),
}

#[pyfunction]
pub fn record_page<'py>(
    bases: &Value<'py>,
    body: &Value<'py>,
    today: &str,
    done: &Bound<'py, PySet>,
    read_text: &Value<'py>,
    maximum: usize,
) -> PyResult<Dict<'py>> {
    record_page_by(
        bases,
        body,
        today,
        done,
        |id, state| read_text.call1((id, state)),
        maximum,
    )
}

pub(super) fn record_page_by<'py>(
    bases: &Value<'py>,
    body: &Value<'py>,
    today: &str,
    done: &Bound<'py, PySet>,
    read_text: impl Fn(&str, Value<'py>) -> PyResult<Value<'py>>,
    maximum: usize,
) -> PyResult<Dict<'py>> {
    let py = bases.py();
    let mode = body.getattr("mode")?.extract::<String>()?;
    let mentions = matches!(mode.as_str(), "mentions" | "person" | "connections");
    let recent = matches!(mode.as_str(), "meetings" | "person" | "connections")
        || body.getattr("recent")?.is_truthy()?;
    let stable = body.getattr("stable_order")?.is_truthy()?;
    let shared = body.getattr("shared")?.is_truthy()?;
    let source = body
        .getattr("source")?
        .call_method0("strip")?
        .call_method0("casefold")?;
    let kind = body
        .getattr("kind")?
        .call_method0("lower")?
        .extract::<String>()?;
    let suffix = if kind.is_empty() {
        kind
    } else {
        format!(".{}", kind.trim_start_matches('.'))
    };
    let status = body.getattr("status")?.extract::<String>()?;
    let offset = body.getattr("offset")?.extract::<usize>()?;
    let count = offset.saturating_add(body.getattr("limit")?.extract::<usize>()?);
    let (start, end) = (date_bound(body, "start")?, date_bound(body, "end")?);
    let date = py
        .import("datetime")?
        .getattr("date")?
        .getattr("fromisoformat")?;
    let now = date.call1((today,))?;
    let mut candidates = BTreeSet::new();
    let mut page = BTreeMap::new();
    let (mut total, mut pending, mut week, mut late) = (0usize, 0usize, 0usize, 0usize);
    for base in bases.try_iter()? {
        let base = base?;
        let label = base.get_item("name")?;
        if (shared && !base.get_item("shared")?.is_truthy()?)
            || !label.call_method0("casefold")?.contains(&source)?
        {
            continue;
        }
        for doc in base.get_item("documents")?.try_iter()? {
            let doc = doc?;
            let name = doc.get_item("name")?;
            if !suffix.is_empty()
                && !name
                    .call_method0("casefold")?
                    .extract::<&str>()?
                    .ends_with(&suffix)
            {
                continue;
            }
            let name = name.extract::<String>()?;
            let id = doc.get_item("id")?.extract::<String>()?;
            let content = read_text(&id, doc.get_item("state")?)?;
            if content.is_none() {
                pending += 1;
                continue;
            }
            let text = content.extract::<&str>()?;
            let mut day = String::new();
            if mentions {
                day = match dated(&name)
                    .or_else(|| dated(&text.chars().take(500).collect::<String>()))
                {
                    Some(d) => iso(d),
                    None => doc
                        .get_item("uploaded")?
                        .call_method0("isoformat")?
                        .extract()?,
                };
                if start.as_ref().is_some_and(|s| s > &day)
                    || end.as_ref().is_some_and(|e| e < &day)
                {
                    continue;
                }
            }
            let mut rows = lookup_rows(py, &name, text, body, maximum)?;
            while let Some(item) = rows.__next__(py)? {
                if total >= maximum {
                    return Err(PyOverflowError::new_err(
                        "Слишком много совпадений, уточните запрос",
                    ));
                }
                let key = if mentions {
                    item.set_item("date", &day)?;
                    if let Some(names) = item.get_item("candidates")? {
                        for value in names.try_iter()? {
                            candidates.insert(value?.extract::<String>()?);
                            if candidates.len() > 20 {
                                candidates.pop_last();
                            }
                        }
                    }
                    RecordKey::Line(
                        item.get_item("key")?
                            .map(|v| v.extract())
                            .transpose()?
                            .unwrap_or(0),
                    )
                } else {
                    day = item.as_any().get_item("date")?.extract()?;
                    RecordKey::Hash(item.as_any().get_item("key")?.extract()?)
                };
                let mut completed = false;
                if mode == "deadlines" {
                    completed = done.contains((&id, item.as_any().get_item("key")?))?;
                    let overdue = day.as_str() < today;
                    let days = date
                        .call1((&day,))?
                        .sub(&now)?
                        .getattr("days")?
                        .extract::<i32>()?;
                    if !completed {
                        week += usize::from((0..=6).contains(&days));
                        late += usize::from(overdue);
                    }
                    if matches!(status.as_str(), "open" | "overdue") && completed
                        || status == "done" && !completed
                        || status == "overdue" && !overdue
                    {
                        continue;
                    }
                    item.set_item("done", completed)?;
                    item.set_item("overdue", overdue)?;
                    item.set_item("days", days)?;
                }
                total += 1;
                item.set_item("id", &id)?;
                item.set_item("name", &name)?;
                item.set_item("base", &label)?;
                // Порядковый номер сохраняет порядок ввода при равенстве остальных полей.
                let tie = if recent { usize::MAX - total } else { total };
                page.insert(
                    (
                        !stable && completed,
                        day.clone(),
                        name.clone(),
                        id.clone(),
                        key,
                        tie,
                    ),
                    item,
                );
                if page.len() > count {
                    if recent {
                        page.pop_first();
                    } else {
                        page.pop_last();
                    }
                }
            }
        }
    }
    let mut items: Vec<_> = page.into_values().collect();
    if recent {
        items.reverse();
    }
    items.drain(..offset.min(items.len()));
    Ok(
        obj!(py,"items"=>items, "total"=>total,"week"=>week, "overdue"=>late,
        "pending"=>pending,"candidates"=>candidates.into_iter().collect::<Vec<_>>()),
    )
}

#[pyfunction]
pub fn record_table(
    items: &Value<'_>,
    meetings: bool,
    english: bool,
) -> PyResult<Vec<Vec<String>>> {
    let mut header = if english {
        vec![
            "Date",
            "Knowledge base",
            "Source",
            "Text",
            if meetings { "Attendees" } else { "Assignee" },
            "Object",
        ]
    } else {
        vec![
            "Дата",
            "База знаний",
            "Источник",
            "Текст",
            if meetings {
                "Участники"
            } else {
                "Исполнитель"
            },
            "Объект",
        ]
    };
    if !meetings {
        header.push(if english { "Status" } else { "Статус" });
    }
    let mut rows = vec![header.into_iter().map(str::to_owned).collect()];
    let states = if english {
        ["Done", "Overdue", "Open"]
    } else {
        ["Выполнено", "Просрочено", "В работе"]
    };
    for item in items.try_iter()? {
        let item = item?;
        let mut day = item
            .call_method1("get", ("date", ""))?
            .extract::<String>()?;
        if item.call_method1("get", ("approximate",))?.is_truthy()? {
            day.insert_str(0, "≈ ");
        }
        let mut row = vec![day];
        for field in ["base", "name", "text"] {
            row.push(item.get_item(field)?.extract()?);
        }
        for field in ["people", "objects"] {
            row.push(item.get_item(field)?.extract::<Vec<String>>()?.join(", "));
        }
        if !meetings {
            let index = if item.get_item("done")?.is_truthy()? {
                0
            } else if item.get_item("overdue")?.is_truthy()? {
                1
            } else {
                2
            };
            row.push(states[index].to_owned());
        }
        rows.push(row);
    }
    Ok(rows)
}

#[pyfunction]
pub fn record_html(rows: Vec<Vec<String>>, style: &str) -> String {
    let mut out = format!("<style>{style}</style><table>");
    for (i, row) in rows.iter().enumerate() {
        let (open, close) = if i == 0 {
            ("<th>", "</th>")
        } else {
            ("<td>", "</td>")
        };
        out.push_str("<tr>");
        for value in row {
            out.push_str(open);
            escape(&mut out, value, false);
            out.push_str(close);
        }
        out.push_str("</tr>");
    }
    out.push_str("</table>");
    out
}
