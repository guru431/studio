//! Лексическая проверка пути до первого обращения к диску. Проверку realpath выполняет адаптер ОС.
use crate::values::{field, refused};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyInt, PyList, PySet, PyString, PyTuple};
use regex::Regex;
use sha2::{Digest, Sha256};
use std::sync::LazyLock;

pub(super) fn text<'a>(value: &'a Bound<'_, PyAny>) -> Option<&'a str> {
    value.cast::<PyString>().ok()?.to_str().ok()
}

fn valid_char(c: char) -> bool {
    c >= ' ' && c != '\x7f'
}

// Строки контракта сверяет сервер в тестах зеркала проекта.
const WINDOWS_DEVICE: &str =
    r"(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|COM[1-9¹²³]|LPT[1-9¹²³]) *(?:\..*)?";
const WINDOWS_BAD: &str = ":*?\"<>|";

fn device(part: &str) -> bool {
    // Как и у сервера, re.IGNORECASE сопоставляет I также с İ и ı.
    static DEVICE: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(&format!(
            "(?i)^{}$",
            WINDOWS_DEVICE.replace("CONIN", "CON[Iİı]N")
        ))
        .unwrap()
    });
    DEVICE.is_match(part)
}

pub(super) fn valid_path(
    path: &str,
    windows: bool,
    max: usize,
    uploads: &Bound<'_, PySet>,
) -> PyResult<bool> {
    if path.chars().count() > max
        || path.contains('\\')
        || !path.chars().all(valid_char)
        || (windows && path.chars().any(|c| WINDOWS_BAD.contains(c)))
    {
        return Ok(false);
    }
    for part in path.split('/') {
        if matches!(part, "" | "." | "..")
            || (windows && (part.ends_with(['.', ' ']) || device(part)))
            || (!uploads.is_empty()
                && uploads.contains(PyString::new(uploads.py(), part).call_method0("casefold")?)?)
        {
            return Ok(false);
        }
    }
    Ok(true)
}

#[pyfunction]
fn project_parts<'a>(
    value: &'a Bound<'_, PyAny>,
    windows: bool,
    max: usize,
    uploads: &Bound<'_, PySet>,
) -> PyResult<Option<Vec<&'a str>>> {
    if !value.is_instance_of::<PyString>() || value.len()? > max {
        return Ok(None);
    }
    // Одинокий суррогат не образует UTF-8 и всегда отклоняется в пути протокола.
    let Some(path) = text(value) else {
        return Ok(None);
    };
    if path.is_empty() {
        return Ok(Some(Vec::new()));
    }
    Ok(valid_path(path, windows, max, uploads)?.then(|| path.split('/').collect()))
}

#[pyfunction]
fn project_name(
    value: &Bound<'_, PyAny>,
    windows: bool,
    max: usize,
    uploads: &Bound<'_, PySet>,
) -> PyResult<bool> {
    let Some(name) = text(value) else {
        return Ok(false);
    };
    if name.starts_with('.') || name.contains('/') {
        return Ok(false);
    }
    valid_path(name, windows, max.min(120), uploads)
}

#[pyfunction]
fn visualization_source(source: &Bound<'_, PyAny>, max: usize) -> bool {
    let Some(value) = text(source) else {
        return false;
    };
    value.chars().count() <= max
        && value.chars().all(valid_char)
        && value.rsplit_once('.').is_some_and(|(_, ext)| {
            matches!(
                ext.to_ascii_lowercase().as_str(),
                "html" | "png" | "jpg" | "jpeg" | "webp" | "gif"
            )
        })
}

#[pyfunction]
pub(super) fn project_hash(py: Python<'_>, data: &[u8]) -> String {
    let hash = || format!("{:x}", Sha256::digest(data));
    if data.len() > 2048 {
        py.detach(hash)
    } else {
        hash()
    }
}

#[pyfunction]
fn project_text(data: &[u8]) -> Option<&str> {
    if data.contains(&0) {
        return None;
    }
    std::str::from_utf8(data).ok()
}

pub(super) fn valid_id(s: &str, n: usize) -> bool {
    s.len() == n
        && s.as_bytes()
            .iter()
            .all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
}

pub(super) fn natural(v: &Bound<'_, PyAny>) -> Option<u64> {
    if v.is_exact_instance_of::<PyInt>() {
        v.extract().ok()
    } else {
        None
    }
}

#[pyfunction]
fn upload_part<'py>(
    frame: &Bound<'py, PyDict>,
    project: &Bound<'py, PyAny>,
    pending: &Bound<'py, PyDict>,
) -> PyResult<(Bound<'py, PyTuple>, Bound<'py, PyAny>)> {
    let py = frame.py();
    let token = field(frame, "transfer")?;
    let offset = natural(&field(frame, "offset")?);
    let total = natural(&field(frame, "total")?);
    if field(frame, "replace")?.is_truthy()?
        || !field(frame, "shared_projects")?.is_none()
        || !text(&token).is_some_and(|s| valid_id(s, 32))
        || !matches!((offset,total), (Some(start),Some(size)) if start < size && size <= 2 << 30)
    {
        return Err(refused(py, "invalid", ""));
    }
    let key = PyTuple::new(
        py,
        [
            field(frame, "session")?,
            project.clone(),
            field(frame, "path")?,
            token,
        ],
    )?;
    let entry = pending.call_method1("pop", (&key, py.None()))?;
    if !entry.is_none() {
        entry.get_item(1)?.call_method0("cancel")?;
        return Ok((key, entry.get_item(0)?));
    }
    if offset != Some(0) {
        return Err(refused(py, "invalid", ""));
    }
    if pending.len() >= 3 {
        return Err(refused(py, "busy", ""));
    }
    Ok((key, py.None().into_bound(py)))
}

