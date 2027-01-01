//! Обход папок воркера без GIL с теми же правилами ссылок, что при подсчёте квоты.
use crate::spool_tree::visit_folder;
use crate::worker_pipeline::{worker_partial_target, worker_source_paths};
use pyo3::exceptions::{PyOSError, PyStopIteration, PyValueError};
use pyo3::prelude::*;
use pyo3::types::PyDict;
use std::fs;
use std::path::{Path, PathBuf};

type Value<'py> = Bound<'py, PyAny>;

fn entries(folder: &Path) -> Option<(Vec<PathBuf>, Vec<PathBuf>)> {
    let mut files = Vec::new();
    let mut directories = Vec::new();
    visit_folder(folder, |entry, metadata| {
        if metadata.is_file() {
            files.push(entry.path());
        } else if metadata.is_dir() {
            directories.push(entry.path());
        }
    })?;
    Some((files, directories))
}

#[pyclass]
struct WorkerFiles {
    pending: Vec<Vec<PathBuf>>,
    siblings: std::vec::IntoIter<PathBuf>,
    files: std::vec::IntoIter<PathBuf>,
    fallback: Option<Py<PyAny>>,
}

#[pymethods]
impl WorkerFiles {
    #[new]
    fn new(directory: PathBuf) -> Self {
        Self {
            pending: Vec::new(),
            siblings: vec![directory].into_iter(),
            files: Vec::new().into_iter(),
            fallback: None,
        }
    }

    fn __iter__(slf: PyRef<'_, Self>) -> PyRef<'_, Self> {
        slf
    }

    fn __next__<'py>(&mut self, py: Python<'py>) -> PyResult<Option<Value<'py>>> {
        loop {
            if let Some(file) = self.files.next() {
                return Ok(Some(file.into_pyobject(py)?));
            }
            if let Some(iterator) = &self.fallback {
                match iterator.bind(py).call_method0("__next__") {
                    Ok(file) => {
                        if file.call_method0("is_file")?.is_truthy()?
                            && !file.call_method0("is_symlink")?.is_truthy()?
                        {
                            return Ok(Some(file));
                        }
                    }
                    Err(error) if error.is_instance_of::<PyStopIteration>(py) => {
                        self.fallback = None
                    }
                    Err(error) => return Err(error),
                }
                continue;
            }
            let Some(folder) = self.siblings.next() else {
                let Some(group) = self.pending.pop() else {
                    return Ok(None);
                };
                self.siblings = group.into_iter();
                continue;
            };
            // rglob("*") сначала выдаёт файлы всех соседних папок по порядку,
            // затем снимает со стека группы их подкаталогов в обратном порядке.
            if py.version_info().minor >= 13 {
                let (files, children) = match py.detach(|| entries(&folder)) {
                    Some(entries) => entries,
                    None => fallback_entries(py, folder)?,
                };
                self.files = files.into_iter();
                if !children.is_empty() {
                    self.pending.push(children);
                }
                continue;
            }
            // У старых версий Python другой порядок выдачи.
            let folder = folder.into_pyobject(py)?;
            if folder.call_method0("is_dir")?.is_truthy()? {
                self.fallback = Some(
                    folder
                        .call_method1("rglob", ("*",))?
                        .try_iter()?
                        .into_any()
                        .unbind(),
                );
            }
        }
    }
}

// Поведение pathlib для reparse point Windows и ошибок чтения.
fn fallback_entries(py: Python<'_>, folder: PathBuf) -> PyResult<(Vec<PathBuf>, Vec<PathBuf>)> {
    let mut files = Vec::new();
    let mut children = Vec::new();
    let options = obj!(py, "follow_symlinks" => false);
    for path in folder
        .into_pyobject(py)?
        .call_method1("glob", ("*",))?
        .try_iter()?
    {
        let path = path?;
        if path.call_method0("is_file")?.is_truthy()?
            && !path.call_method0("is_symlink")?.is_truthy()?
        {
            files.push(path.extract()?);
        } else if path
            .call_method("is_dir", (), Some(&options))?
            .is_truthy()?
        {
            children.push(path.extract()?);
        }
    }
    Ok((files, children))
}

fn job_name(name: &str) -> bool {
    name.len() == 32
        && name
            .bytes()
            .all(|b| b.is_ascii_digit() || matches!(b, b'a'..=b'f'))
}

fn folders(root: &Path) -> Option<Vec<PathBuf>> {
    let mut jobs = Vec::new();
    for entry in fs::read_dir(root).ok()? {
        let entry = entry.ok()?;
        if entry.file_name().to_str().is_some_and(job_name)
            && fs::metadata(entry.path()).ok()?.is_dir()
        {
            jobs.push(entry.path());
        }
    }
    Some(jobs)
}

