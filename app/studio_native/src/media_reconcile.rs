//! Read-only backup reconciliation. Never use the quota walker's tolerance of
//! missing files here: a failed read must not produce an apparently complete report.
use crate::sqlite::Obj;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PySet};
use std::fs;
use std::path::{Path, PathBuf};

fn inventory(root: &Path) -> std::io::Result<Vec<PathBuf>> {
    let mut pending = Vec::new();
    let mut found = Vec::new();
    for entry in fs::read_dir(root)? {
        let entry = entry?;
        let name = entry.file_name();
        let Some(id) = name.to_str().and_then(|s| s.strip_prefix('u')) else {
            continue;
        };
        if !id.is_empty()
            && id.bytes().all(|b| b.is_ascii_digit())
            && fs::symlink_metadata(entry.path())?.is_dir()
        {
            pending.push(PathBuf::from(name));
        }
    }
    while let Some(dir) = pending.pop() {
        for entry in fs::read_dir(root.join(&dir))? {
            let entry = entry?;
            let metadata = fs::symlink_metadata(entry.path())?;
            if metadata.is_file() {
                found.push(dir.join(entry.file_name()));
            } else if metadata.is_dir() {
                pending.push(dir.join(entry.file_name()));
            }
        }
    }
    Ok(found)
}

#[pyfunction]
pub(super) fn backup_inventory<'py>(
    folder: PathBuf,
    expected: &Obj<'py>,
    list_paths: bool,
) -> PyResult<Bound<'py, PyDict>> {
    let py = expected.py();
    let paths = py.detach(|| inventory(&folder))?;
    let available = PySet::empty(py)?;
    for path in paths {
        if let Some(name) = path.to_str() {
            #[cfg(windows)]
            let name = name.replace('\\', "/");
            available.add(name)?;
        } else {
            // Pathlib preserves surrogateescaped names in the optional listing.
            available.add(path.into_pyobject(py)?.call_method0("as_posix")?)?;
        }
    }
    crate::backup_report::reconcile_report(expected, available.as_any(), list_paths)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(backup_inventory, m)?)?;
    Ok(())
}
