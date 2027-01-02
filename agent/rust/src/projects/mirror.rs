//! Идентичность копий, исключения путей и проверки перед записью зеркала.
//! Удаление, замена и откат выполняются на машине после повторной сверки файлов.
use super::files::{natural, project_hash, text, valid_id, valid_path};
use crate::values::refused;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet, PyString, PyTuple};
use regex::Regex;
use std::collections::HashSet;
use std::sync::LazyLock;

#[pyfunction]
fn mirror_repositories(value: &Bound<'_, PyAny>) -> bool {
    value.cast::<PyList>().is_ok_and(|list| {
        list.len() <= 16
            && list
                .iter()
                .all(|v| text(&v).is_some_and(|s| valid_id(s, 64)))
    })
}

#[pyfunction]
fn mirror_urls(raw: &[u8]) -> Vec<String> {
    raw.split(|&b| b == 0)
        .filter_map(|row| {
            let (key, value) = row.split_at(row.iter().position(|&b| b == b'\n')?);
            matches!(key, b"remote.origin.url" | b"remote.github.url")
                .then(|| String::from_utf8_lossy(&value[1..]).into_owned())
        })
        .collect()
}

#[pyfunction]
fn mirror_url(raw: &str) -> Option<String> {
    if raw.is_empty()
        || raw.chars().count() > 4096
        || raw
            .chars()
            .any(|c| c < ' ' || c.is_whitespace() || c == '\\')
    {
        return None;
    }
    if raw.contains("://") {
        return Some(raw.into());
    }
    static SCP: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"^(?:[^@/:]+@)?([A-Za-z0-9.-]{2,}):([^/].*)$").unwrap());
    let scp = SCP.captures(raw)?;
    Some(format!("ssh://{}/{}", &scp[1], &scp[2]))
}

#[pyfunction]
fn mirror_identity<'py>(
    py: Python<'py>,
    scheme: &str,
    host: Option<&str>,
    port: Option<u16>,
    path: &str,
) -> PyResult<Option<Bound<'py, PyList>>> {
    let Some(host) = host.filter(|s| !s.is_empty()) else {
        return Ok(None);
    };
    let default = match scheme {
        "http" => 80,
        "https" => 443,
        "ssh" => 22,
        "git" => 9418,
        _ => return Ok(None),
    };
    let path = path.trim_matches('/');
    let path = path.strip_suffix(".git").unwrap_or(path);
    if path.split('/').any(|p| matches!(p, "" | "." | "..")) || path.chars().any(|c| c < ' ') {
        return Ok(None);
    }
    let hostname = host.trim_end_matches('.');
    let result = PyList::empty(py);
    result.append(hostname)?;
    result.append(port.filter(|&n| n != default))?;
    if hostname == "github.com" {
        result.append(PyString::new(py, path).call_method0("casefold")?)?;
    } else {
        result.append(path)?;
    }
    Ok(Some(result))
}

#[pyfunction]
fn mirror_exclusions(
    values: &Bound<'_, PyAny>,
    patterns: bool,
    max_entries: usize,
    windows: bool,
    max_path: usize,
    uploads: &Bound<'_, PySet>,
) -> PyResult<bool> {
    let Ok(items) = values.cast::<PyList>() else {
        return Ok(false);
    };
    if items.len() > max_entries {
        return Ok(false);
    }
    for value in items {
        let Some(s) = text(&value) else {
            return Ok(false);
        };
        if patterns {
            let plain = s.strip_prefix("**/").unwrap_or(s);
            if s.contains(['[', ']', ':'])
                || s.chars().count() > max_path
                || plain.contains("**")
                || !valid_path(&plain.replace(['*', '?'], "x"), windows, max_path, uploads)?
            {
                return Ok(false);
            }
        } else if s.split('/').next() == Some(".git") || !valid_path(s, windows, max_path, uploads)?
        {
            return Ok(false);
        }
    }
    Ok(true)
}

// «*» и «?» ограничены одной частью пути. Повторный поиск нужен только от последней «*».
fn wildcard(value: &[char], pattern: &[char]) -> bool {
    let (mut i, mut j) = (0, 0);
    let mut star = None;
    while i < value.len() {
        match pattern.get(j) {
            Some('*') => {
                j += 1;
                star = Some((i, j));
            }
            Some(&c) if c == '?' || c == value[i] => {
                i += 1;
                j += 1;
            }
            _ => {
                let Some((start, next)) = star else {
                    return false;
                };
                i = start + 1;
                j = next;
                star = Some((i, j));
            }
        }
    }
    pattern[j..].iter().all(|&c| c == '*')
}

struct Pattern {
    anywhere: bool,
    parts: Vec<Vec<char>>,
}

impl Pattern {
    fn new(pattern: &str) -> Self {
        let plain = pattern.strip_prefix("**/");
        Self {
            anywhere: plain.is_some(),
            parts: plain
                .unwrap_or(pattern)
                .split('/')
                .map(|s| s.chars().collect())
                .collect(),
        }
    }

