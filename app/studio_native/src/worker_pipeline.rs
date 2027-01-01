//! Ход FFmpeg и yt-dlp, история скачиваний и перенос файлов между рабочими каталогами.
use crate::inputs::{archive_limit, media_reserve, media_targets};
use crate::media_inventory::media_result_name;
use crate::media_records::library_item;
use crate::media_runner::{worker_event, worker_reuse};
use crate::text::lines_with_ends;
use crate::transfers::TransferProgress;
use crate::worker::worker_line;
use pyo3::exceptions::{PyOSError, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::PyString;
use pyo3::types::{PyDict, PyList};

type Value<'py> = Bound<'py, PyAny>;
type List<'py> = Bound<'py, PyList>;
type Dict<'py> = Bound<'py, PyDict>;

enum MergeProgress {
    Callbacks { reset: Py<PyAny>, tail: Py<PyAny> },
    File(Py<PyAny>),
}

impl MergeProgress {
    fn reset(&self, py: Python<'_>) -> PyResult<()> {
        match self {
            Self::Callbacks { reset, .. } => reset.bind(py).call0()?,
            Self::File(path) => {
                path.bind(py)
                    .call_method("unlink", (), Some(&obj!(py, "missing_ok"=>true)))?
            }
        };
        Ok(())
    }

    fn tail<'py>(&self, py: Python<'py>) -> PyResult<Value<'py>> {
        let path = match self {
            Self::Callbacks { tail, .. } => return tail.bind(py).call0(),
            Self::File(path) => path,
        };
        let stream = py
            .import("media_spool")?
            .call_method1("open_regular", (path,))?;
        let result = (|| {
            let size: u64 = py
                .import("os")?
                .call_method1("fstat", (stream.call_method0("fileno")?,))?
                .getattr("st_size")?
                .extract()?;
            stream.call_method1("seek", (size.saturating_sub(2048),))?;
            stream.call_method1("read", (2048,))
        })();
        stream.call_method0("close")?;
        result
    }
}

#[pyclass]
struct WorkerTracker {
    progress: TransferProgress,
    #[pyo3(get)]
    finished: Py<PyDict>,
    #[pyo3(get, set)]
    track: Option<Py<PyDict>>,
    merge: MergeProgress,
}

impl WorkerTracker {
    fn with_progress(status: &Dict<'_>, merge: MergeProgress) -> PyResult<Self> {
        Ok(Self {
            progress: TransferProgress::new(status)?,
            finished: PyDict::new(status.py()).unbind(),
            track: None,
            merge,
        })
    }
}

#[pyfunction]
fn worker_progress_tracker(path: &Value<'_>, status: &Dict<'_>) -> PyResult<WorkerTracker> {
    let file = path.call_method1("joinpath", (".merge-progress",))?;
    WorkerTracker::with_progress(status, MergeProgress::File(file.unbind()))
}

#[pymethods]
impl WorkerTracker {
    #[new]
    fn new(status: &Dict<'_>, reset: Py<PyAny>, tail: Py<PyAny>) -> PyResult<Self> {
        Self::with_progress(status, MergeProgress::Callbacks { reset, tail })
    }

    #[getter]
    fn current(&self, py: Python<'_>) -> Option<Py<PyDict>> {
        self.progress.current.as_ref().map(|r| r.clone_ref(py))
    }

    #[getter]
    fn rows(&self, py: Python<'_>) -> Py<PyList> {
        self.progress.rows.clone_ref(py)
    }

    #[pyo3(signature=(name,split=false,duration=0.))]
    fn begin(
        &mut self,
        py: Python<'_>,
        name: &Bound<'_, PyString>,
        split: bool,
        duration: f64,
    ) -> PyResult<()> {
        self.progress.begin(py, name, split, duration)
    }

