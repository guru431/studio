//! Поток утилит, план повторов и публикация результатов медиаворкера.
use crate::inputs::download_records;
use crate::media_completion::finished_outputs;
use crate::media_control::download_failure;
use crate::worker::{for_each_line, split_lines};
use crate::worker_launch::worker_process_line;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyFloat};
use pyo3::types::{PyDict, PyList};
type Value<'py> = Bound<'py, PyAny>;
type List<'py> = Bound<'py, PyList>;
type Dict<'py> = Bound<'py, PyDict>;

#[pyclass]
pub(super) struct WorkerPipe {
    tail: Vec<u8>,
}

#[pymethods]
impl WorkerPipe {
    #[new]
    pub(super) fn new() -> Self {
        Self { tail: Vec::new() }
    }

    fn push<'py>(&mut self, py: Python<'py>, data: &[u8]) -> PyResult<List<'py>> {
        self.tail.extend_from_slice(data);
        let (lines, start) = split_lines(py, &self.tail)?;
        self.tail.drain(..start);
        Ok(lines)
    }

    fn finish<'py>(&mut self, py: Python<'py>) -> Bound<'py, PyBytes> {
        let out = PyBytes::new(py, &self.tail);
        self.tail.clear();
        out
    }

    // В основном цикле байты строки не превращаются в Python bytes и список строк.
    // Пустой блок означает EOF, в том числе для последней строки без перевода строки.
    pub(super) fn consume(
        &mut self,
        block: &[u8],
        job: &Value<'_>,
        stream: &Value<'_>,
        position: (usize, usize),
        space: &Value<'_>,
        now: &Value<'_>,
    ) -> PyResult<()> {
        let process = |line: &[u8]| {
            worker_process_line(job, line, stream, position.0, position.1, space, now)
        };
        if block.is_empty() {
            if !self.tail.is_empty() {
                process(&self.tail)?;
                self.tail.clear();
            }
        } else {
            self.tail.extend_from_slice(block);
            let offset = for_each_line(&self.tail, process)?;
            self.tail.drain(..offset);
        }
        Ok(())
    }
}

#[pyclass]
pub(super) struct WorkerSchedule {
    start: f64,
    lifetime: f64,
    next: f64,
}

#[pymethods]
impl WorkerSchedule {
    #[new]
    pub(super) fn new(start: f64, lifetime: f64) -> Self {
        Self {
            start,
            lifetime,
            next: 0.,
        }
    }

    pub(super) fn poll(&mut self, now: f64, cancelled: bool) -> (&'static str, bool) {
        if cancelled {
            return ("cancelled", false);
        }
        if now - self.start >= self.lifetime {
            return ("timeout", false);
        }
        let inspect = now >= self.next;
        if inspect {
            self.next = now + 1.;
        }
        ("", inspect)
    }
}

#[pyfunction]
fn worker_download_records<'py>(
    completed: &Value<'py>,
    entries: &Value<'py>,
    exists: &Value<'py>,
) -> PyResult<Dict<'py>> {
    downloaded_assets(completed, entries, |asset| {
        exists.call1((asset,))?.is_truthy()
    })
}

pub(super) fn downloaded_assets<'py>(
    completed: &Value<'py>,
    entries: &Value<'py>,
    exists: impl Fn(&Value<'py>) -> PyResult<bool>,
) -> PyResult<Dict<'py>> {
    let rows = PyList::empty(entries.py());
    for row in completed.try_iter()? {
        let row = row?;
        if row.len()? != 3 {
            return Err(pyo3::exceptions::PyValueError::new_err("download record"));
        }
        let asset = row.get_item(2)?;
        if entries.contains(&asset)? && exists(&asset)? {
            rows.append((row.get_item(0)?, row.get_item(1)?))?;
        }
    }
    download_records(&rows)
}

#[pyfunction]
pub(super) fn worker_retry<'py>(
    job: &Value<'py>,
    action: &str,
    env: &Dict<'py>,
    extra: &Dict<'py>,
    binary: &Value<'py>,
    updated: &Value<'py>,
    cookie_file: &Value<'py>,
) -> PyResult<(bool, Value<'py>)> {
    match action {
        "refresh" => {
            if updated.eq(binary)? {
                return Ok((false, binary.clone()));
            }
            job.setattr("download_error", "")?;
            extra.set_item("STUDIO_VERIFIED_YTDLP", updated)?;
            env.set_item("STUDIO_VERIFIED_YTDLP", updated)?;
            return Ok((true, updated.clone()));
        }
        "cookies" => env.set_item("STUDIO_YOUTUBE_LOGIN", cookie_file)?,
        _ => job.getattr("status")?.set_item("route", action)?,
    }
    Ok((true, binary.clone()))
}

