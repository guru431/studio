//! Выборочное чтение protobuf Antigravity. Из траектории возвращаем только
//! подтверждённые связи, счётчики и видимую часть сообщений.
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict};
use std::collections::HashMap;

#[derive(Clone, Copy, Debug, PartialEq)]
enum Field<'a> {
    Int(u64),
    Bytes(&'a [u8]),
    Fixed,
}

impl<'a> Field<'a> {
    fn bytes(self) -> &'a [u8] {
        match self {
            Self::Bytes(value) => value,
            _ => &[],
        }
    }
}

fn corrupt() -> PyErr {
    PyValueError::new_err("Неверная запись Antigravity")
}

fn varint(data: &mut &[u8]) -> PyResult<u64> {
    let mut out = 0;
    for shift in (0..70).step_by(7) {
        let (&byte, rest) = data.split_first().ok_or_else(corrupt)?;
        *data = rest;
        if shift == 63 && byte > 1 {
            return Err(corrupt());
        }
        out |= u64::from(byte & 127) << shift;
        if byte < 128 {
            return Ok(out);
        }
    }
    Err(corrupt())
}

fn next_field<'a>(data: &mut &'a [u8]) -> PyResult<Option<(u64, Field<'a>)>> {
    if data.is_empty() {
        return Ok(None);
    }
    let tag = varint(data)?;
    if tag < 8 {
        return Err(corrupt());
    }
    let value = match tag & 7 {
        0 => Field::Int(varint(data)?),
        2 => {
            let size = usize::try_from(varint(data)?).map_err(|_| corrupt())?;
            let (field, rest) = data.split_at_checked(size).ok_or_else(corrupt)?;
            *data = rest;
            Field::Bytes(field)
        }
        kind @ (1 | 5) => {
            *data = data
                .get(if kind == 1 { 8 } else { 4 }..)
                .ok_or_else(corrupt)?;
            Field::Fixed
        }
        _ => return Err(corrupt()),
    };
    Ok(Some((tag >> 3, value)))
}

fn at<'a>(mut data: &'a [u8], path: &[u64]) -> PyResult<&'a [u8]> {
    for number in path {
        loop {
            let Some((field, value)) = next_field(&mut data)? else {
                return Ok(&[]);
            };
            if field == *number {
                data = value.bytes();
                break;
            }
        }
    }
    Ok(data)
}

fn timestamp(record: &[u8], field: u64) -> Option<f64> {
    let mut data = at(record, &[field]).ok()?;
    let (mut seconds, mut nanos) = (Field::Fixed, Field::Int(0));
    while let Some((tag, value)) = next_field(&mut data).ok()? {
        match tag {
            1 => seconds = value,
            2 => nanos = value,
            _ => {}
        }
    }
    match (seconds, nanos) {
        (Field::Int(s @ 1..=253_402_300_799), Field::Int(n @ 0..=999_999_999)) => {
            Some(s as f64 + n as f64 / 1e9)
        }
        _ => None,
    }
}

#[pyfunction]
fn workflow_summary(record: &Bound<'_, PyAny>) -> (Option<f64>, Option<f64>) {
    let data = blob(record);
    (timestamp(data, 7), timestamp(data, 3))
}

fn blob<'a>(value: &'a Bound<'_, PyAny>) -> &'a [u8] {
    value.cast::<PyBytes>().map_or(&[], |b| b.as_bytes())
}

#[pyfunction]
fn workflow_children<'py>(
    rows: &Bound<'py, PyAny>,
    parent: &str,
    pattern: &Bound<'py, PyAny>,
    limit: usize,
) -> PyResult<Bound<'py, PyDict>> {
    let children = PyDict::new(rows.py());
    for row in rows.try_iter()? {
        let payload = row?.get_item(0)?;
        let data = blob(&payload);
        if !matches!(at(data, &[5, 4, 2]), Ok(b"run_workflow")) {
            continue;
        }
        let Ok(mut entries) = at(data, &[140, 2, 3]) else {
            continue;
        };
        while let Ok(Some((field, value))) = next_field(&mut entries) {
            if field != 10 {
                continue;
            }
            let Ok(agent) = at(value.bytes(), &[4]) else {
                break;
            };
            let Ok(child) = at(agent, &[1]) else { break };
            let Ok(child) = std::str::from_utf8(child) else {
                continue;
            };
            if child != parent && pattern.call_method1("fullmatch", (child,))?.is_truthy()? {
                let Ok(title) = at(agent, &[2]) else { break };
                if !children.contains(child)? {
                    children.set_item(child, String::from_utf8_lossy(title))?;
                    if children.len() == limit {
                        return Ok(children);
                    }
                }
            }
        }
    }
    Ok(children)
}

#[pyfunction]
fn workflow_caller(record: &Bound<'_, PyAny>, parent: &str) -> PyResult<Option<String>> {
    let data = blob(record);
    let caller = at(data, &[12, 1])?;
    if at(data, &[6])? == parent.as_bytes()
        && at(caller, &[1])? == parent.as_bytes()
        && at(caller, &[3, 2])? == b"run_workflow"
    {
        return Ok(Some(
            String::from_utf8_lossy(at(caller, &[4])?).into_owned(),
        ));
    }
    Ok(None)
}