    fn accept(&mut self, py: Python<'_>, line: &str, index: usize, total: usize) -> PyResult<bool> {
        let track = self.track.as_ref().map(|v| v.bind(py));
        let (handled, reset, completed) = self.progress.accept(py, line, index, total, track)?;
        if reset {
            self.merge.reset(py)?;
        }
        // after_move повторяется при --no-overwrites. Первая привязка остаётся владельцем результата.
        if let Some((filename, archive)) = completed {
            let path = py.import("pathlib")?.call_method1("Path", (filename,))?;
            let value = archive.filter(|s| !s.is_empty()).map(|s| (index, s));
            self.finished
                .bind(py)
                .call_method1("setdefault", (path, value))?;
        }
        Ok(handled)
    }

    fn merging(&self, py: Python<'_>, index: usize, total: usize) -> PyResult<()> {
        let Some(row) = &self.progress.current else {
            return Ok(());
        };
        if self.progress.duration == 0. || !row.bind(py).contains("merge")? {
            return Ok(());
        }
        match self.merge.tail(py) {
            Ok(raw) => self.progress.merging(py, raw.extract()?, index, total),
            Err(error) if error.is_instance_of::<PyOSError>(py) => Ok(()),
            Err(error) => Err(error),
        }
    }
}

#[pyfunction]
pub(super) fn worker_line_event<'py>(
    job: &Value<'py>,
    raw: &[u8],
    index: usize,
    total: usize,
) -> PyResult<(bool, Option<Value<'py>>)> {
    let py = job.py();
    let line = worker_line(raw);
    let handled = match job
        .getattr("tracker")?
        .call_method1("accept", (&line, index, total))
    {
        Ok(value) => value.is_truthy()?,
        // Утилита может оборвать строку прогресса.
        Err(err)
            if err.is_instance_of::<PyValueError>(py) || err.is_instance_of::<PyTypeError>(py) =>
        {
            false
        }
        Err(err) => return Err(err),
    };
    let paths = vec![
        job.getattr("path")?.str()?.extract()?,
        job.getattr("data")?.str()?.extract()?,
    ];
    worker_event(job, &line, paths, handled)
}

#[pyfunction]
pub(super) fn worker_ini(sections: &Dict<'_>) -> PyResult<String> {
    let mut output = String::new();
    for (section, fields) in sections {
        output.push('[');
        output.push_str(section.extract()?);
        output.push_str("]\n");
        for (key, value) in fields.cast::<PyDict>()? {
            output.push_str(&key.extract::<&str>()?.to_lowercase());
            output.push_str(" = ");
            output.push_str(&value.str()?.extract::<&str>()?.replace('\n', "\n\t"));
            output.push('\n');
        }
        output.push('\n');
    }
    Ok(output)
}

#[pyfunction]
pub(super) fn worker_version(raw: &[u8]) -> String {
    let text = String::from_utf8_lossy(raw);
    let first = lines_with_ends(&text).next().unwrap_or_default();
    first
        .trim_end_matches([
            '\n', '\r', '\x0b', '\x0c', '\x1c', '\x1d', '\x1e', '\u{85}', '\u{2028}', '\u{2029}',
        ])
        .chars()
        .take(160)
        .collect()
}

#[pyfunction]
fn worker_archive_limits(env: &Value<'_>) -> PyResult<(u64, u64)> {
    let limit = |key: &str, max: u64| -> PyResult<u64> {
        Ok(archive_limit(
            env.call_method1("get", (key, ""))?.extract()?,
            max,
        ))
    };
    Ok((
        limit("STUDIO_ARCHIVE_FILES", 20000)?,
        limit("STUDIO_ARCHIVE_BYTES", 20 << 30)?,
    ))
}

#[pyfunction]
fn worker_history<'py>(
    path: &Value<'py>,
    job: &Value<'py>,
    folders: &Value<'py>,
    read: &Value<'py>,
    status: &Value<'py>,
    purged: &Value<'py>,
    partial: &Value<'py>,
) -> PyResult<List<'py>> {
    collect_history(
        path,
        job,
        folders,
        read,
        status,
        |folder| purged.call1((folder,))?.is_truthy(),
        |folder| partial.call1((folder,)).map(drop),
    )
}