#[pyfunction]
fn worker_job_folders(root: &Value<'_>) -> PyResult<Vec<PathBuf>> {
    let path = root.extract::<PathBuf>()?;
    if let Some(jobs) = root.py().detach(|| folders(&path)) {
        return Ok(jobs);
    }
    let mut jobs = Vec::new();
    for item in root.call_method0("iterdir")?.try_iter()? {
        let item = item?;
        if item.getattr("name")?.extract::<&str>().is_ok_and(job_name)
            && item.call_method0("is_dir")?.is_truthy()?
        {
            jobs.push(item.extract()?);
        }
    }
    Ok(jobs)
}

#[pyfunction]
fn worker_copy_parts(
    source: &Value<'_>,
    dest: &Value<'_>,
    files: &Value<'_>,
    limit: u64,
    copy: &Value<'_>,
) -> PyResult<()> {
    resume_parts(source, dest, files, limit, |file, target, remaining| {
        copy.call1((file, target, remaining))?.extract()
    })
}

#[pyfunction]
pub(super) fn worker_partial_files(
    source: &Value<'_>,
    dest: &Value<'_>,
    control: &Value<'_>,
    limit: u64,
) -> PyResult<()> {
    let py = source.py();
    let spool = py.import("media_spool")?;
    let usage = py.import("shutil")?.getattr("disk_usage")?;
    resume_parts(
        source,
        dest,
        &spool.call_method1("files", (source,))?,
        limit,
        |file, target, remaining| {
            crate::worker_files::worker_resume_file(
                file,
                target,
                remaining,
                &dest.getattr("parent")?,
                control,
                &spool,
                &usage,
            )
        },
    )
}

fn resume_parts(
    source: &Value<'_>,
    dest: &Value<'_>,
    files: &Value<'_>,
    mut limit: u64,
    copy: impl Fn(&Value<'_>, &Value<'_>, u64) -> PyResult<u64>,
) -> PyResult<()> {
    let py = source.py();
    for file in files.try_iter()? {
        let file = file?;
        let Some(target) = worker_partial_target(source, dest, &file)? else {
            continue;
        };
        if target.call_method0("exists")?.is_truthy()? {
            continue;
        }
        match copy(&file, &target, limit) {
            Ok(size) => limit = limit.saturating_sub(size),
            Err(error) if error.is_instance_of::<PyOSError>(py) => {
                target.call_method("unlink", (), Some(&obj!(py,"missing_ok"=>true)))?;
            }
            Err(error) => return Err(error),
        }
    }
    Ok(())
}

#[pyfunction]
pub(super) fn worker_copy_sources(
    job: &Value<'_>,
    entries: &Bound<'_, PyDict>,
    inputs: &Value<'_>,
    root: &Value<'_>,
    library: &Value<'_>,
    copy: &Value<'_>,
) -> PyResult<()> {
    copy_sources(job, entries, inputs, root, library, |source, target| {
        let result = copy.call1((source, target))?;
        if result.eq("cancelled")? {
            Ok("cancelled")
        } else if result.eq("space")? {
            Ok("space")
        } else {
            Ok("")
        }
    })
}

pub(super) fn copy_sources(
    job: &Value<'_>,
    entries: &Bound<'_, PyDict>,
    inputs: &Value<'_>,
    root: &Value<'_>,
    library: &Value<'_>,
    copy: impl Fn(&Value<'_>, &Value<'_>) -> PyResult<&'static str>,
) -> PyResult<()> {
    for pair in worker_source_paths(job, entries, inputs)? {
        let (key, target): (Value, Value) = pair.extract()?;
        let source = library.call_method1("file_path", (root, job.get_item("owner")?, key))?;
        if !target
            .call_method0("resolve")?
            .call_method1("is_relative_to", (inputs.call_method0("resolve")?,))?
            .is_truthy()?
        {
            return Err(PyValueError::new_err("Invalid editor input path"));
        }
        match copy(&source, &target)? {
            "cancelled" => return Ok(()),
            "space" => return Err(PyErr::from_value(library.call_method0("Full")?)),
            _ => (),
        }
    }
    Ok(())
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<WorkerFiles>()?;
    m.add_function(wrap_pyfunction!(worker_job_folders, m)?)?;
    m.add_function(wrap_pyfunction!(worker_copy_parts, m)?)?;
    m.add_function(wrap_pyfunction!(worker_partial_files, m)?)?;
    m.add_function(wrap_pyfunction!(worker_copy_sources, m)?)?;
    Ok(())
}
