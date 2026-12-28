//! Планирование синхронизации по уже проверенным манифестам. Ввод-вывод остаётся в мосте.
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};
use std::collections::{HashMap, HashSet, VecDeque};

type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;

#[derive(Clone, PartialEq, Eq)]
struct Entry {
    kind: String,
    value: String,
    size: u64,
    mode: Option<u8>,
}
impl Entry {
    fn read(value: &Bound<'_, PyAny>) -> PyResult<Self> {
        let kind = value.get_item(0)?.extract::<String>()?;
        let size = if kind == "file" {
            value.get_item(2)?.extract()?
        } else {
            0
        };
        let mode = if kind == "file" || kind == "link" {
            value.get_item(3)?.extract()?
        } else {
            Some(0)
        };
        Ok(Self {
            kind,
            value: value.get_item(1)?.extract()?,
            size,
            mode,
        })
    }
    fn python<'py>(&self, py: Python<'py>) -> PyResult<List<'py>> {
        let out = PyList::empty(py);
        out.append(&self.kind)?;
        out.append(&self.value)?;
        out.append(self.size)?;
        out.append(self.mode)?;
        Ok(out)
    }
    fn adjusted(&self, old: Option<&Self>) -> Self {
        let mut new = self.clone();
        if self.kind == "file" && self.mode.is_none() {
            new.mode = old.filter(|o| o.kind == "file").map_or(Some(0), |o| o.mode);
        }
        new
    }
    fn held(&self, new: Option<&Self>, versions: &Bound<'_, PyAny>) -> PyResult<bool> {
        if self.kind == "skip" {
            return Ok(false);
        }
        if versions.contains((&self.kind, &self.value, self.size, self.mode))? {
            return Ok(true);
        }
        // Если источник сохраняет режим POSIX, совпадения содержимого достаточно.
        if self.kind == "file" && new.is_some_and(|n| n.kind == "file" && n.mode == self.mode) {
            for e in versions.try_iter()? {
                let e = e?;
                if e.get_item(0)?.eq(&self.kind)?
                    && e.get_item(1)?.eq(&self.value)?
                    && e.get_item(2)?.eq(self.size)?
                {
                    return Ok(true);
                }
            }
        }
        Ok(false)
    }
}

fn ancestors(path: &str) -> impl Iterator<Item = &str> {
    path.rmatch_indices('/').map(move |(i, _)| &path[..i])
}

fn unsafe_link(path: &str, target: &str, merged: &HashMap<String, String>) -> bool {
    if target.starts_with('/') {
        return true;
    }
    let mut base = path.split('/').collect::<Vec<_>>();
    base.pop();
    let mut parts = target.split('/').collect::<VecDeque<_>>();
    let mut hops = 0;
    while let Some(part) = parts.pop_front() {
        match part {
            "" | "." => continue,
            ".." => {
                if base.pop().is_none() {
                    return true;
                }
            }
            _ => {
                base.push(part);
                if let Some(link) = merged.get(&base.join("/")) {
                    hops += 1;
                    if hops > 40 || link.starts_with('/') {
                        return true;
                    }
                    base.pop();
                    for sub in link.rsplit('/') {
                        parts.push_front(sub);
                    }
                }
            }
        }
    }
    false
}

fn ignored_paths(
    py: Python<'_>,
    source: &Dict<'_>,
    target: &Dict<'_>,
) -> PyResult<(HashSet<String>, HashSet<String>)> {
    let mut ignored = HashSet::new();
    let mut links = HashMap::new();
    for (path, entry) in source.iter() {
        match entry.get_item(0)?.extract::<&str>()? {
            "skip" => {
                ignored.insert(path.extract::<String>()?);
            }
            "link" => {
                links.insert(
                    path.extract::<String>()?,
                    entry.get_item(1)?.extract::<String>()?,
                );
            }
            _ => {}
        }
    }
    for (path, entry) in target.iter() {
        let kind = entry.get_item(0)?;
        if kind.eq("skip")? {
            let path = path.extract::<String>()?;
            links.remove(&path);
            ignored.insert(path);
        } else if kind.eq("link")? && ignored.contains(path.extract::<&str>()?) {
            links.insert(path.extract()?, entry.get_item(1)?.extract()?);
        }
    }
    py.detach(|| {
        for (path, link) in &links {
            if unsafe_link(path, link, &links) {
                ignored.insert(path.clone());
            }
        }
    });
    let mut protected = HashSet::new();
    for path in &ignored {
        if target.contains(path)? {
            protected.extend(ancestors(path).map(str::to_owned));
        }
    }
    Ok((ignored, protected))
}

