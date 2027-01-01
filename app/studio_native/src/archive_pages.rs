//! Fetch at most one page per call, without keeping a SQLite cursor across network writes.
use crate::record_pages::{archive_gallery_page, archive_page};
use crate::sqlite::{Db, Obj};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet};
type Dict<'py> = Bound<'py, PyDict>;

#[pyclass]
pub(super) struct ArchivePages {
    db: Py<PyAny>,
    uid: Py<PyAny>,
    source: String,
    live: Option<String>,
    limit: usize,
    last: Option<Py<PyAny>>,
    done: bool,
}

#[pymethods]
impl ArchivePages {
    #[new]
    pub(super) fn new(
        db: Py<PyAny>,
        uid: Py<PyAny>,
        source: String,
        live: Option<String>,
        limit: usize,
    ) -> Self {
        Self {
            db,
            uid,
            source,
            live,
            limit,
            last: None,
            done: false,
        }
    }

    fn __iter__(slf: PyRef<'_, Self>) -> PyRef<'_, Self> {
        slf
    }

    fn __next__<'py>(&mut self, py: Python<'py>) -> PyResult<Option<Obj<'py>>> {
        if self.done {
            return Ok(None);
        }
        let none = py.None();
        let last = self.last.as_ref().unwrap_or(&none).bind(py);
        let uid = self.uid.bind(py);
        let limit = self.limit.into_pyobject(py)?.into_any();
        let (sql, args) = match self.live.as_deref() {
            Some(live) => archive_page(&self.source, uid, live, last, &limit)?,
            None => archive_gallery_page(&self.source, uid, last, &limit)?,
        };
        let rows = self.db.bind(py).all(&sql, args)?;
        let n = rows.len()?;
        if n == 0 {
            self.done = true;
            // Normal sections include an empty first page. Gallery entries do not.
            if self.live.is_none() || self.last.is_some() {
                return Ok(None);
            }
        } else if self.live.is_some() && n < self.limit {
            self.done = true;
        } else {
            self.last = Some(rows.get_item(n - 1)?.unbind());
        }
        Ok(Some(rows))
    }
}

#[pyfunction]
pub(super) fn archive_summary<'py>(
    db: &Obj<'py>,
    uid: i64,
    selected: &Obj<'py>,
    registry: (Dict<'py>, Obj<'py>, Dict<'py>, Dict<'py>),
    storage: &Obj<'py>,
    sections: &Obj<'py>,
    projects: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let py = db.py();
    let (tables, trash, filters, galleries) = registry;
    let sql = crate::archive_index::export_counts(&tables, &trash, &filters, &galleries)?;
    let row = db.one(&sql, (uid,))?;
    let counts = obj!(py,"chat"=>row.get_item(0)?);
    for (i, key) in tables.keys().iter().enumerate() {
        counts.set_item(key, row.get_item(i + 1)?)?;
    }
    let protected = row.get_item(tables.len() + 1)?;
    let hidden = py.get_type::<PySet>().call1((sections,))?;
    let stored = storage.call1((uid, hidden))?;
    let mut trashed = 0_i64;
    for value in stored
        .get_item("trash")?
        .call_method0("values")?
        .try_iter()?
    {
        trashed += value?.get_item("count")?.extract::<i64>()?;
    }
    let files = PyDict::new(py);
    let linked = db.run(
        "SELECT media_id FROM chat_project_files WHERE user_id=? AND media_id IS NOT NULL",
        (uid,),
    )?;
    for file in linked.try_iter()? {
        files.set_item(file?.get_item(0)?, true)?;
    }
    let tree = crate::export_state::takeout_tree(&projects.call1((uid, files))?)?;
    Ok(
        obj!(py,"counts"=>counts,"selected"=>py.get_type::<PyList>().call1((selected,))?,
            "trash"=>trashed,"protected_chats"=>protected,"tree"=>tree),
    )
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<ArchivePages>()?;
    m.add_function(wrap_pyfunction!(archive_summary, m)?)?;
    Ok(())
}