#[derive(Hash, Eq, PartialEq)]
enum Key {
    Id(Vec<u8>),
    Number(u64),
}

impl Key {
    fn read(value: Field<'_>) -> Option<Self> {
        match value {
            Field::Int(n) if n != 0 => Some(Self::Number(n)),
            Field::Bytes(s) if !s.is_empty() => Some(Self::Id(s.to_vec())),
            _ => None,
        }
    }
}

type Steps<'py> = (Option<f64>, Option<f64>, Option<Bound<'py, PyDict>>);

// У одного ответа может быть несколько снимков, учитываем самый полный.
// Суммируем как u128, чтобы даже u64::MAX в недоверенном BLOB не исказил счётчик.
#[pyfunction]
fn workflow_steps<'py>(
    rows: &Bound<'py, PyAny>,
    limit: usize,
    mut budget: usize,
) -> PyResult<Steps<'py>> {
    let mut responses = HashMap::<Key, [u128; 4]>::new();
    let (mut first, mut last) = (None, None);
    for (index, row) in rows.try_iter()?.enumerate() {
        let record = row?.get_item(0)?;
        let Ok(bytes) = record.cast::<PyBytes>() else {
            return Ok((first, None, None));
        };
        let data = bytes.as_bytes();
        if index == limit || data.len() > budget {
            return Ok((first, None, None));
        }
        budget -= data.len();
        if index == 0 {
            first = timestamp(data, 1);
        }
        let mut usage = at(data, &[9])?;
        let mut counters = [None; 4];
        let (mut message, mut response) = (Field::Fixed, Field::Fixed);
        while let Some((tag, value)) = next_field(&mut usage)? {
            match tag {
                2..=5 => counters[tag as usize - 2] = Some(value),
                7 => message = value,
                11 => response = value,
                _ => {}
            }
        }
        if counters.iter().any(Option::is_some) {
            let mut values = [0; 4];
            for (counter, value) in counters.into_iter().zip(&mut values) {
                match counter {
                    Some(Field::Int(n)) => *value = u128::from(n),
                    None => (),
                    _ => return Ok((first, None, None)),
                }
            }
            let key = Key::read(response)
                .or_else(|| Key::read(message))
                .unwrap_or(Key::Number(index as u64));
            let previous = responses.entry(key).or_default();
            if values.iter().sum::<u128>() >= previous.iter().sum() {
                *previous = values;
            }
        }
        last = Some(record);
    }
    let end = last.as_ref().and_then(|r| timestamp(blob(r), 8));
    let mut counts = [0u128; 4];
    for values in responses.values() {
        for (sum, value) in counts.iter_mut().zip(values) {
            *sum += value;
        }
    }
    let total = counts.iter().sum::<u128>();
    if responses.is_empty() || total >= 1 << 53 {
        return Ok((first, end, None));
    }
    let spent = PyDict::new(rows.py());
    for (key, value) in ["input", "output", "cache_write", "cached"]
        .into_iter()
        .zip(counts)
    {
        spent.set_item(key, value)?;
    }
    spent.set_item("total", total)?;
    Ok((first, end, Some(spent)))
}

#[pyfunction]
fn workflow_message<'py>(
    kind: &Bound<'py, PyAny>,
    payload: &Bound<'py, PyAny>,
) -> PyResult<Option<Bound<'py, PyAny>>> {
    let data = blob(payload);
    let path: &[u64] = if kind.eq(14)? {
        &[19, 2]
    } else if kind.eq(15)? {
        &[20, 3]
    } else if at(data, &[5, 4, 2])? == b"finish" {
        let result = String::from_utf8_lossy(at(data, &[5, 4, 3])?);
        let value = kind.py().import("json")?.call_method1("loads", (result,))?;
        return match value.cast::<PyDict>() {
            Ok(dict) => dict.get_item("result"),
            Err(_) => Ok(None),
        };
    } else {
        return Ok(None);
    };
    let text = String::from_utf8_lossy(at(data, path)?);
    Ok(Some(text.into_pyobject(kind.py())?.into_any()))
}

pub(super) fn register(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(workflow_summary, module)?)?;
    module.add_function(wrap_pyfunction!(workflow_children, module)?)?;
    module.add_function(wrap_pyfunction!(workflow_caller, module)?)?;
    module.add_function(wrap_pyfunction!(workflow_steps, module)?)?;
    module.add_function(wrap_pyfunction!(workflow_message, module)?)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn protobuf_only_reads_requested_subtrees() {
        // Пропуск fixed32, затем вложенное поле, затем посторонняя запись.
        let record = [13, 1, 2, 3, 4, 18, 3, 8, 150, 1, 24, 1];
        assert_eq!(timestamp(&record, 2), Some(150.0));
        assert_eq!(timestamp(&record, 1), None);
        assert_eq!(at(&record, &[2]).unwrap(), &[8, 150, 1]);
    }
}
