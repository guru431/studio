//! Локальный Git и публичный граф коммитов. Ядро не запускает процессы и не работает с сетью.
use crate::values::field;
use pyo3::exceptions::{PyOSError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};
use regex::Regex;
use std::collections::{BTreeSet, HashMap, HashSet};
use std::sync::LazyLock;

fn invalid() -> PyErr {
    PyValueError::new_err("неверный ответ Git")
}

fn oid(value: &[u8]) -> bool {
    matches!(value.len(), 40 | 64) && value.iter().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
}

fn git_head(raw: &[u8]) -> Option<&str> {
    raw.split(|&b| b == 0).find_map(|s| {
        let hash = s.strip_prefix(b"# branch.oid ")?;
        if oid(hash) {
            std::str::from_utf8(hash).ok()
        } else {
            None
        }
    })
}

fn delta(raw: &[u8]) -> PyResult<(i64, i64)> {
    let mut fields = std::str::from_utf8(raw)
        .map_err(|_| invalid())?
        .split_ascii_whitespace();
    let mut next = || {
        fields
            .next()
            .and_then(|s| s.parse().ok())
            .ok_or_else(invalid)
    };
    let pair = (next()?, next()?);
    if fields.next().is_some() {
        return Err(invalid());
    }
    Ok(pair)
}

#[pyfunction]
fn git_parse<'py>(
    py: Python<'py>,
    raw: &[u8],
    originals: bool,
    limit: Option<usize>,
) -> PyResult<Bound<'py, PyDict>> {
    let state = PyDict::new(py);
    let files = PyList::empty(py);
    let (mut branch, mut upstream, mut ahead, mut behind) = (None, None, 0, 0);
    let mut records = raw.split(|&b| b == 0);
    while let Some(record) = records.next() {
        if let Some(name) = record.strip_prefix(b"# branch.head ") {
            branch = (name != b"(detached)").then(|| String::from_utf8_lossy(name));
        } else if let Some(name) = record.strip_prefix(b"# branch.upstream ") {
            upstream = Some(String::from_utf8_lossy(name));
        } else if let Some(ab) = record.strip_prefix(b"# branch.ab ") {
            let (a, b) = delta(ab)?;
            (ahead, behind) = (a.unsigned_abs(), b.unsigned_abs());
        } else {
            // Следующая запись типа 2 — исходный путь. Её нельзя принимать за статус
            // или заголовок даже при уже заполненном списке.
            let (count, original) = match record {
                [b'1', b' ', ..] => (8, None),
                [b'2', b' ', ..] => (9, Some(records.next().ok_or_else(invalid)?)),
                [b'u', b' ', ..] => (10, None),
                [b'?', b' ', ..] => (1, None),
                _ => continue,
            };
            if limit.is_some_and(|max| files.len() >= max) {
                state.set_item("truncated", true)?;
                continue;
            }
            let mut fields = record.splitn(count + 1, |&b| b == b' ');
            let row = PyDict::new(py);
            let path = match record[0] {
                b'?' => {
                    row.set_item("status", "??")?;
                    fields.nth(1)
                }
                b'u' => {
                    row.set_item("status", "U")?;
                    fields.nth(count)
                }
                _ => {
                    let status = std::str::from_utf8(fields.nth(1).ok_or_else(invalid)?)
                        .map_err(|_| invalid())?;
                    row.set_item("status", status.replace('.', ""))?;
                    fields.nth(count - 2)
                }
            };
            row.set_item("path", String::from_utf8_lossy(path.ok_or_else(invalid)?))?;
            if originals && let Some(old) = original {
                row.set_item("old_path", String::from_utf8_lossy(old))?;
            }
            files.append(row)?;
        }
    }
    state.set_item("branch", branch)?;
    state.set_item("upstream", upstream)?;
    state.set_item("ahead", ahead)?;
    state.set_item("behind", behind)?;
    state.set_item("files", files)?;
    Ok(state)
}

