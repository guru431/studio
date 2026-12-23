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

fn valid_date((year, month, day): Day) -> Option<Day> {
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