type Plan<'py> = (Dict<'py>, Vec<String>, List<'py>, usize, usize);

#[pyfunction]
pub fn mirror_plan<'py>(
    py: Python<'py>,
    source: &Dict<'py>,
    destination: &Dict<'py>,
    baseline: &Dict<'py>,
    windows: bool,
    held: &Dict<'py>,
    revised: &Bound<'py, PyAny>,
) -> PyResult<Plan<'py>> {
    let (ignored, protected) = ignored_paths(py, source, destination)?;
    // Одинаковое поддерево тоже попадает в отчёт, если пропущен один из его родителей.
    let mut paths = Vec::<String>::new();
    for (path, item) in source.iter() {
        if ignored.is_empty() {
            if let Some(old) = destination.get_item(&path)? {
                if old.eq(&item)? {
                    continue;
                }
            }
        }
        paths.push(path.extract()?);
    }
    for (path, _) in destination.iter() {
        if !source.contains(&path)? {
            paths.push(path.extract()?);
        }
    }
    py.detach(|| paths.sort_unstable());
    let updates = PyDict::new(py);
    let mut remove = vec![];
    let changes = PyList::empty(py);
    let mut conflicts = 0;
    let mut skipped = 0;
    for s in &paths {
        let path = s.as_str();
        let original = destination.get_item(path)?;
        let entry = original.as_ref().map(Entry::read).transpose()?;
        let old = entry.as_ref();
        let new = source
            .get_item(path)?
            .as_ref()
            .map(Entry::read)
            .transpose()?
            .map(|e| e.adjusted(old));
        if ignored.contains(path)
            || ancestors(path).any(|s| ignored.contains(s))
            || protected.contains(path) && !new.as_ref().is_some_and(|e| e.kind == "dir")
        {
            skipped += 1;
            let row = PyList::new(py, [path, "skipped"])?;
            row.append(false)?;
            changes.append(row)?;
            continue;
        }
        if old == new.as_ref() {
            continue;
        }
        if let Some(e) = &new {
            updates.set_item(path, e.python(py)?)?;
        }
        let delete = old.is_some_and(|o| new.as_ref().is_none_or(|n| o.kind != n.kind));
        if delete {
            remove.push(path.to_owned());
        }
        let mut conflict = revised.contains(path)?;
        if !conflict {
            conflict = match (original, baseline.get_item(path)?) {
                (None, None) => false,
                (Some(o), Some(v)) => !o.eq(v)?,
                _ => true,
            };
            if conflict {
                if let (Some(o), Some(versions)) = (old, held.get_item(path)?) {
                    conflict = !o.held(new.as_ref(), &versions)?;
                }
            }
        }
        conflicts += usize::from(conflict);
        let text = old
            .into_iter()
            .chain(new.iter())
            .all(|e| e.kind == "file" && e.size <= 128 * 1024);
        let keepable = old.is_some_and(|o| o.kind == "file");
        let kind = if new.is_none() {
            "removed"
        } else if old.is_none() {
            "added"
        } else {
            "changed"
        };
        let row = PyList::new(py, [path, kind])?;
        for flag in [conflict, text, keepable, delete] {
            row.append(flag)?;
        }
        if windows {
            let folded = PyString::new(py, path).call_method0("casefold")?;
            if !folded.eq(path)? {
                row.append(folded)?;
            }
        }
        changes.append(row)?;
    }
    Ok((updates, remove, changes, conflicts, skipped))
}

