//! Диапазоны дат и сводка рабочего календаря. Сегодняшнюю дату передаёт сервер.
use crate::records::valid_date;
use crate::text::{space, trim};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyInt, PyList};
use regex::Regex;
use std::collections::BTreeMap;
use std::sync::LazyLock;

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;

fn month_length(year: u32, month: u32) -> PyResult<u32> {
    (28..=31)
        .rev()
        .find(|&d| valid_date((year, month, d)).is_some())
        .ok_or_else(|| PyValueError::new_err("date"))
}

#[pyfunction]
pub fn relative_dates<'py>(
    action: &str,
    when: &Bound<'py, pyo3::types::PyString>,
    today: &Value<'py>,
) -> PyResult<(Value<'py>, Option<Value<'py>>)> {
    let datetime = today.py().import("datetime")?;
    let folded = when.call_method0("casefold")?;
    let value = trim(folded.extract()?);
    if action == "rates" {
        let delta = match value {
            "сегодня" | "today" => 0,
            "завтра" | "tomorrow" => 1,
            _ => return Err(PyValueError::new_err("Укажите «сегодня» или «завтра»")),
        };
        return Ok((
            today.add(datetime.getattr("timedelta")?.call1((delta,))?)?,
            None,
        ));
    }
    const MONTHS: [&str; 24] = [
        "январь",
        "февраль",
        "март",
        "апрель",
        "май",
        "июнь",
        "июль",
        "август",
        "сентябрь",
        "октябрь",
        "ноябрь",
        "декабрь",
        "january",
        "february",
        "march",
        "april",
        "may",
        "june",
        "july",
        "august",
        "september",
        "october",
        "november",
        "december",
    ];
    let bad = || PyValueError::new_err("Укажите год или название месяца и год");
    let mut parts: Vec<_> = value.split(space).filter(|s| !s.is_empty()).collect();
    let mut year = today.getattr("year")?.extract::<u32>()?;
    if parts
        .last()
        .is_some_and(|s| s.len() == 4 && s.bytes().all(|c| c.is_ascii_digit()))
    {
        year = parts.pop().unwrap().parse().map_err(|_| bad())?;
    }
    if year == 0 || parts.len() > 1 {
        return Err(bad());
    }
    let (first, last) = if let Some(part) = parts.first() {
        let month = (MONTHS.iter().position(|v| v == part).ok_or_else(bad)? % 12 + 1) as u32;
        (month, month)
    } else {
        (1, 12)
    };
    let date = datetime.getattr("date")?;
    Ok((
        date.call1((year, first, 1))?,
        Some(date.call1((year, last, month_length(year, last)?))?),
    ))
}

#[pyfunction]
pub fn calendar_days<'py>(first: u32, calendars: &Bound<'py, PyList>) -> PyResult<Dict<'py>> {
    static TOKEN: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"^([0-9]{1,2})(?:\*\+?|\+\*?)?$").unwrap());
    let py = calendars.py();
    let date = py.import("datetime")?.getattr("date")?;
    let out = PyDict::new(py);
    let unavailable = || PyValueError::new_err("calendar_year");
    for (i, info) in calendars.iter().enumerate() {
        let year = first.checked_add(i as u32).ok_or_else(unavailable)?;
        if !py
            .get_type::<PyInt>()
            .call1((info.get_item("year")?,))?
            .eq(year)?
        {
            return Err(unavailable());
        }
        let mut seen = [false; 12];
        let months = info.get_item("months")?;
        for entry in months.try_iter()? {
            let month = entry?
                .get_item("month")?
                .extract::<usize>()
                .ok()
                .filter(|n| (1..=12).contains(n))
                .ok_or_else(unavailable)?;
            seen[month - 1] = true;
        }
        if seen.contains(&false) {
            return Err(unavailable());
        }
        for entry in months.try_iter()? {
            let entry = entry?;
            let month = entry.get_item("month")?;
            for token in entry.get_item("days")?.extract::<&str>()?.split(',') {
                let Some(m) = TOKEN.captures(trim(token)) else {
                    return Err(PyValueError::new_err("calendar_day"));
                };
                let day = m[1].parse::<u32>().unwrap();
                out.set_item(
                    date.call1((year, &month, day))?,
                    if token.contains('*') { 2 } else { 1 },
                )?;
            }
        }
    }
    Ok(out)
}

#[pyfunction]
pub fn day_codes<'py>(py: Python<'py>, year: u32, month: u32, codes: &str) -> PyResult<Dict<'py>> {
    if codes.len() != month_length(year, month)? as usize
        || !codes.bytes().all(|v| b"0124".contains(&v))
    {
        return Err(PyValueError::new_err("Неизвестный формат календаря"));
    }
    let out = PyDict::new(py);
    let date = py.import("datetime")?.getattr("date")?;
    for (i, c) in codes.bytes().enumerate() {
        if c != b'0' {
            out.set_item(
                date.call1((year, month, i + 1))?,
                if c == b'2' { 2 } else { 1 },
            )?;
        }
    }
    Ok(out)
}

#[derive(Default)]
struct Month {
    work: u32,
    off: u32,
    short: u32,
}

// Число часов за неделю целое. Единственное деление — после подсчёта пятых долей часа.
fn hours(weekly: u32, work: u32, short: u32) -> f64 {
    (weekly as f64 * work as f64 - 5. * short as f64) / 5.
}

#[pyfunction]
pub fn calendar_report<'py>(
    start: &Value<'py>,
    end: &Value<'py>,
    weekly: u32,
    days: &Dict<'py>,
    source: &str,
) -> PyResult<Dict<'py>> {
    let py = start.py();
    let from = start.call_method0("toordinal")?.extract::<u32>()?;
    let to = end.call_method0("toordinal")?.extract::<u32>()?;
    if to < from || to - from > 365 {
        return Err(PyValueError::new_err("Укажите период до года"));
    }
    let date = start.getattr("fromordinal")?;
    let mut groups = BTreeMap::<String, Month>::new();
    let mut short = Vec::new();
    let mut off = Vec::new();
    let mut work = 0;
    for n in from..=to {
        let day = date.call1((n,))?;
        let key = day
            .call_method1("strftime", ("%Y-%m",))?
            .extract::<String>()?;
        let month = groups.entry(key).or_default();
        let kind = days.get_item(&day)?.and_then(|v| v.extract::<u8>().ok());
        if kind == Some(1) {
            off.push(day.str()?.to_string());
            month.off += 1;
        } else {
            month.work += 1;
            work += 1;
            if kind == Some(2) {
                short.push(day.str()?.to_string());
                month.short += 1;
            }
        }
    }
    let months = PyList::empty(py);
    for (key, t) in groups {
        months.append(obj!(py,
            "month" => key,
            "work" => t.work,
            "off" => t.off,
            "short" => t.short,
            "hours" => hours(weekly, t.work, t.short),
        ))?;
    }
    Ok(obj!(py,
        "source" => source,
        "working_days" => work,
        "hours" => hours(weekly, work, short.len() as u32),
        "months" => months,
        "short_days" => short,
        "days_off" => off,
    ))
}

#[cfg(test)]
mod tests {
    #[test]
    fn leap_centuries() {
        assert_eq!(super::month_length(2000, 2).unwrap(), 29);
        assert_eq!(super::month_length(2100, 2).unwrap(), 28);
        assert_eq!(super::hours(36, 7, 2), 48.4);
    }
}
