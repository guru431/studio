//! Входной манифест моста, совместимость имён и предпросмотр исключений.
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyInt, PyList, PySet, PyString};
use regex::Regex;
use std::collections::{BTreeSet, HashSet};
use std::sync::LazyLock;

type Dict<'py> = Bound<'py, PyDict>;
type Value<'py> = Bound<'py, PyAny>;
type Policy = (Vec<String>, Vec<String>);

fn invalid() -> PyErr {
    PyValueError::new_err("entries")
}

fn hex(v: &Value<'_>, n: usize) -> bool {
    v.extract::<&str>().is_ok_and(|s| {
        s.len() == n
            && s.bytes()
                .all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c))
    })
}

fn skipped(py: Python<'_>) -> PyResult<Bound<'_, PyList>> {
    let entry = PyList::empty(py);
    entry.append("skip")?;
    entry.append("")?;
    entry.append(0)?;
    entry.append(0)?;
    Ok(entry)
}

#[pyfunction]
pub fn mirror_entries<'py>(
    entries: &Value<'py>,
    limit: usize,
    path_max: usize,
    allowed: &Value<'py>,
    reasons: &Value<'py>,
    revisions: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let entries = entries.cast::<PyDict>().map_err(|_| invalid())?;
    if entries.len() > limit {
        return Err(invalid());
    }
    let out = PyDict::new(entries.py());
    let skip = skipped(entries.py())?;
    for (path, info) in entries {
        let path = path.cast::<PyString>().map_err(|_| invalid())?;
        let info = info.cast::<PyList>().map_err(|_| invalid())?;
        if !(1..=path_max).contains(&path.len()?)
            || path.to_string_lossy().starts_with('/')
            || info.len() < 4
        {
            return Err(invalid());
        }
        let kind = info.get_item(0)?;
        let file = kind.eq("file")?;
        if file && info.len() == 5 && !revisions.is_none() {
            let stamp = info.get_item(4)?;
            if !stamp.is_none() {
                if !hex(&stamp, 32) {
                    return Err(invalid());
                }
                revisions.set_item(path, stamp)?;
            }
        } else if info.len() != 4 {
            return Err(invalid());
        }
        let value = info.get_item(1)?;
        let size = info.get_item(2)?;
        let mode = info.get_item(3)?;
        let valid_mode =
            mode.is_exact_instance_of::<PyInt>() && matches!(mode.extract::<u8>(), Ok(0 | 1));
        let valid = if kind.eq("skip")? {
            if !value.is_instance_of::<PyString>()
                || value.len()? > 32
                || !size.eq(0)?
                || !mode.eq(0)?
            {
                return Err(invalid());
            }
            if !reasons.is_none() && allowed.contains(&value)? {
                reasons.set_item(path, value)?;
            }
            out.set_item(path, &skip)?;
            continue;
        } else if file {
            hex(&value, 64)
                && valid_mode
                && size.is_exact_instance_of::<PyInt>()
                && size.extract::<i64>().is_ok_and(|n| n >= 0)
        } else if kind.eq("link")? {
            value.is_instance_of::<PyString>()
                && (1..=path_max).contains(&value.len()?)
                && size.eq(0)?
                && valid_mode
        } else {
            kind.eq("dir")? && value.eq("")? && size.eq(0)? && mode.eq(0)?
        };
        if !valid {
            return Err(invalid());
        }
        if info.len() == 5 {
            out.set_item(path, info.get_slice(0, 4))?;
        } else {
            out.set_item(path, info)?;
        }
    }
    Ok(out)
}

pub const WINDOWS_DEVICE: &str =
    r"(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|COM[1-9¹²³]|LPT[1-9¹²³]) *(?:\..*)?";
pub const WINDOWS_BAD: &str = ":*?\"<>|";

fn windows_name(path: &str) -> bool {
    // re.IGNORECASE также сопоставляет I с İ и ı.
    static DEVICE: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(&format!(
            "(?i)^{}$",
            WINDOWS_DEVICE.replace("CONIN", "CON[Iİı]N")
        ))
        .unwrap()
    });
    !path.chars().any(|c| WINDOWS_BAD.contains(c))
        && path
            .split('/')
            .all(|part| !part.ends_with(['.', ' ']) && !DEVICE.is_match(part))
}

#[pyfunction]
pub fn portable_entries<'py>(
    entries: &Dict<'py>,
    platform: &str,
    source_platform: &str,
) -> PyResult<Dict<'py>> {
    let windows = platform == "win32";
    if windows || source_platform == "win32" {
        let folded = PySet::empty(entries.py())?;
        let skip = skipped(entries.py())?;
        for (path, item) in entries {
            let kind = item.get_item(0)?;
            if windows {
                if kind.eq("link")? || !windows_name(&path.cast::<PyString>()?.to_string_lossy()) {
                    entries.set_item(&path, &skip)?;
                    continue;
                }
                if !kind.eq("skip")? {
                    let key = path.call_method0("casefold")?;
                    if folded.contains(&key)? {
                        return Err(PyValueError::new_err("conflict"));
                    }
                    folded.add(key)?;
                }
            }
            if kind.eq("file")? {
                let updated = item.cast::<PyList>()?.get_slice(0, 3);
                updated.append(windows.then_some(0))?;
                entries.set_item(path, updated)?;
            }
        }
    }
    Ok(entries.clone())
}