#[pyfunction]
pub fn source_state<'py>(
    py: Python<'py>,
    raw: &Dict<'py>,
    previous: &Dict<'py>,
    pending: &Bound<'py, PyAny>,
) -> PyResult<Dict<'py>> {
    let result = PyDict::new(py);
    for (path, item) in raw.iter() {
        if !pending.contains(&path)? {
            result.set_item(path, item)?;
        }
    }
    for path in pending.try_iter()? {
        let path = path?;
        if let Some(entry) = previous.get_item(&path)? {
            result.set_item(path, entry)?;
        }
    }
    Ok(result)
}

#[pyfunction]
pub fn next_baseline<'py>(
    py: Python<'py>,
    source: &Dict<'py>,
    current: &Dict<'py>,
    previous: &Dict<'py>,
    updates: &Dict<'py>,
    remove: Vec<String>,
) -> PyResult<Dict<'py>> {
    let confirmed = PyDict::new(py);
    for (path, entry) in previous.iter() {
        if source.contains(&path)? || current.contains(&path)? {
            confirmed.set_item(path, entry)?;
        }
    }
    for (path, entry) in current.iter() {
        let old = Entry::read(&entry)?;
        if old.kind == "skip" {
            continue;
        }
        if let Some(new) = source.get_item(&path)? {
            if Entry::read(&new)?.adjusted(Some(&old)) == old {
                confirmed.set_item(path, entry)?;
            }
        }
    }
    for path in remove {
        if confirmed.contains(&path)? {
            confirmed.del_item(path)?;
        }
    }
    confirmed.update(updates.as_mapping())?;
    Ok(confirmed)
}

#[pyfunction]
pub fn mirror_selection<'py>(
    py: Python<'py>,
    changes: &List<'py>,
    indices: Vec<usize>,
    overwrite: bool,
    updates: &Dict<'py>,
    remove: Vec<String>,
) -> PyResult<(Dict<'py>, Vec<String>)> {
    let mut keys = HashMap::<String, String>::new();
    for row in changes.iter() {
        if row.len()? > 6 {
            keys.insert(row.get_item(0)?.extract()?, row.get_item(6)?.extract()?);
        }
    }
    let key = |s: String| keys.get(&s).cloned().unwrap_or(s);
    let mut keep = HashSet::new();
    for i in indices {
        if i >= changes.len() {
            return Err(PyValueError::new_err("keep"));
        }
        let row = changes.get_item(i)?;
        if row.len()? < 5 || !row.get_item(4)?.is_truthy()? {
            return Err(PyValueError::new_err("keep"));
        }
        keep.insert(key(row.get_item(0)?.extract()?));
    }
    let protected: HashSet<_> = keep.iter().flat_map(|s| ancestors(s)).collect();
    let apply = |s: String| {
        let path = key(s);
        !keep.contains(&path)
            && !protected.contains(path.as_str())
            && !ancestors(&path).any(|p| keep.contains(p))
    };
    if !overwrite {
        for change in changes.iter() {
            if change.get_item(2)?.is_truthy()? && apply(change.get_item(0)?.extract()?) {
                return Err(PyValueError::new_err("conflict"));
            }
        }
    }
    if keep.is_empty() {
        return Ok((updates.clone(), remove));
    }
    let selected = PyDict::new(py);
    for (path, entry) in updates.iter() {
        if apply(path.extract()?) {
            selected.set_item(path, entry)?;
        }
    }
    let remove = remove
        .into_iter()
        .filter(|s| apply(s.clone()))
        .collect::<Vec<_>>();
    if selected.is_empty() && remove.is_empty() {
        return Err(PyValueError::new_err("empty"));
    }
    Ok((selected, remove))
}

// Пакеты формируются по требованию. Размер файла может быть больше памяти процесса.
#[pyclass(module = "studio_native._core")]
pub struct MirrorBatches {
    files: VecDeque<(String, u64)>,
    chunk: u64,
    offset: u64,
}

#[pymethods]
impl MirrorBatches {
    #[new]
    pub(super) fn new(updates: &Dict<'_>, chunk: u64) -> PyResult<Self> {
        if chunk == 0 {
            return Err(PyValueError::new_err("chunk"));
        }
        let mut files = VecDeque::new();
        for (path, entry) in updates.iter() {
            if entry.get_item(0)?.eq("file")? {
                files.push_back((path.extract()?, entry.get_item(2)?.extract()?));
            }
        }
        Ok(Self {
            files,
            chunk,
            offset: 0,
        })
    }

