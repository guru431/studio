//! Пределы аудиофрагментов, план смены образцов и контейнер PCM без посторонних полей.
use crate::{schema::at, text::trim};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyFloat, PyList, PySet};
type Value<'py> = Bound<'py, PyAny>;

#[pyfunction]
pub fn sample_range(fields: &Value<'_>, minimum: f64, maximum: f64) -> PyResult<(f64, f64)> {
    let number = |key: &str, default: f64| {
        at(fields, &[key])
            .filter(|v| v.is_truthy().unwrap_or(false))
            .map_or(default, |v| {
                fields
                    .py()
                    .get_type::<PyFloat>()
                    .call1((v,))
                    .and_then(|f| f.extract::<f64>())
                    .unwrap_or(f64::NAN)
            })
    };
    let start = number("start", 0.);
    let length = if at(fields, &["end"]).is_some_and(|v| !v.is_none() && !v.eq("").unwrap_or(false))
    {
        number("end", 0.) - start
    } else {
        maximum
    };
    if start.is_finite() && start >= 0. && (minimum..=maximum).contains(&length) {
        Ok((start, length))
    } else {
        Err(PyValueError::new_err("range"))
    }
}

#[pyfunction]
pub fn sample_text(text: &str, limit: usize) -> PyResult<&str> {
    let s = trim(text);
    if s.is_empty() || s.chars().count() > limit {
        return Err(PyValueError::new_err((
            "text",
            format!("текст образца — от 1 до {limit} знаков: что именно сказано в записи"),
        )));
    }
    Ok(s)
}

#[pyfunction]
pub fn sample_plan<'py>(
    samples: &Value<'py>,
    old: &Bound<'py, PyDict>,
    first: &Value<'py>,
    load: &Value<'py>,
    new_id: &Value<'py>,
    now: &Value<'py>,
    limit: usize,
) -> PyResult<Bound<'py, PyList>> {
    let py = samples.py();
    let result = PyList::empty(py);
    let ids = PySet::empty(py)?;
    let mids = PySet::empty(py)?;
    let invalid = |message: &'static str| PyValueError::new_err(("samples", message));
    for (pos, sample) in samples.try_iter()?.enumerate() {
        let sample = sample?;
        let id = sample.getattr("id")?;
        let previous = old.get_item(&id)?;
        if !id.is_none() && (previous.is_none() || ids.contains(&id)?) {
            return Err(invalid("неверный список образцов голоса"));
        }
        let id = if id.is_truthy()? {
            id
        } else if pos == 0 && first.is_truthy()? {
            first.clone()
        } else {
            new_id.call0()?
        };
        let upload = sample.getattr("upload")?;
        let (mid, duration) = if upload.is_truthy()? {
            let draft = load.call1((upload,))?;
            if !draft.is_truthy()? || mids.contains(draft.get_item(0)?)? {
                return Err(invalid(
                    "подготовленный образец недоступен — загрузите запись ещё раз",
                ));
            }
            (draft.get_item(0)?, draft.get_item(1)?)
        } else if let Some(row) = &previous {
            (row.get_item("media_id")?, row.get_item("duration")?)
        } else {
            return Err(invalid("нужна запись образца: файл или с микрофона"));
        };
        ids.add(&id)?;
        mids.add(&mid)?;
        let text = sample.getattr("text")?;
        let text = sample_text(text.extract()?, limit)?;
        let created = match previous {
            Some(row) => row.get_item("created")?,
            None => now.call0()?,
        };
        result.append((id, text, mid, duration, created))?;
    }
    Ok(result)
}

pub(super) fn pcm_header(
    rate: u32,
    frames: u64,
    width: u16,
    channels: u16,
    sample: bool,
) -> PyResult<([u8; 44], usize)> {
    if !(8000..=96000).contains(&rate)
        || !(1..=2).contains(&channels)
        || !(1..=4).contains(&width)
        || frames == 0
        || frames > u64::from(rate) * if sample { 15 } else { 300 }
        || sample && frames * 2 < u64::from(rate)
    {
        return Err(PyValueError::new_err(()));
    }
    let block = width * channels;
    let size = frames as u32 * u32::from(block);
    let mut out = [0u8; 44];
    out[..4].copy_from_slice(b"RIFF");
    out[4..8].copy_from_slice(&(36 + size).to_le_bytes());
    out[8..16].copy_from_slice(b"WAVEfmt ");
    out[16..20].copy_from_slice(&16u32.to_le_bytes());
    out[20..22].copy_from_slice(&1u16.to_le_bytes());
    out[22..24].copy_from_slice(&channels.to_le_bytes());
    out[24..28].copy_from_slice(&rate.to_le_bytes());
    out[28..32].copy_from_slice(&(rate * u32::from(block)).to_le_bytes());
    out[32..34].copy_from_slice(&block.to_le_bytes());
    out[34..36].copy_from_slice(&(width * 8).to_le_bytes());
    out[36..40].copy_from_slice(b"data");
    out[40..44].copy_from_slice(&size.to_le_bytes());
    Ok((out, size as usize))
}

#[pyfunction]
pub fn clean_wav<'py>(
    rate: u32,
    frames: u64,
    width: u16,
    channels: u16,
    sample: bool,
    read: &Value<'py>,
) -> PyResult<Bound<'py, PyBytes>> {
    let (out, size) = pcm_header(rate, frames, width, channels, sample)?;
    let raw = read.call1((frames,))?.cast_into::<PyBytes>()?;
    if raw.as_bytes().len() != size {
        return Err(PyValueError::new_err(()));
    }
    Ok(PyBytes::new(read.py(), &out)
        .add(raw)?
        .cast_into::<PyBytes>()?)
}