fn fold(py: Python<'_>, s: &str, windows: bool) -> PyResult<String> {
    if !windows {
        Ok(s.to_owned())
    } else if s.is_ascii() {
        Ok(s.to_ascii_lowercase())
    } else {
        PyString::new(py, s).call_method0("casefold")?.extract()
    }
}

struct Pattern {
    name: String,
    nested: bool,
    parts: Vec<String>,
}

impl Pattern {
    fn matches(&self, parts: &[&str], matcher: &Value<'_>) -> PyResult<bool> {
        let Some(start) = parts.len().checked_sub(self.parts.len()) else {
            return Ok(false);
        };
        if !self.nested && start != 0 {
            return Ok(false);
        }
        for (part, pattern) in parts[start..].iter().zip(&self.parts) {
            if pattern.contains(['*', '?', '[']) {
                if !matcher.call1((*part, pattern))?.is_truthy()? {
                    return Ok(false);
                }
            } else if part != pattern {
                return Ok(false);
            }
        }
        Ok(true)
    }
}

struct PathInfo {
    name: String,
    folded: String,
    file: bool,
}

fn excluded<'a>(
    matcher: &Value<'_>,
    paths: &'a [PathInfo],
    (exact, patterns): Policy,
    windows: bool,
) -> PyResult<(BTreeSet<&'a str>, BTreeSet<String>)> {
    let mut unused: BTreeSet<_> = exact.iter().chain(&patterns).cloned().collect();
    let exact: HashSet<_> = exact.into_iter().collect();
    let patterns = patterns
        .into_iter()
        .map(|name| {
            let s = fold(matcher.py(), &name, windows)?;
            Ok(Pattern {
                name,
                nested: s.starts_with("**/"),
                parts: s
                    .strip_prefix("**/")
                    .unwrap_or(&s)
                    .split('/')
                    .map(str::to_owned)
                    .collect(),
            })
        })
        .collect::<PyResult<Vec<_>>>()?;
    let mut ignored = HashSet::new();
    let mut files = BTreeSet::new();
    for path in paths {
        let name = path.name.as_str();
        let mut hit = exact.contains(name);
        if hit {
            unused.remove(name);
        }
        let parts: Vec<_> = path.folded.split('/').collect();
        if !parts[0].eq_ignore_ascii_case(".git") {
            for pattern in &patterns {
                if pattern.matches(&parts, matcher)? {
                    unused.remove(&pattern.name);
                    hit = true;
                }
            }
        }
        if hit
            || name
                .rsplit_once('/')
                .is_some_and(|(p, _)| ignored.contains(p))
        {
            ignored.insert(name);
            if path.file {
                files.insert(name);
            }
        }
    }
    Ok((files, unused))
}

#[pyfunction]
pub fn preview_exclusions<'py>(
    entries: &Dict<'py>,
    prior: Policy,
    proposed: Policy,
    windows: bool,
) -> PyResult<Dict<'py>> {
    let py = entries.py();
    let matcher = py.import("fnmatch")?.getattr("fnmatchcase")?;
    let mut paths = Vec::with_capacity(entries.len());
    for (key, value) in entries {
        let name = key.extract::<String>()?;
        let kind = value.get_item(0)?;
        paths.push(PathInfo {
            folded: fold(py, &name, windows)?,
            name,
            file: !kind.eq("dir")? && !kind.eq("skip")?,
        });
    }
    paths.sort_unstable_by(|a, b| a.name.cmp(&b.name));
    let (old, _) = excluded(&matcher, &paths, prior, windows)?;
    let (new, unused) = excluded(&matcher, &paths, proposed, windows)?;
    let added = new.difference(&old);
    let restored = old.difference(&new);
    Ok(obj!(py,
        "added" => added.clone().count(),
        "returned" => restored.clone().count(),
        "unused" => Vec::from_iter(unused),
        "examples" => added.take(4).copied().collect::<Vec<_>>(),
        "restored" => restored.take(4).copied().collect::<Vec<_>>(),
    ))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn windows_components() {
        for name in [
            "Com¹.log",
            "test/a:",
            "x./x",
            "folder/aux .c",
            "a/Nul",
            "test/x?",
        ] {
            assert!(!windows_name(name));
        }
        assert!(windows_name("окно/auxiliary.c"));
    }
}
