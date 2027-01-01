//! Ленивый обход записей ZIP. На паузе сети нет живого курсора SQLite.
use crate::export_state::takeout_gallery;
use crate::file_blocks::zip_blocks;
use crate::history_sources::{archive_dialog_ids, archive_media_location};
use crate::sqlite::Obj;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyIterator};
use std::collections::VecDeque;

type Registry<'py> = (Bound<'py, PyDict>, Bound<'py, PyDict>, Obj<'py>);
type Collectors = (Py<PyAny>, Py<PyAny>, Py<PyAny>, Py<PyAny>, Py<PyAny>);
// Поля после содержимого нужны для повторной проверки прав после выдачи заголовка.
type Record<'py> = (
    String,
    Obj<'py>,
    Option<Obj<'py>>,
    Option<Obj<'py>>,
    Option<String>,
);

enum Source {
    Projects,
    Chats,
    Table(String, Py<PyAny>, bool),
    Gallery(String, Py<PyAny>, Py<PyAny>, Vec<String>),
    Workspace,
}

#[pyclass]
pub(super) struct ArchiveRecords {
    db: Py<PyAny>,
    uid: i64,
    files: Py<PyAny>,
    pending: VecDeque<Source>,
    projects: Py<PyAny>,
    chat: Py<PyAny>,
    pages: Py<PyAny>,
    galleries: Py<PyAny>,
    workspace: Py<PyAny>,
    rows: Option<Py<PyIterator>>,
    number: usize,
}

#[pymethods]
impl ArchiveRecords {
    #[new]
    pub(super) fn new(
        db: Py<PyAny>,
        uid: i64,
        sections: &Obj<'_>,
        files: Py<PyAny>,
        registry: Registry<'_>,
        callbacks: Collectors,
    ) -> PyResult<Self> {
        let (tables, galleries, protected) = registry;
        let (projects, chat, pages, galleries_fn, workspace) = callbacks;
        let mut pending = VecDeque::new();
        if sections.contains("chat")? {
            pending.extend([Source::Projects, Source::Chats]);
        }
        for (section, desc) in tables.iter() {
            if sections.contains(section)? {
                let (name, collect): (String, Py<PyAny>) = desc.extract()?;
                let check = protected.contains(&name)?;
                pending.push_back(Source::Table(name, collect, check));
            }
        }
        for (section, desc) in galleries.iter() {
            if sections.contains(section)? {
                let (name, query, collect, columns) = desc.extract()?;
                pending.push_back(Source::Gallery(name, query, collect, columns));
            }
        }
        if sections.contains("code")? {
            pending.push_back(Source::Workspace);
        }
        Ok(Self {
            db,
            uid,
            files,
            pending,
            projects,
            chat,
            pages,
            galleries: galleries_fn,
            workspace,
            rows: None,
            number: 0,
        })
    }

    fn __iter__(slf: PyRef<'_, Self>) -> PyRef<'_, Self> {
        slf
    }

    pub(super) fn __next__<'py>(&mut self, py: Python<'py>) -> PyResult<Option<Record<'py>>> {
        let uid = self.uid;
        let files = self.files.bind(py);
        while let Some(source) = self.pending.front() {
            if self.rows.is_none() {
                let rows = match source {
                    Source::Projects => self.projects.bind(py).call1((uid, files))?,
                    Source::Chats => {
                        let ids = archive_dialog_ids(
                            self.db.bind(py),
                            &uid.into_pyobject(py)?.into_any(),
                        )?;
                        files.call_method1("chats", (ids,))?
                    }
                    Source::Table(name, _, _) => {
                        files.call_method1("start", (name,))?;
                        self.pages.bind(py).call1((name, uid))?
                    }
                    Source::Gallery(name, query, _, _) => {
                        files.call_method1("start", (name,))?;
                        self.galleries.bind(py).call1((uid, query))?
                    }
                    Source::Workspace => {
                        self.pending.pop_front();
                        return Ok(Some((
                            "code_chats/workspace.json".into(),
                            self.workspace.bind(py).call1((uid,))?,
                            None,
                            None,
                            None,
                        )));
                    }
                };
                self.rows = Some(rows.try_iter()?.unbind());
                self.number = 0;
            }
            let Some(row) = self
                .rows
                .as_ref()
                .unwrap()
                .bind(py)
                .clone()
                .next()
                .transpose()?
            else {
                self.rows = None;
                self.pending.pop_front();
                continue;
            };
            self.number += 1;
            let (name, items, ids, table) = match source {
                Source::Projects => {
                    return Ok(Some((
                        format!("projects/{}.json", row.get_item("id")?),
                        row,
                        None,
                        None,
                        None,
                    )));
                }
                Source::Chats => {
                    let chat = self.chat.bind(py).call1((uid, &row, files))?;
                    if chat.is_none() {
                        continue;
                    }
                    return Ok(Some((
                        files.call_method1("chat", (&row,))?.extract()?,
                        chat,
                        Some(row),
                        None,
                        None,
                    )));
                }
                Source::Table(name, collect, check) => (
                    name,
                    collect.bind(py).call1((uid, row, files))?,
                    None,
                    check.then(|| name.clone()),
                ),
                Source::Gallery(name, _, collect, columns) => {
                    let (items, ids) =
                        takeout_gallery(&row, files, collect.bind(py), columns.clone())?;
                    (name, items.into_any(), Some(ids.into_any()), None)
                }
                Source::Workspace => unreachable!(),
            };
            let path = files
                .call_method1("page", (name, self.number, items.len()?))?
                .extract()?;
            return Ok(Some((path, items, None, ids, table)));
        }
        Ok(None)
    }
}

#[pyfunction]
pub(super) fn archive_pack<'py>(
    value: &Obj<'py>,
    encode: &Obj<'py>,
) -> PyResult<(Obj<'py>, u32, Option<String>)> {
    let data = if value.is_instance_of::<PyBytes>() {
        value.clone()
    } else {
        encode.call1((value,))?
    };
    let (crc, _, digest) = zip_blocks(value.py(), std::iter::once(Ok(data.clone())), true)?;
    Ok((data, crc, digest))
}

#[pyfunction]
pub(super) fn archive_source<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    files: &Obj<'py>,
    row: &Obj<'py>,
    dir: &Obj<'py>,
    protected: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let id = row.get_item("id")?;
    if protected.call1((uid, &id))?.is_truthy()? {
        return Ok(None);
    }
    let live = archive_media_location(db, &id, uid)?;
    if live.is_none() {
        files.call_method1("absent", (id,))?;
        return Ok(None);
    }
    dir.call_method1("__truediv__", (live.get_item("rel_path")?,))
        .map(Some)
}

#[pyfunction]
pub(super) fn archive_file_header<'py>(
    uid: &Obj<'py>,
    files: &Obj<'py>,
    row: &Obj<'py>,
    paths: &Obj<'py>,
    out: &Obj<'py>,
    sums: (u32, u64),
    protected: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let id = row.get_item("id")?;
    if protected.call1((uid, &id))?.is_truthy()? {
        return Ok(None);
    }
    let (crc, size) = sums;
    if row.get_item("size")?.ne(size)? {
        files.call_method1("absent", (id,))?;
        return Ok(None);
    }
    out.call_method1(
        "entry",
        (paths.get_item(id)?, row.get_item("created")?, crc, size),
    )
    .map(Some)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<ArchiveRecords>()?;
    m.add_function(wrap_pyfunction!(archive_pack, m)?)?;
    m.add_function(wrap_pyfunction!(archive_source, m)?)?;
    m.add_function(wrap_pyfunction!(archive_file_header, m)?)?;
    Ok(())
}