    fn matches(&self, parts: &[Vec<char>]) -> bool {
        let Some(skip) = parts.len().checked_sub(self.parts.len()) else {
            return false;
        };
        (self.anywhere || skip == 0)
            && parts[skip..]
                .iter()
                .zip(&self.parts)
                .all(|(s, pat)| wildcard(s, pat))
    }
}

fn fold(py: Python<'_>, s: &str, windows: bool) -> PyResult<String> {
    if !windows {
        Ok(s.into())
    } else if s.is_ascii() {
        Ok(s.to_ascii_lowercase())
    } else {
        PyString::new(py, s).call_method0("casefold")?.extract()
    }
}

#[pyclass(frozen)]
struct MirrorRules {
    exact: HashSet<String>,
    patterns: Vec<Pattern>,
    windows: bool,
}

#[pymethods]
impl MirrorRules {
    #[new]
    fn new(
        py: Python<'_>,
        exact: HashSet<String>,
        patterns: Vec<String>,
        windows: bool,
    ) -> PyResult<Self> {
        let mut compiled = Vec::new();
        for pattern in patterns {
            compiled.push(Pattern::new(&fold(py, &pattern, windows)?));
        }
        Ok(Self {
            exact,
            patterns: compiled,
            windows,
        })
    }

    fn excluded(&self, py: Python<'_>, path: &str) -> PyResult<bool> {
        if self.exact.contains(path) {
            return Ok(true);
        }
        if self.patterns.is_empty()
            || path
                .split('/')
                .next()
                .is_some_and(|s| s.eq_ignore_ascii_case(".git"))
        {
            return Ok(false);
        }
        let name = fold(py, path, self.windows)?;
        let parts: Vec<Vec<char>> = name.split('/').map(|p| p.chars().collect()).collect();
        Ok(self.patterns.iter().any(|pat| pat.matches(&parts)))
    }

    fn permitted(
        &self,
        path: &str,
        before: &Bound<'_, PyDict>,
        skipped: &Bound<'_, PyList>,
    ) -> PyResult<bool> {
        let mut current = path;
        loop {
            if self.excluded(before.py(), current)? {
                return Ok(false);
            }
            if let Some(item) = before.get_item(current)?
                && item.eq(skipped)?
            {
                return Ok(false);
            }
            let Some((parent, _)) = current.rsplit_once('/') else {
                return Ok(true);
            };
            current = parent;
        }
    }

    /// До изменения дерева проверяем каждый затронутый путь и фиксируем порядок.
    /// При удалении потомки идут первыми. При создании первыми идут родители.
    fn plan<'py>(
        &self,
        before: &Bound<'py, PyDict>,
        updates: &Bound<'py, PyDict>,
        remove: &Bound<'py, PyAny>,
        parts: &Bound<'py, PyAny>,
        directory: &Bound<'py, PyList>,
        skipped: &Bound<'py, PyList>,
    ) -> PyResult<Bound<'py, PyDict>> {
        let py = before.py();
        let invalid = || refused(py, "invalid", "");
        let staged = PyList::empty(py);
        let mut changes = Vec::new();
        for (path, entry) in updates {
            if !parts.call1((&path,))?.is_truthy()? {
                return Err(invalid());
            }
            let name: String = path.extract()?;
            if !self.permitted(&name, before, skipped)? {
                return Err(invalid());
            }
            let kind = entry.get_item(0)?;
            let previous = before.get_item(&path)?;
            let is_dir = entry.eq(directory)?;
            if kind.eq("file")? {
                // На POSIX исполняемый файл сохраняет прежний режим, если он уже исполнялся.
                let mode = if self.windows || !entry.get_item(3)?.is_truthy()? {
                    None
                } else if let Some(old) = &previous
                    && old.get_item(0)?.eq("file")?
                    && old.get_item(3)?.is_truthy()?
                {
                    Some("inherit")
                } else {
                    Some("create")
                };
                staged.append((&path, project_hash(py, name.as_bytes()), mode))?;
            } else if !is_dir && !kind.eq("link")? {
                return Err(invalid());
            }
            let depth = name.bytes().filter(|&b| b == b'/').count();
            changes.push(((!is_dir, depth), name, previous.is_some()));
        }
        let mut removals = Vec::new();
        for path in remove.try_iter()? {
            let path = path?;
            if !parts.call1((&path,))?.is_truthy()?
                || before.get_item(&path)?.ok_or_else(invalid)?.eq(skipped)?
            {
                return Err(invalid());
            }
            removals.push(path.extract::<String>()?);
        }
        removals
            .sort_by_cached_key(|s| std::cmp::Reverse(s.bytes().filter(|&b| b == b'/').count()));
        let removed: HashSet<_> = removals.iter().map(String::as_str).collect();
        changes.sort_by_key(|(key, _, _)| *key);
        let writes = PyList::empty(py);
        for (_, name, existed) in changes {
            let save = existed && !removed.contains(name.as_str());
            writes.append((name, save))?;
        }
        // Сверяем в конце и прежние ссылки, чьё назначение могло измениться.
        let links = PyDict::new(py);
        for (key, entry) in before {
            if entry.get_item(0)?.eq("link")?
                && !updates.contains(&key)?
                && !text(&key).is_some_and(|s| removed.contains(s))
            {
                links.set_item(key, entry)?;
            }
        }
        for (key, entry) in updates {
            if entry.get_item(0)?.eq("link")? {
                links.set_item(key, entry)?;
            }
        }
        Ok(row!(py, "files"=>staged, "removals"=>removals, "writes"=>writes, "links"=>links))
    }
}

