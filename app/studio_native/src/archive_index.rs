//! Учёт файлов при потоковой выгрузке, план подсчёта и повторная проверка защиты.
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Tuple<'py> = Bound<'py, PyTuple>;
use crate::export_state::{takeout_manifest, takeout_media_entry};
use std::collections::BTreeSet;

#[pyclass]
struct ArchiveIndex {
    uid: i64,
    paths: Py<PyDict>,
    protected: Py<PyAny>,
    watched: BTreeSet<String>,
    missing: BTreeSet<String>,
    entries: Py<PyList>,
    listed: Py<PyList>,
    counts: Py<PyDict>,
}

#[pymethods]
impl ArchiveIndex {
    #[new]
    fn new(py: Python<'_>, uid: i64, paths: Py<PyDict>, protected: Py<PyAny>) -> Self {
        Self {
            uid,
            paths,
            protected,
            watched: BTreeSet::new(),
            missing: BTreeSet::new(),
            entries: PyList::empty(py).unbind(),
            listed: PyList::empty(py).unbind(),
            counts: PyDict::new(py).unbind(),
        }
    }

    fn get<'py>(&mut self, py: Python<'py>, key: Option<&str>) -> PyResult<Option<Value<'py>>> {
        let Some(key) = key else { return Ok(None) };
        if self
            .protected
            .bind(py)
            .call1((self.uid, key))?
            .is_truthy()?
        {
            return Ok(None);
        }
        self.watched.insert(key.to_owned());
        let path = self.paths.bind(py).get_item(key)?;
        if path.is_none() {
            self.missing.insert(key.to_owned());
        }
        Ok(path)
    }

    fn absent(&mut self, key: String) {
        self.missing.insert(key);
    }

    // Защита могла измениться после кодирования или отправки заголовка.
    fn readable(&self, py: Python<'_>) -> PyResult<bool> {
        for key in &self.watched {
            if self
                .protected
                .bind(py)
                .call1((self.uid, key))?
                .is_truthy()?
            {
                return Ok(false);
            }
        }
        Ok(true)
    }

    fn released(&mut self) {
        self.watched.clear();
    }

    fn file(&self, row: &Value<'_>, size: u64, digest: &str) -> PyResult<()> {
        let py = row.py();
        let path = self.paths.bind(py).as_any().get_item(row.get_item("id")?)?;
        self.listed
            .bind(py)
            .append(takeout_media_entry(row, &path, size, digest)?)
    }

    fn entry(&self, py: Python<'_>, path: &str, digest: &str) -> PyResult<()> {
        self.entries
            .bind(py)
            .append(obj!(py,"path"=>path,"sha256"=>digest))
    }

    fn start(&self, py: Python<'_>, name: &str) -> PyResult<()> {
        self.counts.bind(py).set_item(name, 0)
    }

    fn page(&self, py: Python<'_>, name: &str, n: usize, size: usize) -> PyResult<String> {
        self.increment(py, name, size)?;
        Ok(format!("{name}/{n:04}.json"))
    }

    fn chats<'py>(&self, ids: &Value<'py>) -> PyResult<List<'py>> {
        let py = ids.py();
        self.counts.bind(py).set_item("chats", 0)?;
        let result = PyList::empty(py);
        for row in ids.try_iter()? {
            result.append(row?.get_item("id")?)?;
        }
        Ok(result)
    }

    fn chat(&self, py: Python<'_>, chat_id: &str) -> PyResult<String> {
        self.increment(py, "chats", 1)?;
        Ok(format!("chats/{chat_id}.json"))
    }

    fn manifest<'py>(
        &mut self,
        version: i64,
        now: &Value<'py>,
        user: &Dict<'py>,
        sections: &Tuple<'py>,
    ) -> PyResult<Dict<'py>> {
        let py = now.py();
        let visible = PyList::empty(py);
        for id in &self.missing {
            if !self.protected.bind(py).call1((self.uid, id))?.is_truthy()? {
                visible.append(id)?;
            }
        }
        let listed = self.listed.bind(py);
        let result = takeout_manifest(
            version,
            now,
            user,
            sections,
            self.counts.bind(py),
            listed,
            self.entries.bind(py),
            &visible,
        )?;
        for item in listed.iter() {
            self.watched.insert(item.get_item("media_id")?.extract()?);
        }
        Ok(result)
    }
}

impl ArchiveIndex {
    fn increment(&self, py: Python<'_>, name: &str, amount: usize) -> PyResult<()> {
        let counts = self.counts.bind(py);
        let count = counts
            .get_item(name)?
            .map(|v| v.extract::<usize>())
            .transpose()?
            .unwrap_or(0);
        counts.set_item(name, count + amount)
    }
}

// Имена таблиц и подзапросы берутся из реестров сервера. Для всех разделов — один снимок SQLite.
#[pyfunction]
pub(super) fn export_counts(
    tables: &Dict<'_>,
    trash: &Value<'_>,
    filters: &Dict<'_>,
    galleries: &Dict<'_>,
) -> PyResult<String> {
    let mut sql =
        String::from("SELECT (SELECT count(*) FROM chats WHERE user_id = ?1 AND deleted IS NULL)");
    for (section, info) in tables {
        let name = info.get_item(0)?;
        let live = if trash.contains(&name)? {
            " AND deleted IS NULL"
        } else {
            ""
        };
        let filter = filters
            .get_item(&name)?
            .map(|v| v.extract::<String>())
            .transpose()?
            .unwrap_or_default();
        sql.push_str(&format!(
            ", (SELECT count(*) FROM {name} WHERE user_id = ?1{live}{filter})"
        ));
        if let Some(gallery) = galleries.get_item(section)? {
            sql.push_str(&format!(
                " + (SELECT count(*) FROM ({}) WHERE user_id = ?1)",
                gallery.get_item(1)?
            ));
        }
    }
    sql.push_str(", (SELECT count(*) FROM chats WHERE user_id = ?1 AND deleted IS NULL AND protected_used = 1)");
    Ok(sql)
}

#[pyfunction]
pub(super) fn export_info<'py>(
    token: &str,
    rows: &List<'py>,
    summary: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let mut size = 0_i128;
    for row in rows.iter() {
        size += i128::from(row.get_item("size")?.extract::<i64>()?);
    }
    Ok(obj!(rows.py(),"id"=>token,"files"=>rows.len(),"bytes"=>size,"summary"=>summary))
}

#[pyfunction]
pub(super) fn export_ticket<'py>(
    held: &Value<'py>,
    uid: i64,
    now: &Value<'py>,
    limit: f64,
) -> PyResult<Option<Value<'py>>> {
    if !held.is_none()
        && held.get_item(0)?.eq(uid)?
        && now.call0()?.extract::<f64>()? - held.get_item(2)?.extract::<f64>()? <= limit
    {
        return Ok(Some(held.get_item(1)?));
    }
    Ok(None)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<ArchiveIndex>()?;
    m.add_function(wrap_pyfunction!(export_counts, m)?)?;
    m.add_function(wrap_pyfunction!(export_info, m)?)?;
    m.add_function(wrap_pyfunction!(export_ticket, m)?)?;
    Ok(())
}
