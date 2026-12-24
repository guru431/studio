//! Поиск ведётся только по переданному тексту. Вызов не имеет доступа к БД и оригиналам.
use crate::text::{decimal, lines, trim, word};
use pyo3::prelude::*;
use regex::Regex;
use std::collections::HashMap;
use std::sync::LazyLock;

pub type Day = (u32, u32, u32);
static DATE: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"\d{4}-\d\d-\d\d|\d{1,2}[./]\d{1,2}[./]\d{4}").unwrap());
static MARK: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"(?i)срок[\p{L}\p{N}_]*|дедлайн|выполнить до|до|deadline|due").unwrap()
});
static MEETING: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"(?i)встреч|совещани|протокол|заседани|meeting").unwrap());
static SHEET: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"^(.+?) \[(\d+)] (.*)$").unwrap());

pub fn sheet_row(line: &str) -> Option<(&str, &str, &str)> {
    let (_, [name, number, body]) = SHEET.captures(line)?.extract();
    Some((name, number, body))
}

pub(super) fn valid_date((year, month, day): Day) -> Option<Day> {
    let days = match month {
        2 if year % 4 == 0 && (year % 100 != 0 || year % 400 == 0) => 29,
        2 => 28,
        4 | 6 | 9 | 11 => 30,
        1..=12 => 31,
        _ => return None,
    };
    (year > 0 && year <= 9999 && day > 0 && day <= days).then_some((year, month, day))
}

fn parse_date(value: &str, table: bool) -> Option<Day> {
    let iso = value.contains('-');
    let mut parts = value.split(['-', '.', '/']);
    let (a, b, c) = (parts.next()?, parts.next()?, parts.next()?);
    if parts.next().is_some() || !(1..=2).contains(&b.chars().count()) {
        return None;
    }
    let (year, day) = if iso { (a, c) } else { (c, a) };
    if year.chars().count() != 4
        || !(1..=2).contains(&day.chars().count())
        || (!table && iso && !value.is_ascii())
    {
        return None;
    }
    // В фильтрах сохраняем форматы strptime, в тексте принимаем и смешанные разделители.
    if table
        && (!b.is_ascii()
            || (!day.is_ascii() && !day.starts_with(['1', '2']))
            || (!iso && value.contains('/') && value.contains('.'))
            || (iso && (value.contains('/') || value.contains('.'))))
    {
        return None;
    }
    valid_date((
        decimal(year)? as u32,
        decimal(b)? as u32,
        decimal(day)? as u32,
    ))
}

#[pyfunction]
pub fn table_day(text: &str) -> Option<Day> {
    parse_date(trim(text).split([' ', 'T']).next()?, true)
}

fn boundary(text: &str, m: &regex::Match<'_>) -> bool {
    !text[..m.start()].chars().next_back().is_some_and(word)
        && !text[m.end()..].chars().next().is_some_and(word)
}

#[pyfunction]
pub fn dated(text: &str) -> Option<Day> {
    let date = DATE.find_iter(text).find(|m| boundary(text, m))?;
    parse_date(date.as_str(), false)
}

fn marker(text: &str) -> Option<usize> {
    for m in MARK.find_iter(text) {
        if boundary(text, &m) {
            return Some(m.end());
        }
        // Если начало «выполнить до» оказалось внутри слова, остаётся отдельное «до».
        if m.as_str().contains(' ') && !text[m.end()..].chars().next().is_some_and(word) {
            return Some(m.end());
        }
    }
    None
}

type Hits<'a> = (usize, Vec<(usize, usize, &'a str)>);

#[pyfunction]
pub fn record_hits<'a>(
    py: Python<'_>,
    text: &'a str,
    folded: &str,
    term: &str,
    limit: usize,
) -> Hits<'a> {
    py.detach(|| {
        let needle = memchr::memmem::Finder::new(term);
        let mut count = 0;
        let mut hits = Vec::new();
        // casefold меняет длину слов, но сохраняет разделители строк. Возвращаем только исходные строки.
        for (i, (line, lower)) in lines(text).zip(lines(folded)).enumerate() {
            if let Some(at) = needle.find(lower.as_bytes()) {
                count += 1;
                if hits.len() < limit {
                    hits.push((i, lower[..at].chars().count(), line));
                }
            }
        }
        (count, hits)
    })
}

