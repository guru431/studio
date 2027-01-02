//! Перенос соответствий и параметров чатов. Архив и разрешённые папки открывает адаптер ОС.
//! Сохраняем Python-строки из JSON, включая одиночные суррогаты в путях Windows.
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet, PyString};

use crate::values::field;

#[pyfunction]
fn transfer_roots<'py>(
    old: &Bound<'py, PyList>,
    local: &Bound<'py, PyList>,
    flavour: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyDict>> {
    let py = old.py();
    let pairs = PyDict::new(py);
    if local.len() == 1 && old.len() == 1 {
        pairs.set_item(old.get_item(0)?, local.get_item(0)?)?;
        return Ok(pairs);
    }
    let names = PyDict::new(py);
    for root in local {
        let name = root.getattr("name")?.call_method0("casefold")?;
        if names.contains(&name)? {
            names.set_item(name, py.None())?;
        } else {
            names.set_item(name, root)?;
        }
    }
    // Неоднозначные соответствия отбрасываются в обе стороны.
    let used = PySet::empty(py)?;
    let duplicates = PySet::empty(py)?;
    for root in old {
        if pairs.contains(&root)? {
            continue;
        }
        let name = flavour
            .call1((&root,))?
            .getattr("name")?
            .call_method0("casefold")?;
        if let Some(target) = names.get_item(name)?.filter(|v| !v.is_none()) {
            if used.contains(&target)? {
                duplicates.add(&target)?;
            }
            used.add(&target)?;
            pairs.set_item(root, target)?;
        }
    }
    for (key, value) in pairs
        .items()
        .iter()
        .map(|pair| (pair.get_item(0), pair.get_item(1)))
    {
        if duplicates.contains(value?)? {
            pairs.del_item(key?)?;
        }
    }
    Ok(pairs)
}

#[derive(Default)]
struct Counts {
    kept: usize,
    skipped: usize,
    available: usize,
    missing: usize,
    unknown: usize,
}

impl Counts {
    fn report(&self, stats: &Bound<'_, PyDict>, added: usize) -> PyResult<()> {
        for (key, number) in [
            ("new", added),
            ("kept", self.kept),
            ("skipped", self.skipped),
            ("available", self.available),
            ("missing", self.missing),
            ("unknown", self.unknown),
        ] {
            let previous: usize = stats
                .get_item(key)?
                .map(|v| v.extract())
                .transpose()?
                .unwrap_or(0);
            stats.set_item(key, previous + number)?;
        }
        Ok(())
    }
}

#[pyclass(frozen)]
struct TransferCatalog {
    relocate: Py<PyAny>,
    exists: Py<PyAny>,
    available: Py<PyAny>,
    requested: Py<PySet>,
    multiple_roots: bool,
    max_choices: usize,
}

impl TransferCatalog {
    fn replace<'py>(
        &self,
        previous: &Bound<'py, PyDict>,
        item: &Bound<'py, PyDict>,
        session: &str,
    ) -> PyResult<Option<Bound<'py, PyAny>>> {
        let py = previous.py();
        let current = field(previous, "project")?;
        let id = field(previous, session)?;
        if !current.is_instance_of::<PyString>()
            || !id.is_truthy()?
            || id.ne(field(item, session)?)?
            || self.exists.bind(py).call1((current,))?.is_truthy()?
        {
            return Ok(None);
        }
        let new = self.relocate.bind(py).call1((field(item, "project")?,))?;
        Ok((!new.is_none()).then_some(new))
    }

    fn alias<'py>(
        &self,
        item: &Bound<'py, PyDict>,
        pi: bool,
        stats: &mut Counts,
    ) -> PyResult<Option<Bound<'py, PyDict>>> {
        let py = item.py();
        let project = self.relocate.bind(py).call1((field(item, "project")?,))?;
        if project.is_none() {
            stats.missing += 1;
            return Ok((!self.multiple_roots).then(|| item.clone()));
        }
        if pi {
            if self
                .available
                .bind(py)
                .call1((&project, field(item, "session")?))?
                .is_truthy()?
            {
                stats.available += 1;
            } else {
                stats.missing += 1;
            }
        } else {
            stats.unknown += 1;
        }
        let copy = item.copy()?;
        copy.set_item("project", project)?;
        Ok(Some(copy))
    }

    fn choices<'py>(&self, item: &Bound<'py, PyDict>) -> PyResult<Option<Bound<'py, PyDict>>> {
        let dirs = field(item, "additional_directories")?;
        if !dirs.is_truthy()? {
            return Ok(Some(item.clone()));
        }
        let Ok(dirs) = dirs.cast::<PyList>() else {
            return Ok(None);
        };
        let mapped = PyList::empty(item.py());
        for path in dirs {
            let target = self.relocate.bind(item.py()).call1((path,))?;
            if target.is_none() {
                return Ok(None);
            }
            mapped.append(target)?;
        }
        let copy = item.copy()?;
        copy.set_item("additional_directories", mapped)?;
        Ok(Some(copy))
    }
}