#[pyfunction]
fn git_filters(raw: &[u8]) -> Option<Vec<String>> {
    let mut fields = raw.split(|&b| b == 0);
    let mut names = BTreeSet::new();
    while let Some(scope) = fields.next() {
        if scope.is_empty() && fields.clone().next().is_none() {
            break;
        }
        let entry = fields.next()?;
        if !matches!(scope, b"local" | b"worktree") {
            continue;
        }
        let key = entry.split(|&b| b == b'\n').next()?;
        let key = std::str::from_utf8(key.strip_prefix(b"filter.")?).ok()?;
        let (name, field) = key.rsplit_once('.')?;
        if name.contains('=') || !matches!(field, "clean" | "smudge" | "process") {
            return None;
        }
        names.insert(name);
    }
    let mut flags = Vec::new();
    for name in names {
        for setting in ["clean=", "smudge=", "process=", "required=false"] {
            flags.push("-c".into());
            flags.push(format!("filter.{name}.{setting}"));
        }
    }
    Some(flags)
}

#[pyfunction]
fn git_blob<'a>(raw: &'a [u8], path: &str) -> PyResult<Option<&'a str>> {
    let Some(tab) = raw.iter().position(|&b| b == b'\t') else {
        return Ok(None);
    };
    let listed = &raw[tab + 1..];
    if tab == 0 || String::from_utf8_lossy(listed.strip_suffix(b"\0").unwrap_or(listed)) != path {
        return Ok(None);
    }
    let mut fields = raw[..tab]
        .split(|b| b.is_ascii_whitespace())
        .filter(|s| !s.is_empty());
    let (mode, kind, object) = (
        fields.next(),
        fields.next(),
        fields.next().ok_or_else(invalid)?,
    );
    if !matches!(mode, Some(b"100644" | b"100755"))
        || kind != Some(b"blob")
        || !oid(object)
        || fields.next().is_some()
    {
        return Err(invalid());
    }
    Ok(std::str::from_utf8(object).ok())
}

#[pyfunction]
fn git_worktrees(raw: &str) -> Vec<(&str, &str)> {
    let mut rows = Vec::new();
    let (mut path, mut branch) = (None, "");
    for field in raw.split('\0').chain([""]) {
        if field.is_empty() {
            if let Some(name) = path.take() {
                rows.push((name, branch));
            }
            branch = "";
        } else if let Some(name) = field.strip_prefix("worktree ") {
            path = Some(name);
        } else if let Some(name) = field.strip_prefix("branch ") {
            branch = name.strip_prefix("refs/heads/").unwrap_or(name);
        }
    }
    rows
}

#[pyfunction]
fn github_repository(raw: &str) -> Option<&str> {
    // Только имя репозитория без userinfo. В запрос не попадает ни ключ, ни адрес из конфига.
    static REPO: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(concat!(
            r"(?i-u)^(?:https://(?:(?u:[^/@]+)@)?github\.com/|git@github\.com:|ssh://git@github\.com/)",
            r"([a-z0-9_-]+/[a-z0-9_.-]+?)(?:\.git)?/?$"
        ))
        .unwrap()
    });
    let name = REPO.captures(raw)?.get(1)?.as_str();
    (!matches!(name.split_once('/')?.1, "." | "..")).then_some(name)
}

#[pyfunction]
fn github_refs(raw: &[u8]) -> PyResult<HashMap<&str, &str>> {
    let mut packet = raw
        .strip_prefix(b"001e# service=git-upload-pack\n0000")
        .ok_or_else(invalid)?;
    let mut refs = HashMap::new();
    loop {
        let (header, bytes) = packet.split_at_checked(4).ok_or_else(invalid)?;
        if !header.iter().all(u8::is_ascii_hexdigit) {
            return Err(invalid());
        }
        let size = usize::from_str_radix(std::str::from_utf8(header).map_err(|_| invalid())?, 16)
            .map_err(|_| invalid())?;
        if size == 0 && bytes.is_empty() {
            return Ok(refs);
        }
        let (line, rest) = bytes
            .split_at_checked(size.checked_sub(4).ok_or_else(invalid)?)
            .ok_or_else(invalid)?;
        packet = rest;
        let line = line.split(|&b| b == 0).next().ok_or_else(invalid)?;
        let line = std::str::from_utf8(line)
            .map_err(|_| invalid())?
            .trim_end_matches('\n');
        let (hash, name) = line.split_once(' ').ok_or_else(invalid)?;
        if !oid(hash.as_bytes()) {
            return Err(invalid());
        }
        refs.insert(name, hash);
    }
}

