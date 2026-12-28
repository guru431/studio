//! Периодический учёт квоты рабочего каталога. Читаются только имена и метаданные.
use pyo3::exceptions::PyFileNotFoundError;
use pyo3::prelude::*;
use std::fs;
use std::path::{Path, PathBuf};

type Usage = (u64, u128);

pub(super) fn visit_folder(
    folder: &Path,
    mut visit: impl FnMut(fs::DirEntry, fs::Metadata),
) -> Option<()> {
    for entry in fs::read_dir(folder).ok()? {
        let entry = entry.ok()?;
        // На Unix используем lstat даже для ссылки на существующий обычный файл.
        #[cfg(unix)]
        let metadata = fs::symlink_metadata(entry.path());
        #[cfg(not(unix))]
        let metadata = entry.metadata();
        let metadata = match metadata {
            Ok(metadata) => metadata,
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => continue,
            Err(_) => return None,
        };
        // В Windows pathlib.rglob различает ссылки и точки соединения.
        #[cfg(windows)]
        {
            use std::os::windows::fs::MetadataExt;
            const REPARSE_POINT: u32 = 0x400;
            if metadata.file_attributes() & REPARSE_POINT != 0 {
                return None;
            }
        }
        if metadata.is_symlink() {
            continue;
        }
        visit(entry, metadata);
    }
    Some(())
}

fn measure(root: PathBuf) -> Option<Usage> {
    let mut pending = vec![root];
    let (mut count, mut bytes) = (0, 0);
    while let Some(folder) = pending.pop() {
        visit_folder(&folder, |entry, metadata| {
            if metadata.is_file() {
                count += 1;
                bytes += u128::from(metadata.len());
            } else if metadata.is_dir() {
                pending.push(entry.path());
            }
        })?;
    }
    Some((count, bytes))
}

// Точное поведение текущей версии Python для ошибок доступа и нестандартных точек подключения.
fn measure_pathlib(directory: &Bound<'_, PyAny>) -> PyResult<Usage> {
    let (mut count, mut bytes) = (0, 0);
    if directory.call_method0("is_dir")?.is_truthy()? {
        for file in directory.call_method1("rglob", ("*",))?.try_iter()? {
            let file = file?;
            if !file.call_method0("is_file")?.is_truthy()?
                || file.call_method0("is_symlink")?.is_truthy()?
            {
                continue;
            }
            match file.call_method0("stat") {
                Ok(meta) => {
                    bytes += meta.getattr("st_size")?.extract::<u128>()?;
                    count += 1;
                }
                Err(error) if error.is_instance_of::<PyFileNotFoundError>(directory.py()) => (),
                Err(error) => return Err(error),
            }
        }
    }
    Ok((count, bytes))
}

#[pyfunction]
fn worker_tree_usage(directories: &Bound<'_, PyAny>) -> PyResult<Usage> {
    let (mut count, mut bytes) = (0, 0);
    for root in directories.try_iter()? {
        let root = root?;
        let path = root.extract::<PathBuf>()?;
        let (files, size) = match root.py().detach(|| measure(path)) {
            Some(usage) => usage,
            None => measure_pathlib(&root)?,
        };
        count += files;
        bytes += size;
    }
    Ok((count, bytes))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(worker_tree_usage, m)?)?;
    Ok(())
}
