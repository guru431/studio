//! Строгий CSV/TSV, выбор разделителя и прямоугольная таблица из массива JSON.
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyFloat, PyList};
use std::borrow::Cow;
use std::collections::HashSet;

pub(super) type Rows<'a> = Vec<Vec<Cow<'a, str>>>;
const CHOICES: [char; 4] = ['\t', ';', '|', ','];
const WIDTH: &str = "проверьте число столбцов в каждой строке";
const DELIMITER: &str = "проверьте разделитель и число столбцов в каждой строке";

enum Error {
    Csv(String),
    Table(&'static str),
}
#[derive(PartialEq)]
enum State {
    Start,
    Bare,
    Quoted,
    Closed,
}

fn parse(s: &str, separator: char, limit: usize) -> Result<Rows<'_>, Error> {
    let mut rows = vec![];
    parse_rows(s, separator, limit, false, &mut rows)?;
    Ok(rows)
}

fn parse_rows<'a>(
    s: &'a str,
    separator: char,
    limit: usize,
    universal: bool,
    rows: &mut Rows<'a>,
) -> Result<(), Error> {
    // В обычном экспорте без кавычек храним срезы исходного текста до выдачи результата.
    if memchr::memchr2(b'"', b'\r', s.as_bytes()).is_none() {
        for line in s.split('\n').filter(|s| !s.is_empty()) {
            let mut cells = Vec::new();
            for value in line.split(separator) {
                if value.len() > limit && value.chars().count() > limit {
                    return Err(Error::Csv(format!(
                        "field larger than field limit ({limit})"
                    )));
                }
                cells.push(Cow::Borrowed(value));
            }
            rows.push(cells);
        }
        return Ok(());
    }
    let mut row = vec![];
    let mut field = String::new();
    let mut len = 0;
    let mut state = State::Start;
    let mut chars = s.chars().peekable();
    while let Some(c) = chars.next() {
        if state == State::Quoted {
            if c == '"' {
                state = State::Closed;
                continue;
            }
        } else if c == separator {
            row.push(Cow::Owned(std::mem::take(&mut field)));
            len = 0;
            state = State::Start;
            continue;
        } else if matches!(c, '\r' | '\n') {
            if c == '\r' && universal {
                chars.next_if_eq(&'\n');
            } else if c == '\r' {
                while chars.next_if_eq(&'\r').is_some() {}
                if chars.next_if_eq(&'\n').is_none() && chars.peek().is_some() {
                    return Err(Error::Csv("new-line character seen in unquoted field - do you need to open the file with newline=''?".into()));
                }
            }
            if state != State::Start || !row.is_empty() {
                row.push(Cow::Owned(std::mem::take(&mut field)));
                rows.push(std::mem::take(&mut row));
            }
            len = 0;
            state = State::Start;
            continue;
        } else if state == State::Start && c == '"' {
            state = State::Quoted;
            continue;
        } else if state == State::Closed {
            if c != '"' {
                return Err(Error::Csv(format!("'{separator}' expected after '\"'")));
            }
            state = State::Quoted;
        } else {
            state = State::Bare;
        }
        if len >= limit {
            return Err(Error::Csv(format!(
                "field larger than field limit ({limit})"
            )));
        }
        field.push(c);
        len += 1;
    }
    if state == State::Quoted {
        return Err(Error::Csv("unexpected end of data".into()));
    }
    if state != State::Start || !row.is_empty() {
        row.push(Cow::Owned(field));
        rows.push(row);
    }
    Ok(())
}

// В чате StringIO(newline="") воспринимает одиночный CR как разделитель строк,
// а пустая первая строка остаётся заголовком. Пустые строки данных пропускаются.
// Ошибка CSV в конце не должна скрывать неверную сумму или ширину более ранней строки.
pub(super) fn chat_rows<'a>(
    py: Python<'_>,
    text: &'a str,
    separator: char,
    limit: usize,
) -> PyResult<(Rows<'a>, Option<PyErr>)> {
    let mut rows = vec![];
    if text.starts_with(['\n', '\r']) {
        rows.push(Vec::new());
    }
    let error = match py.detach(|| parse_rows(text, separator, limit, true, &mut rows)) {
        Ok(()) => None,
        Err(Error::Csv(reason)) => Some(PyErr::from_value(
            py.import("csv")?.getattr("Error")?.call1((reason,))?,
        )),
        Err(Error::Table(reason)) => return Err(PyValueError::new_err(reason)),
    };
    if rows.is_empty() {
        if let Some(error) = error {
            return Err(error);
        }
    }
    Ok((rows, error))
}

