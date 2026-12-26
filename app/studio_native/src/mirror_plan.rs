//! Ревизии и итоги сверки пары, проверка блоков моста, объединение исключений.
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet, PyString};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Set<'py> = Bound<'py, PySet>;

#[pyfunction]
pub fn mirror_revised<'py>(
    current: Option<&Dict<'py>>,
    revisions: Option<&Dict<'py>>,
    known: &Dict<'py>,
) -> PyResult<Set<'py>> {
    let revised = PySet::empty(known.py())?;
    if let (Some(current), Some(revisions)) = (current, revisions) {
        for (path, entry) in current {
            if !entry.get_item(0)?.eq("file")? {
                continue;
            }
            if let Some(stamp) = revisions.get_item(&path)? {
                if stamp.eq(known.get_item(&path)?)? {
                    continue;
                }
            }
            revised.add(path)?;
        }
    }
    Ok(revised)
}

#[pyfunction]
pub fn mirror_bytes(updates: &Dict<'_>) -> PyResult<u128> {
    // У каждого файла размер до i64::MAX. Сумма по манифесту может быть больше.
    let mut total = 0;
    for (_, entry) in updates {
        total += u128::from(entry.get_item(2)?.extract::<u64>()?);
    }
    Ok(total)
}

#[pyfunction]
pub fn mirror_result<'py>(
    token: &Value<'py>,
    current: &Value<'py>,
    project: &Value<'py>,
    plan: (Dict<'py>, List<'py>, List<'py>, usize, usize),
    reasons: &Dict<'py>,
) -> PyResult<Dict<'py>> {
    let (updates, remove, changes, conflicts, skipped) = plan;
    Ok(
        obj!(token.py(), "plan" => token, "exists" => !current.is_none(), "project" => project,
        "changes" => changes, "conflicts" => conflicts, "skipped" => skipped, "deletions" => remove.len(),
        "bytes" => mirror_bytes(&updates)?, "reasons" => reasons),
    )
}

#[pyfunction]
pub fn mirror_chunk_bytes(reads: &List<'_>, chunks: &Value<'_>) -> PyResult<usize> {
    let invalid = || PyValueError::new_err("chunk");
    let chunks = chunks.cast::<PyList>().map_err(|_| invalid())?;
    if chunks.len() != reads.len() {
        return Err(invalid());
    }
    let mut total = 0;
    for (read, chunk) in reads.iter().zip(chunks.iter()) {
        let chunk = chunk.cast::<PyList>().map_err(|_| invalid())?;
        let size = read.get_item(2)?.extract::<usize>()?;
        if chunk.len() != 3
            || !chunk.get_item(0)?.eq(read.get_item(0)?)?
            || !chunk.get_item(1)?.eq(read.get_item(1)?)?
            || chunk
                .get_item(2)?
                .cast::<PyString>()
                .map_err(|_| invalid())?
                .len()?
                != size.div_ceil(3) * 4
        {
            return Err(invalid());
        }
        total += size;
    }
    Ok(total)
}

#[pyfunction]
pub fn mirror_confirmed<'py>(
    changes: &List<'py>,
    updates: &Dict<'py>,
    remove: &List<'py>,
    state_y: &Dict<'py>,
    revisions: Option<&Dict<'py>>,
    reported: &Value<'py>,
) -> PyResult<(Set<'py>, Dict<'py>)> {
    let py = changes.py();
    let pending = PySet::empty(py)?;
    for row in changes {
        pending.add(row.get_item(0)?)?;
    }
    let confirmed = PyDict::new(py);
    if let Some(revisions) = revisions {
        // До применения плана можно подтвердить лишь неизменённые пути.
        for (path, stamp) in revisions {
            if state_y.contains(&path)? && !pending.contains(&path)? {
                confirmed.set_item(path, stamp)?;
            }
        }
        if let Ok(reported) = reported.cast::<PyDict>() {
            for (path, stamp) in reported {
                if let Some(entry) = updates.get_item(&path)? {
                    if entry.get_item(0)?.eq("file")?
                        && stamp.extract::<&str>().is_ok_and(|s| {
                            s.len() == 32
                                && s.bytes()
                                    .all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c))
                        })
                    {
                        confirmed.set_item(path, stamp)?;
                    }
                }
            }
        }
    }
    for (path, _) in updates {
        pending.discard(path)?;
    }
    for path in remove {
        pending.discard(path)?;
    }
    Ok((pending, confirmed))
}

#[pyfunction]
pub fn mirror_union<'py>(left: &List<'py>, right: &List<'py>, limit: usize) -> PyResult<List<'py>> {
    let merged = PyDict::new(left.py());
    for path in left.iter().chain(right.iter()) {
        merged.set_item(path, left.py().None())?;
        if merged.len() > limit {
            return Err(PyValueError::new_err("limit"));
        }
    }
    Ok(merged.keys())
}
