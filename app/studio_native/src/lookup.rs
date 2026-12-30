//! Выдача одного уже доступного, маскированного документа. Формируем карточки по запросу,
//! чтобы ограниченная выборка по базе не держала в памяти всю выдачу со всеми контекстами.
use crate::records::{
    Day, dated, namesakes, record_context, record_dates, record_fields, record_hits, sheet_row,
};
use crate::text::{lines, trim};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyString};
use regex::Regex;
use sha2::{Digest, Sha256};
use std::sync::LazyLock;
use std::vec::IntoIter;

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;

fn folded(py: Python<'_>, text: &str) -> PyResult<String> {
    PyString::new(py, text).call_method0("casefold")?.extract()
}

pub(super) fn date_bound(query: &Value<'_>, attr: &str) -> PyResult<Option<String>> {
    let day = query.getattr(attr)?;
    if day.is_none() {
        Ok(None)
    } else {
        day.call_method0("isoformat")?.extract().map(Some)
    }
}

pub(super) fn iso((y, m, d): Day) -> String {
    format!("{y:04}-{m:02}-{d:02}")
}

// Ключ сохранённой отметки зависит от всей строки, включая невидимый хвост.
pub(super) fn record_key(i: usize, line: &str) -> String {
    let mut hash = Sha256::new();
    hash.update(i.to_string().as_bytes());
    hash.update(b"\n");
    hash.update(line.as_bytes());
    crate::digests::hex(hash.finalize().into())
}

enum Rows {
    Empty,
    Mentions {
        workbook: bool,
        matches: IntoIter<(usize, usize, String)>,
    },
    Person {
        total: usize,
        names: Vec<String>,
        text: String,
    },
    Connections {
        names: Vec<String>,
        term: String,
        lines: Vec<String>,
        hits: IntoIter<usize>,
    },
    Dates {
        meetings: bool,
        rows: IntoIter<(usize, Day, String)>,
        people: Vec<String>,
        objects: Vec<String>,
    },
}

#[pyclass]
pub struct LookupRows(Rows);

#[pymethods]
impl LookupRows {
    fn __iter__(slf: PyRef<'_, Self>) -> PyRef<'_, Self> {
        slf
    }

    pub(super) fn __next__<'py>(&mut self, py: Python<'py>) -> PyResult<Option<Dict<'py>>> {
        static ABOUT: LazyLock<Regex> =
            LazyLock::new(|| Regex::new(r"(?i)около|примерно|ориентир|приблиз").unwrap());
        let row = match &mut self.0 {
            Rows::Empty => return Ok(None),
            Rows::Mentions { workbook, matches } => {
                let Some((i, pos, line)) = matches.next() else {
                    return Ok(None);
                };
                let location = if *workbook {
                    sheet_row(&line).map(|(name, n, _)| format!("{name} [{n}]"))
                } else {
                    None
                };
                let start = pos.saturating_sub(300);
                let text: String = line.chars().skip(start).take(pos + 500 - start).collect();
                obj!(py,"text"=>text,"location"=>location.unwrap_or_else(||(i+1).to_string()),"key"=>i+1)
            }
            Rows::Person { total, names, text } => {
                let item = obj!(py,"count"=>*total,"candidates"=>&*names,"text"=>&*text);
                self.0 = Rows::Empty;
                item
            }
            Rows::Connections {
                names,
                term,
                lines,
                hits,
            } => {
                let Some(i) = hits.next() else {
                    return Ok(None);
                };
                let nearby = lines[i.saturating_sub(2)..(i + 3).min(lines.len())].to_vec();
                let item = record_context(py, nearby, term)?;
                item.set_item("candidates", &*names)?;
                item
            }
            Rows::Dates {
                meetings,
                rows,
                people,
                objects,
            } => {
                let Some((i, day, line)) = rows.next() else {
                    return Ok(None);
                };
                let key = record_key(i, &line);
                let item = obj!(py,"date"=>iso(day),"text"=>line.chars().take(1000).collect::<String>(),"key"=>key);
                if *meetings {
                    item.set_item("people", &*people)?;
                    item.set_item("objects", &*objects)?;
                    item.set_item(
                        "approximate",
                        dated(&line).is_none() || ABOUT.is_match(&line),
                    )?;
                } else {
                    let (p, o) = record_fields(py, &line);
                    if p.is_empty() {
                        item.set_item("people", &*people)?;
                    } else {
                        item.set_item("people", p)?;
                    }
                    if o.is_empty() {
                        item.set_item("objects", &*objects)?;
                    } else {
                        item.set_item("objects", o)?;
                    }
                }
                item
            }
        };
        Ok(Some(row))
    }
}