fn rectangular(rows: &Rows) -> bool {
    rows.first()
        .is_some_and(|first| rows.iter().all(|r| r.len() == first.len()))
}

fn select<'a>(s: &'a str, delimiter: &str, limit: usize) -> Result<Rows<'a>, Error> {
    if let Some(sep) = CHOICES
        .iter()
        .find(|&&c| delimiter.starts_with(c) && delimiter.len() == 1)
    {
        let rows = parse(s, *sep, limit)?;
        return if rectangular(&rows) {
            Ok(rows)
        } else {
            Err(Error::Table(WIDTH))
        };
    }
    let mut selected = None;
    for sep in CHOICES {
        if !s.contains(sep) {
            continue;
        }
        let Ok(rows) = parse(s, sep, limit) else {
            continue;
        };
        if rectangular(&rows) && rows[0].len() > 1 {
            if selected.is_some() {
                return Err(Error::Table("укажите разделитель столбцов"));
            }
            selected = Some(rows);
        }
    }
    if let Some(rows) = selected {
        return Ok(rows);
    }
    if s.contains(CHOICES) {
        return Err(Error::Table(DELIMITER));
    }
    let rows = parse(s, '\t', limit)?;
    if rows.is_empty() {
        return Err(Error::Table(WIDTH));
    }
    Ok(rows)
}

#[pyfunction]
pub fn text_rows<'a>(
    py: Python<'_>,
    text: &'a str,
    delimiter: &str,
    limit: usize,
) -> PyResult<Rows<'a>> {
    match py.detach(|| select(text, delimiter, limit)) {
        Ok(rows) => Ok(rows),
        Err(Error::Table(reason)) => Err(PyValueError::new_err(reason)),
        Err(Error::Csv(reason)) => Err(PyErr::from_value(
            py.import("csv")?.getattr("Error")?.call1((reason,))?,
        )),
    }
}

#[pyfunction]
pub fn object_rows<'py>(
    py: Python<'py>,
    data: &Bound<'py, PyAny>,
    limit: usize,
) -> PyResult<Bound<'py, PyList>> {
    let invalid = || PyValueError::new_err("нужен непустой массив объектов JSON");
    let list = data.cast::<PyList>().map_err(|_| invalid())?;
    if list.is_empty() || list.iter().any(|v| !v.is_instance_of::<PyDict>()) {
        return Err(invalid());
    }
    let mut keys = vec![];
    let mut seen = HashSet::new();
    for row in list.iter() {
        for (key, value) in row.cast::<PyDict>()?.iter() {
            if value.is_instance_of::<PyList>()
                || value.is_instance_of::<PyDict>()
                || value.is_instance_of::<PyFloat>() && !value.extract::<f64>()?.is_finite()
            {
                return Err(PyValueError::new_err("проверьте массив JSON"));
            }
            if seen.insert(key.extract::<String>()?) {
                keys.push(key);
            }
        }
    }
    if keys.is_empty() || keys.len() > limit / (list.len() + 1) {
        return Err(PyValueError::new_err("проверьте размер таблицы"));
    }
    let out = PyList::empty(py);
    out.append(PyList::new(py, &keys)?)?;
    for row in list.iter() {
        let cells = PyList::empty(py);
        let row = row.cast::<PyDict>()?;
        for key in &keys {
            cells.append(row.get_item(key)?)?;
        }
        out.append(cells)?;
    }
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn quoted_newline_and_double_quote() {
        let Ok(rows) = select("a;b\r\n\"x\r\ny\";\"a\"\"b\"\r\n", "", 100) else {
            panic!()
        };
        assert_eq!(rows, [["a", "b"], ["x\r\ny", "a\"b"]]);
        assert!(matches!(
            select("a,b;c\n1,2;3", "", 100),
            Err(Error::Table(_))
        ));
    }
}
