//! Поиск в проекте и чатах. Доступ к файлам и ожидание CLI остаются у адаптеров.
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyInt, PyList, PySlice, PyString};
use std::collections::HashSet;

#[pyclass]
struct FileWalk {
    pending: Vec<String>,
    ignored: HashSet<String>,
    private: HashSet<String>,
    dirs: usize,
    files: usize,
    #[pyo3(get)]
    complete: bool,
}

#[pymethods]
impl FileWalk {
    #[new]
    fn new(
        start: String,
        ignored: HashSet<String>,
        private: HashSet<String>,
        dirs: usize,
        files: usize,
    ) -> Self {
        Self {
            pending: vec![start],
            ignored,
            private,
            dirs,
            files,
            complete: true,
        }
    }

    fn next_directory(&mut self) -> Option<String> {
        if self.pending.is_empty() {
            return None;
        }
        if self.dirs == 0 || self.files == 0 {
            self.complete = false;
            return None;
        }
        self.dirs -= 1;
        self.pending.pop()
    }

    fn full(&self) -> bool {
        self.files == 0
    }

    fn directory(&mut self, path: String, name: &str) {
        if self.ignored.contains(name) {
            return;
        }
        if self.pending.len() < self.dirs {
            self.pending.push(path);
        } else {
            self.complete = false;
        }
    }

    fn file(&mut self, name: &str) -> bool {
        self.files = self.files.saturating_sub(1);
        !(self.private.contains(name)
            || name.starts_with(".env.")
                && !(name.ends_with(".example") || name.ends_with(".sample"))
            || [".pem", ".key", ".p12", ".pfx", ".local.ps1", ".local.py"]
                .iter()
                .any(|s| name.ends_with(s)))
    }
}

fn normalize<'py>(value: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyAny>> {
    value
        .str()?
        .call_method0("casefold")?
        .call_method1("replace", ("ё", "е"))
}

fn fold(py: Python<'_>, s: &str) -> PyResult<String> {
    if s.is_ascii() {
        Ok(s.to_ascii_lowercase())
    } else {
        normalize(PyString::new(py, s).as_any())?.extract()
    }
}

#[pyfunction]
fn suggest_paths<'py>(
    py: Python<'py>,
    paths: Vec<String>,
    query: &Bound<'py, PyString>,
    complete: bool,
    limit: Option<usize>,
) -> PyResult<Bound<'py, PyDict>> {
    let needle = normalize(query)?;
    // Пути протокола не содержат одиночных суррогатов. Невалидный запрос с ними не даёт совпадений.
    let mut keys = Vec::new();
    if let Ok(needle) = needle.extract::<String>() {
        let words: Vec<_> = needle.split_whitespace().collect();
        for path in paths {
            let name = fold(py, &path)?;
            if words.iter().all(|word| name.contains(word)) {
                let prefixed = name
                    .rsplit('/')
                    .next()
                    .is_some_and(|s| s.starts_with(&needle));
                keys.push(((!prefixed, path.chars().count(), name), path));
            }
        }
    }
    keys.sort_by(|a, b| a.0.cmp(&b.0));
    let out = PyDict::new(py);
    let max = limit.unwrap_or(keys.len());
    out.set_item("complete", complete)?;
    out.set_item("more", keys.len() > max)?;
    out.set_item(
        "items",
        PyList::new(py, keys.into_iter().take(max).map(|(_, p)| p))?,
    )?;
    Ok(out)
}

fn clip<'py>(value: &Bound<'py, PyAny>, max: isize) -> PyResult<Bound<'py, PyAny>> {
    value.get_item(PySlice::new(value.py(), 0, max, 1))
}

fn snippet<'py>(
    text: &Bound<'py, PyAny>,
    needle: &Bound<'py, PyAny>,
    width: usize,
) -> PyResult<Bound<'py, PyAny>> {
    let py = text.py();
    let flat =
        PyString::new(py, " ").call_method1("join", (text.str()?.call_method0("split")?,))?;
    let at = normalize(&flat)?
        .call_method1("find", (needle,))?
        .extract::<isize>()?
        .max(0);
    let start = (at - 65).max(0);
    let end = at + width as isize + 100;
    let mut excerpt = flat.get_item(PySlice::new(py, start, end, 1))?;
    if start > 0 {
        excerpt = PyString::new(py, "…").add(excerpt)?;
    }
    if end < flat.len()? as isize {
        excerpt = excerpt.add("…")?;
    }
    Ok(excerpt)
}

#[pyclass]
struct FileSearch {
    needle: Py<PyAny>,
    width: usize,
    maximum: usize,
    per_file: usize,
    hits: Py<PyList>,
    more: bool,
}

#[pymethods]
impl FileSearch {
    #[new]
    fn new(query: &Bound<'_, PyString>, maximum: usize, per_file: usize) -> PyResult<Self> {
        Ok(Self {
            needle: normalize(query)?.unbind(),
            width: query.len()?,
            maximum,
            per_file,
            hits: PyList::empty(query.py()).unbind(),
            more: false,
        })
    }