    fn __iter__(slf: PyRef<'_, Self>) -> PyRef<'_, Self> {
        slf
    }

    pub(super) fn __next__<'py>(&mut self, py: Python<'py>) -> PyResult<Option<List<'py>>> {
        if self.files.is_empty() {
            return Ok(None);
        }
        let mut left = self.chunk;
        let batch = PyList::empty(py);
        while left > 0 && batch.len() < 128 {
            let Some((path, size)) = self.files.front() else {
                break;
            };
            let count = left.min(size - self.offset);
            let item = PyList::empty(py);
            item.append(path)?;
            item.append(self.offset)?;
            item.append(count)?;
            batch.append(item)?;
            self.offset += count;
            left -= count;
            if self.offset == *size {
                self.files.pop_front();
                self.offset = 0;
            }
        }
        Ok(Some(batch))
    }
}

fn remember<'py>(
    py: Python<'py>,
    kept: &Dict<'py>,
    path: &Bound<'py, PyAny>,
    entry: &Bound<'py, PyAny>,
    limit: usize,
) -> PyResult<()> {
    if entry.get_item(0)?.eq("skip")? {
        return Ok(());
    }
    let next = entry.cast::<PyList>()?;
    let versions = PyList::empty(py);
    if let Some(previous) = kept.get_item(path)? {
        for v in previous.try_iter()? {
            let v = v?;
            if !v.eq(next)? {
                versions.append(v)?;
            }
        }
    }
    versions.append(next.get_slice(0, next.len()))?;
    kept.set_item(
        path,
        versions.get_slice(versions.len().saturating_sub(limit), versions.len()),
    )
}

#[pyfunction]
pub fn merge_versions<'py>(
    py: Python<'py>,
    kept: &Dict<'py>,
    items: &Dict<'py>,
    multiple: bool,
    limit: usize,
) -> PyResult<()> {
    for (path, entry) in items.iter() {
        if multiple {
            for version in entry.try_iter()? {
                remember(py, kept, &path, &version?, limit)?;
            }
        } else {
            remember(py, kept, &path, &entry, limit)?;
        }
    }
    Ok(())
}

#[pyfunction]
pub fn grown_versions<'py>(
    py: Python<'py>,
    kept: &Dict<'py>,
    previous: &Dict<'py>,
    current: &Dict<'py>,
    limit: usize,
) -> PyResult<Dict<'py>> {
    let next = kept.copy()?;
    merge_versions(py, &next, previous, false, limit)?;
    merge_versions(py, &next, current, false, limit)?;
    for path in next.keys().iter() {
        if !current.contains(&path)? {
            next.del_item(path)?;
        }
    }
    Ok(next)
}

#[pyfunction]
pub fn held_versions<'py>(
    py: Python<'py>,
    kept: &Dict<'py>,
    others: &Bound<'py, PyAny>,
) -> PyResult<Dict<'py>> {
    collect_versions(py, kept, others.try_iter()?)
}

pub(super) fn collect_versions<'py>(
    py: Python<'py>,
    kept: &Dict<'py>,
    others: impl Iterator<Item = PyResult<Bound<'py, PyAny>>>,
) -> PyResult<Dict<'py>> {
    use pyo3::types::PySet;
    let out = PyDict::new(py);
    let at = |path: &Bound<'py, PyAny>| -> PyResult<Bound<'py, PySet>> {
        if let Some(set) = out.get_item(path)? {
            return Ok(set.cast_into()?);
        }
        let set = PySet::empty(py)?;
        out.set_item(path, &set)?;
        Ok(set)
    };
    for (path, versions) in kept.iter() {
        let set = at(&path)?;
        for entry in versions.try_iter()? {
            set.add(entry?.cast::<PyList>()?.to_tuple())?;
        }
    }
    for tree in others {
        for (path, entry) in tree?.cast::<PyDict>()?.iter() {
            if !entry.get_item(0)?.eq("skip")? {
                at(&path)?.add(entry.cast::<PyList>()?.to_tuple())?;
            }
        }
    }
    Ok(out)
}