#[pyfunction]
pub fn lookup_rows(
    py: Python<'_>,
    name: &str,
    text: &str,
    query: &Value<'_>,
    maximum: usize,
) -> PyResult<LookupRows> {
    static SURNAME: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"^[а-яё-]{4,}(?:ский|цкий|ская|цкая)$").unwrap());
    static PROTOCOL: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"(?i)протокол|m[iİı]nutes").unwrap());
    let field = |k: &str| -> PyResult<String> { folded(py, trim(query.getattr(k)?.extract()?)) };
    let mode = query.getattr("mode")?.extract::<String>()?;
    let (mut term, subject, who) = (field("query")?, field("subject")?, field("who")?);
    let mentions = matches!(mode.as_str(), "mentions" | "person" | "connections");
    let lower = if !mentions && term.is_empty() && subject.is_empty() && who.is_empty() {
        String::new()
    } else {
        folded(py, text)?
    };
    if matches!(mode.as_str(), "person" | "connections") && SURNAME.is_match(&term) {
        term.pop();
        term.pop();
    }
    if !term.is_empty() || !subject.is_empty() {
        let combined = format!("{}\n{lower}", folded(py, name)?);
        if !combined.contains(&term) || !combined.contains(&subject) {
            return Ok(LookupRows(Rows::Empty));
        }
    }
    if mentions {
        let limit = if mode == "person" {
            3
        } else {
            maximum.saturating_add(1)
        };
        let (total, hits) = record_hits(py, text, &lower, &term, limit);
        if mode == "mentions" {
            return Ok(LookupRows(Rows::Mentions {
                workbook: name.to_ascii_lowercase().ends_with(".xlsx"),
                matches: hits
                    .into_iter()
                    .map(|(i, pos, line)| (i, pos, line.to_owned()))
                    .collect::<Vec<_>>()
                    .into_iter(),
            }));
        }
        let names = namesakes(py, text, &term)?;
        if mode == "person" {
            let sample = hits
                .iter()
                .map(|(_, _, s)| s.chars().take(300).collect::<String>())
                .collect::<Vec<_>>()
                .join("\n");
            return Ok(LookupRows(Rows::Person {
                total,
                names,
                text: if sample.is_empty() {
                    name.to_owned()
                } else {
                    sample
                },
            }));
        }
        return Ok(LookupRows(Rows::Connections {
            names,
            term,
            lines: lines(text).map(str::to_owned).collect(),
            hits: hits
                .into_iter()
                .map(|(i, _, _)| i)
                .collect::<Vec<_>>()
                .into_iter(),
        }));
    }
    let meetings = mode == "meetings";
    if meetings && !lower.contains(&who) {
        return Ok(LookupRows(Rows::Empty));
    }
    let (people, objects) = record_fields(py, text);
    if meetings && !people.is_empty() && !who.is_empty() {
        let mut found = false;
        for person in &people {
            if folded(py, person)?.contains(&who) {
                found = true;
                break;
            }
        }
        if !found {
            return Ok(LookupRows(Rows::Empty));
        }
    }
    let needle = if query.getattr("line_only")?.is_truthy()? {
        &term[..]
    } else {
        ""
    };
    let lower = if !who.is_empty() || !needle.is_empty() {
        &lower[..]
    } else {
        ""
    };
    let (start, end) = (date_bound(query, "start")?, date_bound(query, "end")?);
    let single = meetings
        && (PROTOCOL.is_match(name)
            || PROTOCOL.is_match(&text.chars().take(500).collect::<String>()));
    let mut rows = vec![];
    for (i, day, line) in record_dates(py, name, text, lower, !meetings, &who, needle) {
        let date = iso(day);
        if start.as_ref().is_some_and(|s| s > &date) || end.as_ref().is_some_and(|e| e < &date) {
            continue;
        }
        rows.push((i, day, line.to_owned()));
        if single {
            break;
        }
    }
    let people = if meetings {
        people.into_iter().take(30).map(str::to_owned).collect()
    } else if who.is_empty() {
        vec![]
    } else {
        vec![query.getattr("who")?.extract()?]
    };
    let objects = objects
        .into_iter()
        .take(if meetings { 30 } else { 1 })
        .map(str::to_owned)
        .collect();
    Ok(LookupRows(Rows::Dates {
        meetings,
        rows: rows.into_iter(),
        people,
        objects,
    }))
}
