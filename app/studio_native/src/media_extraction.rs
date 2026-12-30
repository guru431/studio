//! Потоковая распаковка внутри Landlock. Декодер отдаёт байты, имена и открытие файлов контролируем сами.
use crate::sqlite::Obj;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyString};
use std::collections::HashSet;
use std::fs::{File, OpenOptions};
use std::io::Write;
use std::path::PathBuf;

const BLOCK: u64 = 1 << 20;

struct Limits {
    seen: HashSet<String>,
    files: usize,
    budget: u64,
    reserve: u64,
}

fn member_name(raw: &str, directory: bool) -> PyResult<Option<String>> {
    let path = raw.replace('\\', "/");
    let name = path
        .strip_prefix("./")
        .unwrap_or(&path)
        .trim_end_matches('/');
    if directory && matches!(name, "." | "") {
        return Ok(None);
    }
    if name.chars().count() > 480
        || name.split('/').count() > 20
        || name.split('/').any(|part| {
            part.is_empty()
                || part.starts_with('.')
                || part.ends_with([' ', '.'])
                || part
                    .chars()
                    .any(|c| c <= '\u{1f}' || r#":*?"<>|"#.contains(c))
        })
        || (!directory
            && [".part", ".tmp", ".ytdl", ".part-frag"]
                .iter()
                .any(|ext| name.ends_with(ext)))
    {
        return Err(PyValueError::new_err(()));
    }
    Ok(Some(name.to_string()))
}

impl Limits {
    fn copy(
        &self,
        src: &Obj<'_>,
        dest: &Obj<'_>,
        mut out: File,
        mut left: u64,
        disk: &Obj<'_>,
    ) -> PyResult<()> {
        loop {
            let buffer = src.call_method1("read", (BLOCK.min(left.saturating_add(1)),))?;
            let data = buffer.cast::<PyBytes>()?.as_bytes();
            if data.is_empty() {
                return if left == 0 {
                    Ok(())
                } else {
                    Err(PyValueError::new_err(()))
                };
            }
            let size = data.len() as u64;
            if size > left
                || disk
                    .call1((dest,))?
                    .getattr("free")?
                    .extract::<u64>()?
                    .saturating_sub(self.reserve)
                    < size
            {
                return Err(PyValueError::new_err(()));
            }
            src.py().detach(|| out.write_all(data))?;
            left -= size;
        }
    }

    fn member<'py>(
        &mut self,
        archive: &Obj<'py>,
        item: &Obj<'py>,
        zip: bool,
        dest: &Obj<'py>,
        disk: &Obj<'py>,
    ) -> PyResult<()> {
        let py = item.py();
        let (key, field, dir, open) = if zip {
            let mode = (item.getattr("external_attr")?.extract::<u64>()? >> 16) & 0o170000;
            if !matches!(mode, 0 | 0o100000 | 0o040000) {
                return Err(PyValueError::new_err(()));
            }
            (
                "filename",
                "file_size",
                item.call_method0("is_dir")?.is_truthy()?,
                "open",
            )
        } else {
            let dir = item.call_method0("isdir")?.is_truthy()?;
            if !dir && !item.call_method0("isfile")?.is_truthy()? {
                return Err(PyValueError::new_err(()));
            }
            ("name", "size", dir, "extractfile")
        };
        let Some(name) = member_name(&item.getattr(key)?.extract::<String>()?, dir)? else {
            return Ok(());
        };
        let size = item
            .getattr(field)?
            .extract::<u64>()
            .map_err(|_| PyValueError::new_err(()))?;
        let normalized = PyString::new(py, &name)
            .call_method0("casefold")?
            .extract::<String>()?;
        if self.seen.len() >= self.files || size > self.budget || !self.seen.insert(normalized) {
            return Err(PyValueError::new_err(()));
        }
        if dir {
            return Ok(());
        }
        let target = dest.call_method1("joinpath", (name,))?;
        if !target
            .call_method0("resolve")?
            .call_method1("is_relative_to", (dest.call_method0("resolve")?,))?
            .is_truthy()?
        {
            return Err(PyValueError::new_err(()));
        }
        let path = target.extract::<PathBuf>()?;
        py.detach(|| {
            std::fs::create_dir_all(path.parent().ok_or(std::io::ErrorKind::InvalidInput)?)
        })?;
        self.budget -= size;
        let src = archive.call_method1(open, (item,))?;
        let result = py
            .detach(|| OpenOptions::new().write(true).create_new(true).open(path))
            .map_err(PyErr::from)
            .and_then(|out| self.copy(&src, dest, out, size, disk));
        src.call_method0("close")?;
        result
    }
}

#[pyfunction]
pub(super) fn media_extract<'py>(
    archive: &Obj<'py>,
    zip: bool,
    destination: &Obj<'py>,
    limits: (usize, u64, u64),
    disk: &Obj<'py>,
) -> PyResult<()> {
    let (files, budget, reserve) = limits;
    let mut state = Limits {
        files,
        budget,
        reserve,
        seen: HashSet::new(),
    };
    let entries = if zip {
        archive.call_method0("infolist")?
    } else {
        archive.clone()
    };
    for entry in entries.try_iter()? {
        state.member(archive, &entry?, zip, destination, disk)?;
    }
    Ok(())
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(media_extract, m)?)?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn member_separators_and_partial_files() {
        assert_eq!(
            member_name("./a\\б.txt", false).unwrap().as_deref(),
            Some("a/б.txt")
        );
        assert!(member_name("./", true).unwrap().is_none());
        assert_eq!(
            member_name("files.tmp/", true).unwrap().as_deref(),
            Some("files.tmp")
        );
    }
}