#[pyclass(frozen)]
struct PublicHistory {
    graph: HashMap<String, Vec<String>>,
    head: String,
    #[pyo3(get)]
    ids: Vec<String>,
}

fn commit(row: &Bound<'_, PyAny>) -> PyResult<String> {
    let hash: String = row
        .cast::<PyDict>()?
        .get_item("sha")?
        .ok_or_else(invalid)?
        .extract()?;
    if !oid(hash.as_bytes()) {
        return Err(invalid());
    }
    Ok(hash)
}

#[pymethods]
impl PublicHistory {
    #[new]
    fn new(
        rows: &Bound<'_, PyList>,
        head: String,
        page_max: usize,
        ids_max: usize,
    ) -> PyResult<Self> {
        if rows.is_empty() || rows.len() > page_max {
            return Err(invalid());
        }
        let mut graph = HashMap::new();
        let mut ids = BTreeSet::new();
        for row in rows {
            let hash = commit(&row)?;
            ids.insert(hash.clone());
            let mut parents = Vec::new();
            for parent in row.get_item("parents")?.cast::<PyList>()? {
                let parent = commit(&parent)?;
                ids.insert(parent.clone());
                parents.push(parent);
                if ids.len() > ids_max {
                    return Err(invalid());
                }
            }
            if ids.len() > ids_max || graph.insert(hash, parents).is_some() {
                return Err(invalid());
            }
        }
        if !graph.contains_key(&head) {
            return Err(invalid());
        }
        Ok(Self {
            graph,
            head,
            ids: ids.into_iter().collect(),
        })
    }

    /// На границе локальных и публичных коммитов при слиянии учитываем каждого предка единожды.
    fn boundary(&self, present: &str) -> Option<(Vec<&str>, usize)> {
        let known: HashSet<_> = present.split_whitespace().collect();
        let mut roots = BTreeSet::new();
        let mut remote = HashSet::new();
        let mut pending = vec![self.head.as_str()];
        while let Some(id) = pending.pop() {
            if known.contains(id) {
                roots.insert(id);
            } else if remote.insert(id) {
                pending.extend(self.graph.get(id)?.iter().map(String::as_str));
            }
        }
        Some((roots.into_iter().collect(), remote.len()))
    }
}

#[pyfunction]
fn git_distance(py: Python<'_>, ahead: i64, behind: i64) -> PyResult<Bound<'_, PyDict>> {
    let state = match (ahead, behind) {
        (0, 0) => "current",
        (0, _) => "behind",
        (_, 0) => "ahead",
        _ => "diverged",
    };
    let result = PyDict::new(py);
    result.set_item("state", state)?;
    result.set_item("ahead", ahead)?;
    result.set_item("behind", behind)?;
    Ok(result)
}

#[pyfunction]
fn git_counts<'py>(
    py: Python<'py>,
    raw: &[u8],
    remote_first: bool,
) -> PyResult<Bound<'py, PyDict>> {
    let (left, right) = delta(raw)?;
    if remote_first {
        git_distance(py, left, right)
    } else if left >= 0 && right >= 0 {
        git_distance(py, right, left)
    } else {
        Err(invalid())
    }
}