#[pyfunction]
fn mirror_reads(reads: &Bound<'_, PyAny>, mut remaining: u64) -> PyResult<bool> {
    let Ok(items) = reads.cast::<PyList>() else {
        return Ok(false);
    };
    if items.len() > 128 {
        return Ok(false);
    }
    for row in items {
        if !(row.is_instance_of::<PyList>() || row.is_instance_of::<PyTuple>())
            || row.len()? != 3
            || natural(&row.get_item(1)?).is_none()
        {
            return Ok(false);
        }
        let Some(count) = natural(&row.get_item(2)?) else {
            return Ok(false);
        };
        let Some(left) = remaining.checked_sub(count) else {
            return Ok(false);
        };
        remaining = left;
    }
    Ok(true)
}

#[pyfunction]
fn mirror_chunks<'py>(
    chunks: &Bound<'py, PyAny>,
    mut remaining: usize,
    parts: &Bound<'py, PyAny>,
    decode: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyList>> {
    let py = chunks.py();
    let invalid = || refused(py, "invalid", "");
    let chunks = chunks.cast::<PyList>().map_err(|_| invalid())?;
    if chunks.is_empty() || chunks.len() > 128 {
        return Err(invalid());
    }
    let output = PyList::empty(py);
    let kwargs = row!(py, "validate"=>true);
    for chunk in chunks {
        if !(chunk.is_instance_of::<PyList>() || chunk.is_instance_of::<PyTuple>())
            || chunk.len()? != 3
        {
            return Err(invalid());
        }
        let path = chunk.get_item(0)?;
        let offset = natural(&chunk.get_item(1)?).ok_or_else(invalid)?;
        let data = chunk.get_item(2)?;
        if !parts.call1((&path,))?.is_truthy()? || !data.is_instance_of::<PyString>() {
            return Err(invalid());
        }
        let bytes = decode.call((data,), Some(&kwargs))?;
        remaining = remaining
            .checked_sub(bytes.len()?)
            .ok_or_else(|| refused(py, "too_large", ""))?;
        let key = project_hash(py, text(&path).ok_or_else(invalid)?.as_bytes());
        output.append((key, if offset == 0 { "xb" } else { "r+b" }, offset, bytes))?;
    }
    Ok(output)
}

#[pyfunction]
fn sqlite_journals(names: &Bound<'_, PySet>) -> PyResult<Vec<(String, String, bool)>> {
    let mut candidates = Vec::new();
    for item in names {
        let Some(name) = text(&item) else {
            continue;
        };
        for suffix in ["-wal", "-shm", "-journal"] {
            if let Some(base) = name.strip_suffix(suffix)
                && !base.is_empty()
                && names.contains(base)?
            {
                candidates.push((name.into(), base.into(), suffix != "-shm"));
            }
        }
    }
    Ok(candidates)
}

pub(super) fn register(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_class::<MirrorRules>()?;
    module.add_function(wrap_pyfunction!(mirror_repositories, module)?)?;
    module.add_function(wrap_pyfunction!(mirror_urls, module)?)?;
    module.add_function(wrap_pyfunction!(mirror_url, module)?)?;
    module.add_function(wrap_pyfunction!(mirror_identity, module)?)?;
    module.add_function(wrap_pyfunction!(mirror_exclusions, module)?)?;
    module.add_function(wrap_pyfunction!(mirror_reads, module)?)?;
    module.add_function(wrap_pyfunction!(mirror_chunks, module)?)?;
    module.add_function(wrap_pyfunction!(sqlite_journals, module)?)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn path_masks_do_not_cross_separators() {
        let parts = |s: &str| {
            s.split('/')
                .map(|v| v.chars().collect::<Vec<_>>())
                .collect::<Vec<_>>()
        };
        let rule = Pattern::new("**/папка/a*?c.*");
        assert!(rule.matches(&parts("папка/aяc.txt")));
        assert!(rule.matches(&parts("src/папка/a.ccc.rs")));
        assert!(!rule.matches(&parts("папка/ac.txt")));
        assert!(!rule.matches(&parts("папка/a/dc.txt")));
        assert!(!Pattern::new("*.tmp").matches(&parts("logs/1.tmp")));
    }
}