#[pyfunction]
pub fn record_dates<'a>(
    py: Python<'_>,
    name: &str,
    text: &'a str,
    folded: &str,
    deadlines: bool,
    who: &str,
    term: &str,
) -> Vec<(usize, Day, &'a str)> {
    py.detach(|| {
        let workbook = name.to_ascii_lowercase().ends_with(".xlsx");
        let meeting = MEETING.is_match(name);
        let mut columns = HashMap::new();
        let mut lower = lines(folded);
        let mut out = Vec::new();
        for (i, line) in lines(text).enumerate() {
            let mut source = line;
            let mut labeled = false;
            if let Some((sheet, _, body)) = workbook.then(|| sheet_row(line)).flatten() {
                let col = columns.entry(sheet).or_insert_with(|| {
                    body.split('\t').position(|s| {
                        if deadlines {
                            marker(s).is_some()
                        } else {
                            MEETING.is_match(s)
                        }
                    })
                });
                if let Some(col) = *col {
                    labeled = true;
                    if let Some(cell) = body.split('\t').nth(col) {
                        if deadlines || dated(cell).is_some() {
                            source = cell;
                        }
                    }
                }
            }
            if deadlines {
                if !folded.is_empty() {
                    let s = lower.next().unwrap_or_default();
                    if !s.contains(who) || !s.contains(term) {
                        continue;
                    }
                }
                let mark = marker(source);
                if source == line && mark.is_none() {
                    continue;
                }
                if let Some(pos) = mark {
                    if dated(&source[pos..]).is_some() {
                        source = &source[pos..];
                    }
                }
            } else if !(labeled
                || MEETING.is_match(line)
                || (meeting && i < 4 && marker(line).is_none()))
            {
                continue;
            }
            let day = dated(source).or_else(|| if i == 0 { dated(name) } else { None });
            if let Some(d) = day {
                out.push((i, d, line));
            }
        }
        out
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn date_boundaries_and_deadline_marker() {
        assert_eq!(
            dated("код_2025-01-01. Протокол 29/02/2024"),
            Some((2024, 2, 29))
        );
        assert_eq!(dated("29.02.1900"), None);
        assert_eq!(table_day("29.2.2000 12:00"), Some((2000, 2, 29)));
        assert_eq!(marker("готово досрочно"), None);
        assert!(marker("перевыполнить до 10.02.2025").is_some());
    }
}

static PEOPLE: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"(?i)(?:участники|присутствовали|ответственн[\p{L}\p{N}_]*|исполнител[\p{L}\p{N}_]*|сотрудник[\p{L}\p{N}_]*|attendees|part[iİı]c[iİı]pants)[\s\x1c-\x1f]*[:=][\s\x1c-\x1f]*([^\n\t]+)").unwrap()
});
static OBJECTS: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"(?i)(?:объект[\p{L}\p{N}_]*|проект[\p{L}\p{N}_]*|площадк[\p{L}\p{N}_]*|project|locat[iİı]on)[\s\x1c-\x1f]*[:=][\s\x1c-\x1f]*([^\n\t]+)").unwrap()
});

#[pyfunction]
pub fn record_fields<'a>(py: Python<'_>, text: &'a str) -> (Vec<&'a str>, Vec<&'a str>) {
    py.detach(|| {
        let fields = |pattern: &Regex| {
            pattern
                .captures_iter(text)
                .map(|cap| cap.extract::<1>().1[0])
                .collect()
        };
        (fields(&PEOPLE), fields(&OBJECTS))
    })
}

#[pyfunction]
pub fn record_context<'py>(
    py: Python<'py>,
    nearby: Vec<String>,
    term: &str,
) -> PyResult<Bound<'py, pyo3::types::PyDict>> {
    let context = nearby
        .iter()
        .map(|line| line.chars().take(500).collect::<String>())
        .collect::<Vec<_>>()
        .join("\n");
    let (groups, objects) = record_fields(py, &context);
    let mut seen = std::collections::HashSet::new();
    let mut people = vec![];
    for s in groups
        .iter()
        .flat_map(|group| group.split([',', ';']))
        .map(trim)
    {
        if !s.is_empty() && seen.insert(s) {
            let folded = pyo3::types::PyString::new(py, s).call_method0("casefold")?;
            if !folded.extract::<&str>()?.contains(term) {
                people.push(s);
            }
        }
    }
    let meetings = nearby
        .iter()
        .filter(|s| MEETING.is_match(s))
        .map(|s| s.chars().take(300).collect::<String>())
        .collect::<Vec<_>>();
    let d = pyo3::types::PyDict::new(py);
    d.set_item("text", &context)?;
    d.set_item("people", people)?;
    d.set_item("objects", objects)?;
    d.set_item("meetings", meetings)?;
    Ok(d)
}

#[pyfunction]
pub fn namesakes(py: Python<'_>, text: &str, term: &str) -> PyResult<Vec<String>> {
    py.detach(||{
        let escaped=regex::escape(term);
        let pattern=Regex::new(&format!(r"(?i)\b{escaped}(?:а|у|ым|ом|е|ой|ых|ыми)?\b(?:[ \t]+[а-яa-zİı]\.(?:[ \t]*[а-яa-zİı]\.)?)?"))
            .map_err(|_|pyo3::exceptions::PyValueError::new_err("term"))?;
        let mut found=std::collections::BTreeSet::new();
        for m in pattern.find_iter(text).filter(|m|m.as_str().contains('.')){
            found.insert(trim(m.as_str()));
            if found.len()>20{found.pop_last();}
        }
        Ok(found.into_iter().map(str::to_owned).collect())
    })
}

#[pyfunction]
pub fn mask_columns(py: Python<'_>, text: &str) -> PyResult<(String, Vec<String>)> {
    let mut columns = HashMap::<&str, std::collections::HashSet<usize>>::new();
    let mut hidden = vec![];
    let mut out = String::new();
    for (n, line) in lines(text).enumerate() {
        if n > 0 {
            out.push('\n');
        }
        let Some((sheet, index, body)) = sheet_row(line) else {
            out.push_str(line);
            continue;
        };
        out.push_str(sheet);
        out.push_str(" [");
        out.push_str(index);
        out.push_str("] ");
        for (i, s) in body.split('\t').enumerate() {
            if i > 0 {
                out.push('\t');
            }
            let value = trim(s);
            if matches!(
                pyo3::types::PyString::new(py, value)
                    .call_method0("casefold")?
                    .extract::<&str>()?,
                "пароль" | "password"
            ) {
                columns.entry(sheet).or_default().insert(i);
            } else if !s.is_empty() && columns.get(sheet).is_some_and(|cols| cols.contains(&i)) {
                hidden.push(s.to_owned());
                out.push_str(&format!("⟦•••• {}⟧", hidden.len()));
                continue;
            }
            out.push_str(s);
        }
    }
    Ok((out, hidden))
}