/// Вызывающий сохраняет ограничения gitinfo.run и проверку реального пути при каждом stat.
/// Ошибка после чтения статуса оставляет известные значения, включая ветку для сравнения.
#[pyfunction]
fn project_summary<'py>(
    project: &Bound<'py, PyAny>,
    journal: &Bound<'py, PyAny>,
    run: &Bound<'py, PyAny>,
    modified: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyDict>> {
    let py = project.py();
    let data = row!(py,
        "findings"=>journal.call1((project, "FINDINGS.md", "open"))?,
        "ideas"=>journal.call1((project,"IDEAS.md","proposed"))?,
        "changed"=>py.None(), "unpushed"=>py.None(), "modified"=>py.None(), "git"=>"error",
        "github"=>py.None(), "remotes"=>PyList::empty(py)
    );
    let local = || -> PyResult<()> {
        data.set_item(
            "modified",
            project.call_method0("stat")?.getattr("st_mtime")?,
        )?;
        // До первого запуска Git исключаем попадание в родительский репозиторий.
        if !project
            .call_method1("joinpath", (".git",))?
            .call_method0("exists")?
            .is_truthy()?
        {
            data.set_item("git", "not_git")?;
            return Ok(());
        }
        let status = run.call1((vec![
            "status",
            "--porcelain=v2",
            "--branch",
            "-z",
            "--untracked-files=all",
        ],))?;
        if status.is_none() {
            return Ok(());
        }
        let raw = status.extract::<&[u8]>()?;
        let state = git_parse(py, raw, false, None)?;
        let changes = field(&state, "files")?;
        data.set_item("git", "ok")?;
        data.set_item("changed", changes.len()?)?;
        data.set_item("modified", py.None())?;
        data.set_item("_revision", (field(&state, "branch")?, git_head(raw)))?;
        let commit = run.call1((vec!["log", "-1", "--format=%ct"],))?;
        if !commit.is_none() && commit.call_method0("strip")?.is_truthy()? {
            data.set_item(
                "modified",
                py.get_type::<pyo3::types::PyInt>().call1((commit,))?,
            )?;
        }
        for item in changes.cast::<PyList>()? {
            let time = modified.call1((item.get_item("path")?,))?;
            if !time.is_none() {
                let previous = field(&data, "modified")?;
                if previous.is_none() && time.lt(0)? {
                    data.set_item("modified", 0)?;
                } else if previous.is_none() || time.gt(previous)? {
                    data.set_item("modified", time)?;
                }
            }
        }
        if field(&state, "upstream")?.is_truthy()? {
            data.set_item("unpushed", field(&state, "ahead")?)?;
        } else if raw
            .split(|&b| b == 0)
            .any(|s| s == b"# branch.oid (initial)")
        {
            data.set_item("unpushed", 0)?;
        } else {
            let count = run.call1((vec!["rev-list", "--count", "HEAD", "--not", "--remotes"],))?;
            if !count.is_none() {
                data.set_item(
                    "unpushed",
                    py.get_type::<pyo3::types::PyInt>().call1((count,))?,
                )?;
            }
        }
        Ok(())
    };
    if let Err(error) = local()
        && !error.is_instance_of::<PyOSError>(py)
        && !error.is_instance_of::<PyValueError>(py)
        && !error.matches(py, py.import("subprocess")?.getattr("TimeoutExpired")?)?
    {
        return Err(error);
    }
    Ok(data)
}

pub(super) fn register(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_class::<PublicHistory>()?;
    module.add_function(wrap_pyfunction!(git_filters, module)?)?;
    module.add_function(wrap_pyfunction!(git_worktrees, module)?)?;
    module.add_function(wrap_pyfunction!(git_blob, module)?)?;
    module.add_function(wrap_pyfunction!(project_summary, module)?)?;
    module.add_function(wrap_pyfunction!(git_parse, module)?)?;
    module.add_function(wrap_pyfunction!(git_counts, module)?)?;
    module.add_function(wrap_pyfunction!(git_distance, module)?)?;
    module.add_function(wrap_pyfunction!(github_repository, module)?)?;
    module.add_function(wrap_pyfunction!(github_refs, module)?)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn check_confined_names() {
        assert_eq!(
            github_repository("https://user@github.com/org/repo.git"),
            Some("org/repo")
        );
        for invalid in [
            "https://github.com.evil.test/o/p",
            "git@github.com:name/..",
            "git@github.com:o/r?t",
        ] {
            assert_eq!(github_repository(invalid), None);
        }
    }

    #[test]
    fn worktrees_track_detached_names() {
        assert_eq!(
            git_worktrees("worktree x y\0branch refs/heads/a\0\0worktree z\0detached\0"),
            [("x y", "a"), ("z", "")]
        );
    }
}