#[pyfunction]
pub(super) fn worker_progress(
    status: &Dict<'_>,
    failed: bool,
    code: &Value<'_>,
    reason: &str,
    kind: &str,
    index: usize,
    count: usize,
) -> PyResult<(bool, bool)> {
    let failed = failed || !code.eq(0)?;
    if !reason.is_empty() || (failed && kind == "edit") {
        return Ok((failed, false));
    }
    let progress = PyFloat::new(status.py(), (index as f64 + 1.) * 100. / count as f64);
    status.set_item("progress", progress.call_method1("__round__", (1,))?)?;
    Ok((failed, true))
}

#[pyfunction]
pub(super) fn worker_publication<'py>(
    job: &Value<'py>,
    data: &Dict<'py>,
    outputs: &Value<'py>,
    failed: bool,
    reason: &str,
    archives: &Dict<'py>,
) -> PyResult<(List<'py>, Dict<'py>, String, bool)> {
    let finished = job
        .getattr("tracker")?
        .getattr("finished")?
        .cast_into::<PyDict>()?;
    let (files, downloads) = finished_outputs(outputs, &finished, !reason.is_empty() || failed)?;
    let reason = if files.is_empty()
        && data.as_any().get_item("kind")?.eq("download")?
        && reason.is_empty()
        && (failed || archives.is_empty())
    {
        download_failure(
            job.getattr("youtube_login")?.is_truthy()?,
            job.getattr("download_error")?.extract()?,
            job.getattr("status")?.cast::<PyDict>()?,
        )?
    } else {
        reason.to_owned()
    };
    let publish = !files.is_empty()
        && !crate::schema::at(data, &["edit", "dry_run"])
            .is_some_and(|v| v.is_truthy().unwrap_or(false));
    Ok((files, downloads, reason, publish))
}

#[pyfunction]
pub(super) fn worker_cleanup_paths<'py>(
    path: &Value<'py>,
    data: &Value<'py>,
    restart: bool,
) -> PyResult<(List<'py>, List<'py>)> {
    let names = PyList::empty(path.py());
    for name in ["cookies.txt", "config.ini", "yt-dlp", ".ffmpeg-command"] {
        names.append(path.call_method1("joinpath", (name,))?)?;
    }
    let folders = PyList::empty(path.py());
    for (base, dir) in [(data, "inputs"), (path, "run"), (data, "home")] {
        folders.append(base.call_method1("joinpath", (dir,))?)?;
    }
    if restart {
        folders.append(data.call_method1("joinpath", ("output",))?)?;
    } else {
        names.append(path.call_method1("joinpath", (".merge-progress",))?)?;
    }
    Ok((names, folders))
}

#[pyfunction]
pub(super) fn worker_candidate<'py>(items: &Value<'py>) -> PyResult<Option<Value<'py>>> {
    let mut choice = None;
    let mut earliest = 0.;
    for item in items.try_iter()? {
        let (path, mtime): (Value, f64) = item?.extract()?;
        if choice.is_none() || mtime < earliest {
            choice = Some(path);
            earliest = mtime;
        }
    }
    Ok(choice)
}

#[pyfunction]
pub(super) fn worker_launcher<'py>(
    program: &Value<'py>,
    script: &Value<'py>,
    args: &Value<'py>,
) -> PyResult<(List<'py>, Dict<'py>)> {
    let py = args.py();
    let command = PyList::empty(py);
    command.append(program)?;
    command.append("-I")?;
    command.append("-B")?;
    command.append(script.str()?)?;
    for arg in args.try_iter()? {
        command.append(arg?.str()?)?;
    }
    Ok((PyList::new(py, [command])?, PyDict::new(py)))
}

#[pyfunction]
pub(super) fn worker_edit<'py>(
    runner: &Value<'py>,
    doctor: bool,
    env: &Dict<'py>,
) -> PyResult<(List<'py>, Dict<'py>)> {
    let command = PyList::new(runner.py(), ["/bin/bash"])?;
    command.append(runner.str()?)?;
    if doctor {
        command.append("--doctor")?;
    }
    Ok((PyList::new(runner.py(), [command])?, env.clone()))
}

#[pyfunction]
fn worker_usage(sizes: &Value<'_>) -> PyResult<(usize, u128)> {
    let mut count = 0;
    let mut size = 0;
    for value in sizes.try_iter()? {
        count += 1;
        size += u128::from(value?.extract::<u64>()?);
    }
    Ok((count, size))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(worker_download_records, m)?)?;
    m.add_function(wrap_pyfunction!(worker_retry, m)?)?;
    m.add_function(wrap_pyfunction!(worker_progress, m)?)?;
    m.add_function(wrap_pyfunction!(worker_publication, m)?)?;
    m.add_function(wrap_pyfunction!(worker_cleanup_paths, m)?)?;
    m.add_function(wrap_pyfunction!(worker_candidate, m)?)?;
    m.add_function(wrap_pyfunction!(worker_launcher, m)?)?;
    m.add_function(wrap_pyfunction!(worker_edit, m)?)?;
    m.add_function(wrap_pyfunction!(worker_usage, m)?)?;
    m.add_class::<WorkerPipe>()?;
    m.add_class::<WorkerSchedule>()?;
    Ok(())
}