    fn add(&mut self, py: Python<'_>, path: &str, data: &[u8], limit: usize) -> PyResult<bool> {
        if data.len() > limit || data.contains(&0) {
            return Ok(false);
        }
        let Ok(text) = std::str::from_utf8(data) else {
            return Ok(false);
        };
        let needle = self.needle.bind(py);
        let Ok(wanted) = needle.cast::<PyString>()?.to_str() else {
            return Ok(false);
        };
        let search = fold(py, text)?;
        if !search.contains(wanted) {
            return Ok(false);
        }
        let hits = self.hits.bind(py);
        let start = hits.len();
        // Нумерация textarea учитывает только CR, LF и CRLF. Свёртка регистра не меняет разделители.
        let lines = text.replace("\r\n", "\n");
        let folded = search.replace("\r\n", "\n");
        let pairs = lines.split(['\n', '\r']).zip(folded.split(['\n', '\r']));
        for (index, (line, key)) in pairs.enumerate() {
            if !key.contains(wanted) {
                continue;
            }
            if hits.len() - start == self.per_file || hits.len() == self.maximum {
                self.more = true;
                break;
            }
            let item = PyDict::new(py);
            item.set_item("path", path)?;
            item.set_item("line", index + 1)?;
            item.set_item(
                "text",
                snippet(&PyString::new(py, line), needle, self.width)?,
            )?;
            hits.append(item)?;
        }
        Ok(self.more && hits.len() == self.maximum)
    }

    fn result<'py>(&self, py: Python<'py>, complete: bool) -> PyResult<Bound<'py, PyDict>> {
        let result = PyDict::new(py);
        result.set_item("items", self.hits.bind(py))?;
        result.set_item("complete", complete)?;
        result.set_item("more", self.more)?;
        Ok(result)
    }
}

#[pyclass]
struct HistorySearch {
    needle: Py<PyAny>,
    excerpt: Py<PyAny>,
    width: usize,
    maximum: usize,
    scanned: usize,
    complete: bool,
    matches: Py<PyList>,
    hits: Py<PyList>,
}

#[pymethods]
impl HistorySearch {
    #[new]
    fn new(query: &Bound<'_, PyString>, maximum: usize, complete: bool) -> PyResult<Self> {
        let py = query.py();
        Ok(Self {
            needle: normalize(&query.call_method0("strip")?)?.unbind(),
            excerpt: normalize(query)?.unbind(),
            width: query.len()?,
            maximum,
            complete,
            scanned: 0,
            matches: PyList::empty(py).unbind(),
            hits: PyList::empty(py).unbind(),
        })
    }

    fn full(&self) -> bool {
        self.scanned >= self.maximum
    }
    fn incomplete(&mut self) {
        self.complete = false;
    }

    fn page<'py>(
        &mut self,
        data: &Bound<'py, PyDict>,
        before: &Bound<'py, PyAny>,
    ) -> PyResult<Option<Bound<'py, PyAny>>> {
        let py = data.py();
        let Some(items) = data.get_item("items")? else {
            return Ok(None);
        };
        let found = self.matches.bind(py);
        for index in (0..items.len()?).rev() {
            let row = items.get_item(index)?.cast_into::<PyDict>()?;
            let Some(role) = row.get_item("role")? else {
                continue;
            };
            if !role.eq("user")? && !role.eq("assistant")? {
                continue;
            }
            self.scanned += 1;
            if found.len() < 3
                && let Some(text) = row.get_item("text")?
                && text.is_instance_of::<PyString>()
                && normalize(&text)?.contains(self.needle.bind(py))?
            {
                let snippet_row = PyDict::new(py);
                snippet_row.set_item("text", snippet(&text, self.excerpt.bind(py), self.width)?)?;
                snippet_row.set_item("role", role)?;
                let id = row.call_method1("get", ("id", ""))?.str()?;
                snippet_row.set_item("id", clip(id.as_any(), 100)?)?;
                found.append(snippet_row)?;
            }
            if self.full() {
                self.complete = false;
                break;
            }
        }
        let Some(start) = data.get_item("start")? else {
            return Ok(None);
        };
        if found.len() >= 3
            || items.is_empty()?
            || !start.is_instance_of::<PyInt>()
            || start.le(0)?
        {
            return Ok(None);
        }
        if !before.is_none() && start.ge(before)? {
            self.complete = false;
            return Ok(None);
        }
        Ok(Some(start))
    }

    fn finish_chat(&mut self, row: &Bound<'_, PyDict>) -> PyResult<()> {
        let py = row.py();
        let title = row.call_method1("get", ("title", ""))?;
        if !self.matches.bind(py).is_empty() || normalize(&title)?.contains(self.needle.bind(py))? {
            let hit = PyDict::new(py);
            hit.set_item("chat", row.get_item("chat")?)?;
            hit.set_item("engine", row.call_method1("get", ("engine", "claude"))?)?;
            hit.set_item("title", clip(&title, 200)?)?;
            hit.set_item("snippets", self.matches.bind(py))?;
            self.hits.bind(py).append(hit)?;
            self.matches = PyList::empty(py).unbind();
        }
        Ok(())
    }

    fn result<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let result = PyDict::new(py);
        result.set_item("items", self.hits.bind(py))?;
        result.set_item("scanned", self.scanned)?;
        result.set_item("complete", self.complete)?;
        Ok(result)
    }
}

pub(super) fn register(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_class::<FileWalk>()?;
    module.add_class::<FileSearch>()?;
    module.add_class::<HistorySearch>()?;
    module.add_function(wrap_pyfunction!(suggest_paths, module)?)
}