#[pyfunction]
fn upload_data(
    stream: &Bound<'_, PyAny>,
    part: &Bound<'_, pyo3::types::PyBytes>,
    offset: u64,
    total: u64,
    previous: u64,
    max: usize,
) -> PyResult<bool> {
    let length = part.as_bytes().len();
    if length == 0
        || length > max
        || !stream.call_method0("tell")?.eq(offset)?
        || offset
            .checked_add(length as u64)
            .is_none_or(|end| end > total)
        || (previous != 0 && previous != total)
    {
        return Err(refused(stream.py(), "invalid", ""));
    }
    stream.call_method1("write", (part,))?;
    stream.call_method0("tell")?.ge(total)
}

#[derive(Default, Clone, Copy)]
struct Totals {
    size: u128,
    files: usize,
    folders: usize,
    partial: bool,
}

struct Folder {
    name: String,
    parent: usize,
    totals: Totals,
}

#[pyclass]
struct FolderStats {
    rows: Vec<Folder>,
    pending: Vec<usize>,
    current: usize,
    remaining: usize,
    maximum: usize,
    skipped: usize,
}

// В протоколе имя кодируется через json.dumps(ensure_ascii=True). Непечатаемые
// ASCII отвергнуты проверкой пути, кавычка и символы за пределами BMP остаются.
fn row_cost(path: &str) -> usize {
    162 + path
        .chars()
        .map(|c| match c {
            '"' | '\\' => 2,
            ' '..='~' => 1,
            _ => c.len_utf16() * 6,
        })
        .sum::<usize>()
}

#[pymethods]
impl FolderStats {
    #[new]
    fn new(name: String, maximum: usize, budget: usize) -> Self {
        Self {
            remaining: budget.saturating_sub(row_cost(&name)),
            maximum,
            skipped: 0,
            rows: vec![Folder {
                name,
                parent: 0,
                totals: Totals::default(),
            }],
            pending: vec![0],
            current: 0,
        }
    }

    fn next_directory(&mut self) -> Option<&str> {
        self.current = self.pending.pop()?;
        Some(&self.rows[self.current].name)
    }

    fn incomplete(&mut self) {
        self.rows[self.current].totals.partial = true;
    }

    fn link(&mut self) {
        self.skipped += 1;
    }

    fn file(&mut self, size: u64) {
        let row = &mut self.rows[self.current].totals;
        row.files += 1;
        row.size += u128::from(size);
    }

    fn directory(&mut self, name: Option<String>) {
        self.rows[self.current].totals.folders += 1;
        let Some(name) = name else {
            return self.incomplete();
        };
        let cost = row_cost(&name);
        if self.rows.len() >= self.maximum || cost > self.remaining {
            return self.incomplete();
        }
        self.remaining -= cost;
        self.pending.push(self.rows.len());
        self.rows.push(Folder {
            name,
            parent: self.current,
            totals: Totals::default(),
        });
    }

    fn result<'py>(&self, py: Python<'py>, checked_at: i64) -> PyResult<Bound<'py, PyDict>> {
        let mut totals: Vec<_> = self.rows.iter().map(|s| s.totals).collect();
        for &idx in &self.pending {
            totals[idx].partial = true;
        }
        // Родитель всегда вставляется до ребёнка. Для суммы достаточно обратного прохода.
        for idx in (1..self.rows.len()).rev() {
            let child = totals[idx];
            let parent = &mut totals[self.rows[idx].parent];
            parent.size += child.size;
            parent.files += child.files;
            parent.folders += child.folders;
            parent.partial |= child.partial;
        }
        let items = PyList::empty(py);
        for (dir, row) in self.rows.iter().zip(&totals) {
            let item = PyDict::new(py);
            item.set_item("path", &dir.name)?;
            item.set_item("size", row.size)?;
            item.set_item("files", row.files)?;
            item.set_item("folders", row.folders)?;
            item.set_item("complete", !row.partial)?;
            items.append(item)?;
        }
        let result = PyDict::new(py);
        result.set_item("items", items)?;
        result.set_item("complete", !totals[0].partial)?;
        result.set_item("skipped_links", self.skipped)?;
        result.set_item("checked_at", checked_at)?;
        Ok(result)
    }
}

pub(super) fn register(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add("WINDOWS_DEVICE", WINDOWS_DEVICE)?;
    module.add("WINDOWS_BAD", WINDOWS_BAD)?;
    module.add_class::<FolderStats>()?;
    module.add_function(wrap_pyfunction!(project_parts, module)?)?;
    module.add_function(wrap_pyfunction!(project_name, module)?)?;
    module.add_function(wrap_pyfunction!(project_hash, module)?)?;
    module.add_function(wrap_pyfunction!(project_text, module)?)?;
    module.add_function(wrap_pyfunction!(visualization_source, module)?)?;
    module.add_function(wrap_pyfunction!(upload_data, module)?)?;
    module.add_function(wrap_pyfunction!(upload_part, module)?)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn device_names_and_json_lengths() {
        for s in ["cOnIn$.x", "NUL  .txt", "COM¹", "lpt².h", "CONOUT$"] {
            assert!(device(s));
        }
        for s in ["com0", "comm1.txt", "a.con", ".aux"] {
            assert!(!device(s));
        }
        assert_eq!(row_cost("a/я/🗂\""), 162 + 3 + 6 + 12 + 2);
    }
}
