//! Совместимость режимов задания после типизации формы.
use crate::media::cut_ranges;
use crate::text::{decimal, word};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use std::collections::HashSet;

#[pyfunction]
pub fn check_style(value: &str) -> PyResult<()> {
    let valid = |field: &str| {
        field.split_once('=').is_some_and(|(k, v)| {
            !k.is_empty()
                && k.bytes().all(|c| c.is_ascii_alphabetic())
                && !v.is_empty()
                && v.chars().all(|c| word(c) || " &.+-".contains(c))
        })
    };
    if !value.is_empty() && !value.split(',').all(valid) {
        return Err(PyValueError::new_err("ASS style"));
    }
    Ok(())
}

#[pyfunction]
pub fn check_modes(edit: &Bound<'_, PyAny>) -> PyResult<()> {
    let op = edit.getattr("operation")?;
    let positions = edit.getattr("library_positions")?;
    if positions.is_truthy()? {
        let order = positions
            .extract::<Vec<usize>>()
            .map_err(|_| PyValueError::new_err("library order"))?;
        if !op.eq("join")?
            || order.iter().any(|&v| v >= 50)
            || order.iter().collect::<HashSet<_>>().len() != order.len()
        {
            return Err(PyValueError::new_err("library order"));
        }
    }
    if op.eq("cut")? {
        cut_ranges(edit.getattr("ranges")?.extract()?)?;
    }
    let mut selected = false;
    for key in [
        "audio_only",
        "create_frame",
        "extract_audio_copy",
        "copy_codecs",
    ] {
        if edit.getattr(key)?.is_truthy()? {
            if selected {
                return Err(PyValueError::new_err("edit mode"));
            }
            selected = true;
        }
    }
    if let Some(length) = edit.getattr("length")?.extract::<Option<&str>>()? {
        if length.split('-').all(|v| decimal(v) == Some(0)) {
            return Err(PyValueError::new_err("duration"));
        }
    }
    if let Some(size) = edit.getattr("resolution")?.extract::<Option<&str>>()? {
        if size.split('x').any(|v| decimal(v).is_none_or(|n| n > 8192)) {
            return Err(PyValueError::new_err("resolution"));
        }
    }
    Ok(())
}

#[pyfunction]
pub fn check_kind(job: &Bound<'_, PyAny>) -> PyResult<()> {
    let edit = job.getattr("edit")?;
    let count = job.getattr("sources")?.len()?;
    let kind = job.getattr("kind")?;
    if job.getattr("library_audio")?.is_truthy()?
        && (count != 1
            || edit.is_none()
            || !matches!(
                edit.getattr("operation")?.extract::<&str>(),
                Ok("mix" | "add" | "replace" | "mux_subs" | "burn_subs")
            ))
    {
        return Err(PyValueError::new_err(
            "library audio requires a local video",
        ));
    }
    if !edit.is_none() {
        let positions = edit.getattr("library_positions")?.len()?;
        if positions != 0 && count != positions {
            return Err(PyValueError::new_err("library order"));
        }
    }
    if count != 0 && !kind.eq("edit")? {
        return Err(PyValueError::new_err("sources"));
    }
    if kind.eq("download")? == job.getattr("download")?.is_none()
        || kind.eq("edit")? == edit.is_none()
    {
        return Err(PyValueError::new_err("job kind"));
    }
    Ok(())
}