fn collect_history<'py>(
    path: &Value<'py>,
    job: &Value<'py>,
    folders: &Value<'py>,
    read: &Value<'py>,
    status: &Value<'py>,
    purged: impl Fn(&Value<'py>) -> PyResult<bool>,
    partial: impl Fn(&Value<'py>) -> PyResult<()>,
) -> PyResult<List<'py>> {
    let py = job.py();
    let completed = PyList::empty(py);
    if let Some(rows) = job.cast::<PyDict>()?.get_item("completed")? {
        completed.call_method1("extend", (rows,))?;
    }
    let previous = job.call_method1("get", ("previous",))?;
    let reuse = crate::schema::at(job, &["download", "reuse"])
        .is_some_and(|v| v.is_truthy().unwrap_or(false));
    if reuse || previous.is_truthy()? {
        for folder in folders.try_iter()? {
            let folder = folder?;
            if folder.eq(path)? || purged(&folder)? {
                continue;
            }
            let resume = folder.getattr("name")?.eq(&previous)?;
            if !reuse && !resume {
                continue;
            }
            let manifest = folder.call_method1("joinpath", ("job.json",))?;
            let original = read.call1((manifest, PyDict::new(py)))?;
            if !worker_reuse(original.cast()?, job)? {
                continue;
            }
            if reuse {
                let info = status.call1((&folder,))?;
                let state = info.call_method1("get", ("state",))?;
                if matches!(state.extract::<&str>(), Ok("failed" | "cancelled" | "done")) {
                    let records = folder.call_method1("joinpath", ("downloaded.json",))?;
                    completed
                        .call_method1("extend", (read.call1((records, PyList::empty(py)))?,))?;
                }
            }
            if resume {
                partial(&folder)?;
            }
        }
    }
    Ok(completed)
}

#[pyfunction]
fn worker_download_archives<'py>(
    path: &Value<'py>,
    job: &Value<'py>,
    entries: &Value<'py>,
    spool: &Value<'py>,
    library: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let root = path.getattr("parent")?;
    let records = collect_history(
        path,
        job,
        &spool.call_method1("jobs", (&root,))?,
        &spool.getattr("read")?,
        &spool.getattr("status")?,
        |folder| {
            folder
                .call_method1("joinpath", ("purge",))?
                .call_method0("exists")?
                .is_truthy()
        },
        |folder| {
            let source = spool
                .call_method1("work", (folder,))?
                .call_method1("joinpath", ("partial",))?;
            let output = spool
                .call_method1("work", (path,))?
                .call_method1("joinpath", ("output",))?;
            crate::spool_files::worker_partial_files(
                &source,
                &output,
                path,
                spool.getattr("OUTPUT_MAX")?.extract()?,
            )
        },
    )?;
    let contents = crate::worker_schedule::downloaded_assets(&records, entries, |asset| {
        library
            .call_method1("file_path", (&root, job.get_item("owner")?, asset))?
            .call_method0("is_file")?
            .is_truthy()
    })?;
    crate::worker_recovery::worker_archive_files(path, &contents)
}

#[pyfunction]
pub(super) fn worker_partial_target<'py>(
    source: &Value<'py>,
    dest: &Value<'py>,
    file: &Value<'py>,
) -> PyResult<Option<Value<'py>>> {
    if !file
        .getattr("name")?
        .call_method1("endswith", ((".part", ".ytdl"),))?
        .is_truthy()?
    {
        return Ok(None);
    }
    let relative = file
        .call_method1("relative_to", (source,))?
        .call_method0("as_posix")?;
    Ok(Some(dest.call_method1(
        "joinpath",
        (media_result_name(&relative)?,),
    )?))
}

