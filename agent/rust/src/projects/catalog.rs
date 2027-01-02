//! Сортировка и индексация доступных проектов и строк каталога после проверок ОС.
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList, PySlice, PyString};
use std::collections::HashMap;

// Байты UTF-8 сортируются как кодовые точки. Одиночные суррогаты из имён Windows
// остаются различимы и в ключе сравнения, и в исходной строке для отправки.
fn key(name: &Bound<'_, PyAny>) -> PyResult<Vec<u8>> {
    let bytes = name.call_method1("encode", ("utf-8", "surrogatepass"))?;
    Ok(bytes.cast::<PyBytes>()?.as_bytes().to_vec())
}

#[pyfunction]
fn directory_rows<'py>(
    entries: &Bound<'py, PyList>,
    maximum: usize,
) -> PyResult<Bound<'py, PyDict>> {
    let py = entries.py();
    let mut order = Vec::with_capacity(entries.len());
    for row in entries {
        let name = row.get_item(0)?;
        let file = !row.get_item(1)?.is_truthy()?;
        order.push((
            (file, key(&name.call_method0("casefold")?)?, key(&name)?),
            row,
        ));
    }
    order.sort_by(|a, b| a.0.cmp(&b.0));
    let items = PyList::empty(py);
    for ((file, _, _), row) in order.into_iter().take(maximum) {
        let item = PyDict::new(py);
        item.set_item("name", row.get_item(0)?)?;
        item.set_item("dir", !file)?;
        if file {
            item.set_item("size", row.get_item(2)?)?;
        } else {
            item.set_item("size", 0)?;
        }
        item.set_item("created", row.get_item(3)?)?;
        item.set_item("modified", row.get_item(4)?)?;
        items.append(item)?;
    }
    let result = PyDict::new(py);
    result.set_item("items", items)?;
    if entries.len() > maximum {
        result.set_item("truncated", true)?;
    }
    Ok(result)
}

#[pyfunction]
fn project_rows<'py>(entries: &Bound<'py, PyList>) -> PyResult<Bound<'py, PyList>> {
    let py = entries.py();
    let mut rows = Vec::with_capacity(entries.len());
    let mut counts = HashMap::new();
    for entry in entries {
        let folded = key(&entry.get_item(1)?.call_method0("casefold")?)?;
        *counts.entry(folded.clone()).or_insert(0) += 1;
        rows.push((folded, entry));
    }
    let mut items = Vec::with_capacity(rows.len());
    for (mut folded, entry) in rows {
        let id = entry.get_item(0)?;
        let mut name = entry.get_item(1)?;
        let path = entry.get_item(2)?;
        if counts[&folded] > 1 {
            // Уточняем только имя родителя и последние шесть знаков id. Полный путь не входит в подпись.
            let parent = path.getattr("parent")?.getattr("name")?;
            let suffix = id.get_item(PySlice::new(py, -6, isize::MAX, 1))?;
            name =
                PyString::new(py, "{} · {} · {}").call_method1("format", (name, parent, suffix))?;
            folded = key(&name.call_method0("casefold")?)?;
        }
        let sort = (folded, key(&name)?);
        let row = PyDict::new(py);
        row.set_item("pid", id)?;
        row.set_item("name", name)?;
        items.push((sort, (row, path)));
    }
    items.sort_by(|a, b| a.0.cmp(&b.0));
    PyList::new(py, items.into_iter().map(|(_, item)| item))
}

#[pyclass(frozen)]
struct ProjectCatalog {
    paths: HashMap<String, Py<PyAny>>,
    rows: Py<PyList>,
    signature: Py<PyAny>,
    complete: bool,
    until: f64,
}

#[pymethods]
impl ProjectCatalog {
    #[new]
    fn new(
        rows: &Bound<'_, PyList>,
        complete: bool,
        signature: Py<PyAny>,
        until: f64,
    ) -> PyResult<Self> {
        let mut paths = HashMap::new();
        for pair in rows {
            let id = pair.get_item(0)?.get_item("pid")?.extract::<String>()?;
            paths.entry(id).or_insert(pair.get_item(1)?.unbind());
        }
        Ok(Self {
            paths,
            rows: rows.clone().unbind(),
            signature,
            complete,
            until,
        })
    }

    fn fresh(&self, signature: &Bound<'_, PyAny>, now: &Bound<'_, PyAny>) -> PyResult<bool> {
        Ok(self.signature.bind(signature.py()).eq(signature)? && now.call0()?.lt(self.until)?)
    }

    fn lookup(&self, py: Python<'_>, pid: &str) -> Option<Py<PyAny>> {
        self.paths.get(pid).map(|p| p.clone_ref(py))
    }

    fn snapshot<'py>(
        &self,
        py: Python<'py>,
        sizes: &Bound<'py, PyAny>,
        size_key: &Bound<'py, PyAny>,
        version: usize,
    ) -> PyResult<Bound<'py, PyDict>> {
        let items = PyList::empty(py);
        let measured = sizes.is_truthy()?;
        for pair in self.rows.bind(py) {
            let item = pair.get_item(0)?.cast::<PyDict>()?.copy()?;
            let path = pair.get_item(1)?;
            // Приватное поле для ссылок владельца. Перед ответом участнику его удаляет диспетчер.
            item.set_item("dir", path.call_method0("__fspath__")?)?;
            if measured {
                let id = size_key.call1((path,))?;
                let size = sizes.call_method1("get", (id,))?;
                if !size.is_none() {
                    item.set_item("last_code_bytes", size)?;
                    item.set_item("code_size_version", version)?;
                }
            }
            items.append(item)?;
        }
        let result = PyDict::new(py);
        result.set_item("items", items)?;
        result.set_item("complete", self.complete)?;
        Ok(result)
    }
}

pub(super) fn register(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_class::<ProjectCatalog>()?;
    module.add_function(wrap_pyfunction!(project_rows, module)?)?;
    module.add_function(wrap_pyfunction!(directory_rows, module)?)
}