#[pymethods]
impl TransferCatalog {
    #[new]
    fn new(
        relocate: Py<PyAny>,
        exists: Py<PyAny>,
        available: Py<PyAny>,
        requested: Py<PySet>,
        multiple_roots: bool,
        max_choices: usize,
    ) -> Self {
        Self {
            relocate,
            exists,
            available,
            requested,
            multiple_roots,
            max_choices,
        }
    }

    fn merge<'py>(
        &self,
        name: &str,
        data: &Bound<'py, PyDict>,
        current: &Bound<'py, PyDict>,
        stats: &Bound<'py, PyDict>,
        replacements: Option<&Bound<'py, PyList>>,
    ) -> PyResult<(usize, Option<Bound<'py, PyDict>>)> {
        let py = data.py();
        let aliases = name.ends_with("-chats.json");
        let session = if name == "codex-chats.json" {
            "thread"
        } else {
            "session"
        };
        let fresh = PyDict::new(py);
        let rebound = PyDict::new(py);
        let mut counts = Counts::default();
        for (chat, item) in data {
            if let Some(old) = current.get_item(&chat)? {
                counts.kept += 1;
                if aliases
                    && let (Ok(old), Ok(item)) = (old.cast::<PyDict>(), item.cast::<PyDict>())
                    && let Some(path) = self.replace(old, item, session)?
                {
                    if let Some(rows) = replacements {
                        rows.append((&chat, name, field(old, "project")?, &path))?;
                    }
                    if self.requested.bind(py).contains(&chat)? {
                        let copy = old.copy()?;
                        copy.set_item("project", path)?;
                        rebound.set_item(chat, copy)?;
                    }
                }
                continue;
            }
            if let Ok(row) = item.cast::<PyDict>() {
                let changed = if aliases {
                    self.alias(row, name == "pi-chats.json", &mut counts)?
                } else {
                    self.choices(row)?
                };
                if let Some(value) = changed {
                    fresh.set_item(chat, value)?;
                } else {
                    counts.skipped += 1;
                }
            } else {
                fresh.set_item(chat, item)?;
            }
        }
        if !aliases {
            let room = self.max_choices.saturating_sub(current.len());
            let skip = fresh.len().saturating_sub(room);
            counts.skipped += skip;
            for key in fresh.keys().iter().take(skip) {
                fresh.del_item(key)?;
            }
        }
        let added = fresh.len();
        counts.report(stats, added)?;
        if added == 0 && rebound.is_empty() {
            return Ok((0, None));
        }
        // Записи нового компьютера имеют приоритет. Перепривязка возможна лишь по явному списку.
        fresh.update(current.as_mapping())?;
        fresh.update(rebound.as_mapping())?;
        Ok((added, Some(fresh)))
    }
}

pub(super) fn register(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_class::<TransferCatalog>()?;
    module.add_function(wrap_pyfunction!(transfer_roots, module)?)
}