#[pyfunction]
pub(super) fn worker_source_paths<'py>(
    job: &Value<'py>,
    entries: &Dict<'py>,
    inputs: &Value<'py>,
) -> PyResult<List<'py>> {
    let ids = job.get_item("sources")?.cast_into::<PyList>()?;
    let mut names = Vec::with_capacity(ids.len());
    for id in ids.iter() {
        names.push(
            library_item(entries, &id, false)?
                .get_item("path")?
                .extract()?,
        );
    }
    let edit = job.call_method1("get", ("edit",))?;
    let extra = job.call_method1("get", ("library_audio",))?.is_truthy()?;
    let targets = media_targets(names, &edit, extra)?;
    let result = PyList::empty(job.py());
    for (key, target) in ids.iter().zip(targets) {
        result.append((key, inputs.call_method1("joinpath", (target,))?))?;
    }
    Ok(result)
}

#[pyfunction]
pub(super) fn worker_copy_stream(
    read: &Value<'_>,
    write: &Value<'_>,
    cancelled: &Value<'_>,
    free: &Value<'_>,
    minimum: u64,
) -> PyResult<&'static str> {
    let limit = if free.is_none() { 1 << 20 } else { 4 << 20 };
    loop {
        let block = read.call1((limit,))?;
        let size = block.len()? as u64;
        if size == 0 {
            return Ok("");
        }
        if cancelled.call0()?.is_truthy()? {
            return Ok("cancelled");
        }
        if !free.is_none() && free.call0()?.extract::<u64>()? < minimum.saturating_add(size) {
            return Ok("space");
        }
        write.call1((block,))?;
    }
}

#[pyfunction]
fn worker_reservations<'py>(
    active: &Value<'py>,
    read: &Value<'py>,
    work: &Value<'py>,
    usage: &Value<'py>,
    upload: u64,
    cookies: u64,
    reserve: u64,
) -> PyResult<u64> {
    let py = active.py();
    let sizes = PyList::empty(py);
    for entry in active.try_iter()? {
        let (path, phase): (Value, Value) = entry?.extract()?;
        if phase.eq("uploading")? {
            let manifest = path.call_method1("joinpath", ("job.json",))?;
            let job = read.call1((manifest, PyDict::new(py)))?;
            if job.call_method1("get", ("edit",))?.is_truthy()? {
                let inputs = work.call1((path,))?.call_method1("joinpath", ("inputs",))?;
                sizes.append(("edit", usage.call1((inputs,))?.get_item(1)?))?;
            } else if crate::schema::at(&job, &["download", "cookies"])
                .is_some_and(|v| v.is_truthy().unwrap_or(false))
            {
                sizes.append(("cookies", 0))?;
            }
        } else if phase.eq("running")? {
            let root = work.call1((path,))?;
            let output = root.call_method1("joinpath", ("output",))?;
            let home = root.call_method1("joinpath", ("home",))?;
            sizes.append(("running", usage.call1((output, home))?.get_item(1)?))?;
        }
    }
    media_reserve(&sizes, upload, cookies, reserve)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(worker_line_event, m)?)?;
    m.add_function(wrap_pyfunction!(worker_ini, m)?)?;
    m.add_function(wrap_pyfunction!(worker_version, m)?)?;
    m.add_function(wrap_pyfunction!(worker_archive_limits, m)?)?;
    m.add_function(wrap_pyfunction!(worker_history, m)?)?;
    m.add_function(wrap_pyfunction!(worker_download_archives, m)?)?;
    m.add_function(wrap_pyfunction!(worker_progress_tracker, m)?)?;
    m.add_function(wrap_pyfunction!(worker_partial_target, m)?)?;
    m.add_function(wrap_pyfunction!(worker_source_paths, m)?)?;
    m.add_function(wrap_pyfunction!(worker_copy_stream, m)?)?;
    m.add_function(wrap_pyfunction!(worker_reservations, m)?)?;
    m.add_class::<WorkerTracker>()?;
    Ok(())
}
