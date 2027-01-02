//! Приём выпуска моста. Весь список файлов проверяется до первой записи.
use crate::access::hex;
use crate::values::{field, refused};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyInt, PyList};
use std::collections::HashSet;

fn version(s: &str) -> Option<[u32; 3]> {
    let mut parts = s.split('.');
    let mut out = [0; 3];
    for n in &mut out {
        let c = parts.next()?;
        if !(1..=5).contains(&c.len()) || !c.bytes().all(|b| b.is_ascii_digit()) {
            return None;
        }
        *n = c.parse().ok()?;
    }
    parts.next().is_none().then_some(out)
}

#[pyfunction]
fn bridge_release<'py>(
    release: &Bound<'py, PyDict>,
    installed: &str,
    maximum: usize,
) -> PyResult<Option<Bound<'py, PyDict>>> {
    let py = release.py();
    let invalid = || refused(py, "invalid", "");
    let name = field(release, "version")?;
    let target = name
        .extract::<&str>()
        .ok()
        .and_then(version)
        .ok_or_else(invalid)?;
    let digest = field(release, "sha256")?;
    let size = field(release, "size")?;
    if !digest.extract::<&str>().is_ok_and(|s| hex(s, 64))
        || !size.is_exact_instance_of::<PyInt>()
        || !size.gt(0)?
        || size.gt(maximum)?
    {
        return Err(invalid());
    }
    if target <= version(installed).ok_or_else(invalid)? {
        return Ok(None);
    }
    Ok(Some(row!(py,"version"=>name,"sha256"=>digest,"size"=>size)))
}

fn path_error() -> PyErr {
    PyValueError::new_err("path")
}

fn allowed(part: &str) -> bool {
    if part.is_empty()
        || part.ends_with([' ', '.'])
        || part.bytes().any(|b| b < 32 || matches!(b, b'\\' | b':'))
    {
        return false;
    }
    let stem = part.split('.').next().unwrap_or_default().to_uppercase();
    !matches!(
        stem.as_bytes(),
        b"CON"
            | b"PRN"
            | b"AUX"
            | b"NUL"
            | [b'C', b'O', b'M', b'1'..=b'9']
            | [b'L', b'P', b'T', b'1'..=b'9']
    )
}

#[pyfunction]
fn bridge_members<'py>(
    infos: &Bound<'py, PyList>,
    maximum: u64,
) -> PyResult<(String, Bound<'py, PyList>)> {
    let py = infos.py();
    let size_error = || PyValueError::new_err("size");
    if infos.len() > 3000 {
        return Err(size_error());
    }
    let mut remaining = maximum;
    let mut prefix = "";
    for info in infos.iter() {
        let size = info.getattr("file_size")?.extract::<u64>()?;
        remaining = remaining.checked_sub(size).ok_or_else(size_error)?;
        if info
            .getattr("filename")?
            .eq("studio-agent/studio_agent/__init__.py")?
        {
            prefix = "studio-agent/";
        }
    }
    let mut seen = HashSet::new();
    let out = PyList::empty(py);
    for info in infos.iter() {
        let filename = info.getattr("filename")?;
        let name = filename.extract::<&str>().map_err(|_| path_error())?;
        if !prefix.is_empty() && name == prefix && info.call_method0("is_dir")?.is_truthy()? {
            continue;
        }
        let relative = name.strip_prefix(prefix).ok_or_else(path_error)?;
        let path = relative.trim_end_matches('/');
        let mode = info.getattr("external_attr")?.extract::<u32>()? >> 16;
        if !path.split('/').all(allowed) || mode & 0o170000 == 0o120000 {
            return Err(path_error());
        }
        // Сравнение дубликатов следует полному Unicode casefold из CPython.
        let key = pyo3::types::PyString::new(py, path)
            .call_method0("casefold")?
            .extract::<String>()?;
        if !seen.insert(key) {
            return Err(path_error());
        }
        out.append((&info, relative))?;
    }
    for required in [
        "studio_agent.pyw",
        "studio_agent/__init__.py",
        "requirements.txt",
    ] {
        if !seen.contains(required) {
            return Err(PyValueError::new_err("package"));
        }
    }
    Ok((format!("{prefix}studio_agent/__init__.py"), out))
}

fn declared(data: &[u8]) -> Option<&[u8]> {
    data.split(|&b| b == b'\n').find_map(|line| {
        let name = line
            .strip_suffix(b"\r")
            .unwrap_or(line)
            .strip_prefix(b"VERSION = \"")?
            .strip_suffix(b"\"")?;
        (!name.is_empty() && name.iter().all(|b| b.is_ascii_digit() || *b == b'.')).then_some(name)
    })
}

#[pyfunction]
fn check_bridge_version(data: &[u8], version: &str) -> PyResult<()> {
    if data.len() > 4096 || declared(data) != Some(version.as_bytes()) {
        return Err(PyValueError::new_err("version"));
    }
    Ok(())
}

pub(crate) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(bridge_release, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_members, m)?)?;
    m.add_function(wrap_pyfunction!(check_bridge_version, m)?)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn release_numbers() {
        assert!(version("1.11.0") > version("1.9.9"));
        for bad in ["+1.0.0", "1.2", "1.2.3.4", "1.2.000000", "1.2.3\n"] {
            assert_eq!(version(bad), None);
        }
        assert_eq!(
            declared(b"# header\nVERSION = \"0.10.0\"\r\n"),
            Some(&b"0.10.0"[..])
        );
    }
    #[test]
    fn windows_path_parts() {
        for bad in [
            "", ".", "..", "x\\y", "c:", "bad.", "bad ", "x\0", "lpt4.txt", "com1", "con.log",
            "NUL",
        ] {
            assert!(!allowed(bad));
        }
        for good in ["com10", "console", "notes.txt", "имя", "__init__.py"] {
            assert!(allowed(good));
        }
    }
}
