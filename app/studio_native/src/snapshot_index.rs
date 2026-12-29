//! Scan large backup directories outside the interpreter lock. Retain the previous
//! Python matching rules for undecodable filenames and unusual patterns.
use crate::sqlite::Obj;
use pyo3::prelude::*;
use pyo3::types::PyDict;
use std::fs;
use std::io;
use std::path::PathBuf;

type Listing = (usize, Option<String>);

fn scan(folder: PathBuf, mask: &str, casefold: bool) -> io::Result<Option<Listing>> {
    if mask != "studio-????????.db" {
        return Ok(None);
    }
    let mut newest: Option<String> = None;
    let mut count = 0;
    for entry in fs::read_dir(folder)? {
        let Ok(name) = entry?.file_name().into_string() else {
            return Ok(None);
        };
        if casefold && !name.is_ascii() {
            return Ok(None);
        }
        let folded;
        let candidate = if casefold {
            folded = name.to_ascii_lowercase();
            &folded
        } else {
            &name
        };
        let Some(day) = candidate
            .strip_prefix("studio-")
            .and_then(|n| n.strip_suffix(".db"))
        else {
            continue;
        };
        if day.chars().count() != 8 {
            continue;
        }
        count += 1;
        if newest.as_ref().is_none_or(|v| name > *v) {
            newest = Some(name);
        }
    }
    Ok(Some((count, newest)))
}

#[pyfunction]
pub(super) fn snapshot_directory<'py>(
    folder: &Obj<'py>,
    pattern: &str,
    glob: bool,
) -> PyResult<(usize, Option<Obj<'py>>)> {
    let py = folder.py();
    let path = folder.extract::<PathBuf>()?;
    let casefold = cfg!(windows) && glob;
    let found = match py.detach(move || scan(path, pattern, casefold)) {
        Err(_) if glob => None, // pathlib.glob handles inaccessible directories.
        data => data?,
    };
    if let Some((count, newest)) = found {
        return Ok((
            count,
            newest
                .map(|s| s.into_pyobject(py).map(Bound::into_any))
                .transpose()?,
        ));
    }
    let entries = if glob {
        folder.call_method1("glob", (pattern,))?
    } else {
        folder.call_method0("iterdir")?
    };
    let matches = py.import("fnmatch")?.getattr("fnmatchcase")?;
    let mut count = 0;
    let mut newest: Option<Obj<'py>> = None;
    for entry in entries.try_iter()? {
        let name = entry?.getattr("name")?;
        if glob || matches.call1((&name, pattern))?.is_truthy()? {
            count += 1;
            if newest.is_none() || name.gt(newest.as_ref())? {
                newest = Some(name);
            }
        }
    }
    Ok((count, newest))
}

#[pyfunction]
pub(super) fn snapshot_parts<'py>(
    folder: &Obj<'py>,
    missing_ok: bool,
    migration: &Obj<'py>,
) -> PyResult<()> {
    let pattern = if migration.is_none() {
        ".studio-????????.db.part"
    } else {
        ".schema-*.db.part"
    };
    let options = obj!(folder.py(),"missing_ok"=>missing_ok);
    for path in folder.call_method1("glob", (pattern,))?.try_iter()? {
        let path = path?;
        if !migration.is_none() {
            let name = path.getattr("name")?;
            let base = name.get_item(pyo3::types::PySlice::new(folder.py(), 1, -5, 1))?;
            if !migration.call_method1("fullmatch", (base,))?.is_truthy()? {
                continue;
            }
        }
        path.call_method("unlink", (), Some(&options))?;
    }
    Ok(())
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(snapshot_directory, m)?)?;
    m.add_function(wrap_pyfunction!(snapshot_parts, m)?)?;
    Ok(())
}
